"""Check lockfile additions against upstream release metadata without installing packages."""

import argparse
from datetime import UTC, datetime, timedelta
import json
import os
from pathlib import Path
import re
import subprocess
import tomllib
from urllib.parse import quote, urlsplit
from urllib.request import Request, urlopen


SEVEN_DAYS = timedelta(days=7)
REQUIREMENT = re.compile(r"^([a-zA-Z0-9_.-]+)==([^\s;\\]+)")
GIT_SHA = re.compile(r"[0-9a-f]{40}")


def tracked_locks():
    files = subprocess.check_output(["git", "ls-files", "-z"], text=True).split("\0")
    return [
        Path(path) for path in files
        if Path(path).name in {"package-lock.json", "Cargo.lock", "uv.lock"}
        or re.fullmatch(r"(?:.*-)?requirements(?:-[^/]+)?\.txt", Path(path).name)
    ]


def locked_dependencies(path, text):
    if path.name == "package-lock.json":
        for location, record in json.loads(text)["packages"].items():
            if not location.startswith("node_modules/"):
                continue
            name = record.get("name", location.rsplit("node_modules/", 1)[1])
            resolved = urlsplit(record.get("resolved", ""))
            if (resolved.scheme, resolved.netloc) != ("https", "registry.npmjs.org"):
                raise ValueError(f"{path}: {name} must use the public npm registry")
            if not record.get("integrity", "").startswith("sha512-"):
                raise ValueError(f"{path}: {name} has no SHA-512 integrity")
            yield ("npm", name, record["version"]), bool(record.get("hasInstallScript"))
    elif path.name == "uv.lock":
        for record in tomllib.loads(text)["package"]:
            registry = record.get("source", {}).get("registry")
            if registry:
                if registry.rstrip("/") not in {"https://pypi.org/simple", "https://pypi.org"}:
                    raise ValueError(f"{path}: unexpected Python index {registry}")
                yield ("pypi", record["name"], record["version"]), False
    elif path.name == "Cargo.lock":
        for record in tomllib.loads(text)["package"]:
            if record.get("source") == "registry+https://github.com/rust-lang/crates.io-index":
                yield ("crates", record["name"], record["version"]), False
    else:
        for line in text.splitlines():
            if match := REQUIREMENT.match(line):
                yield ("pypi", *match.groups()), False


def all_dependencies(path, text):
    packages = {}
    for key, has_install_script in locked_dependencies(path, text):
        packages[key] = packages.get(key, False) or has_install_script
    return packages


def metadata(url):
    request = Request(url, headers={"User-Agent": "axioms-supply-chain-check/1"})
    with urlopen(request, timeout=20) as response:
        return json.load(response)


def npm_hooks(manifest):
    scripts = manifest.get("scripts", {})
    return {"preinstall", "install", "postinstall", "prepare", "prepublish"} & scripts.keys()


def release_details(ecosystem, name, version):
    package = quote(name, safe="")
    release = quote(version, safe="")
    if ecosystem == "npm":
        data = metadata(f"https://registry.npmjs.org/{package}")
        published = data["time"][version]
        has_hook = bool(npm_hooks(data["versions"][version]))
    elif ecosystem == "pypi":
        data = metadata(f"https://pypi.org/pypi/{package}/{release}/json")
        published = min(item["upload_time_iso_8601"] for item in data["urls"])
        has_hook = False
    else:
        data = metadata(f"https://crates.io/api/v1/crates/{package}/{release}")
        published = data["version"]["created_at"]
        has_hook = False
    return datetime.fromisoformat(published.replace("Z", "+00:00")), has_hook


def previous_lock(base, path):
    if not base:
        return {}
    if subprocess.run(
        ["git", "cat-file", "-e", f"{base}:{path}"], stderr=subprocess.DEVNULL
    ).returncode:
        return {}
    text = subprocess.check_output(["git", "show", f"{base}:{path}"], text=True)
    return all_dependencies(path, text)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", default=os.environ.get("BASE_SHA", ""))
    args = parser.parse_args()
    if args.base and not GIT_SHA.fullmatch(args.base):
        parser.error("base must be a full commit SHA")
    if args.base:
        subprocess.run(["git", "cat-file", "-e", f"{args.base}^{{commit}}"], check=True)
    allowlist_path = Path(__file__).with_name("npm-install-allowlist.json")
    allowed_hooks = set(json.loads(allowlist_path.read_text()))
    cutoff = datetime.now(UTC) - SEVEN_DAYS
    checked = {}
    for path in tracked_locks():
        if not path.is_file():
            continue
        before = previous_lock(args.base, path)
        for key, lock_hook in all_dependencies(path, path.read_text()).items():
            ecosystem, name, version = key
            identity = f"{name}@{version}"
            if lock_hook and identity not in allowed_hooks:
                parser.exit(1, f"{path}: unexpected install script in {identity}\n")
            if not args.base or key in before:
                continue
            if key not in checked:
                checked[key] = release_details(*key)
            released, registry_hook = checked[key]
            if released > cutoff:
                parser.exit(1, f"{path}: {identity} was published less than seven days ago\n")
            if ecosystem == "npm" and registry_hook and identity not in allowed_hooks:
                parser.exit(1, f"{path}: unexpected registry lifecycle script in {identity}\n")
    print(f"Lockfile policy passed. Checked upstream release metadata for {len(checked)} additions.")


if __name__ == "__main__":
    main()
