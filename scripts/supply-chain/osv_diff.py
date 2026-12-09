"""Run offline OSV lockfile scans and compare new high-severity findings."""

import argparse
import json
from pathlib import Path
import subprocess
import tempfile

from check_dependencies import GIT_SHA, tracked_locks


def scan(scanner, root, paths):
    if not paths:
        return set()
    result = subprocess.run(
        [
            scanner, "scan", "source", "--offline", "--download-offline-databases",
            "--no-ignore", "--no-resolve", "--format", "json", "--verbosity", "error",
            *(f"--lockfile={path}" for path in paths),
        ],
        cwd=root, stdout=subprocess.PIPE, text=True, check=False,
    )
    if result.returncode not in {0, 1}:
        raise RuntimeError(f"OSV Scanner exited with status {result.returncode}")
    findings = set()
    for source in json.loads(result.stdout)["results"] or []:
        for record in source["packages"]:
            package = record["package"]
            for group in record["groups"]:
                if float(group.get("max_severity") or "0") >= 7:
                    # Compare identities, so writing the same vulnerable version to an
                    # additional lockfile does not turn an existing advisory into a new one.
                    for identifier in group["ids"]:
                        findings.add((package["ecosystem"], package["name"], package["version"], identifier))
    return findings


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scanner", type=Path)
    parser.add_argument("base")
    args = parser.parse_args()
    if not GIT_SHA.fullmatch(args.base):
        parser.error("base must be a full commit SHA")
    subprocess.run(["git", "cat-file", "-e", f"{args.base}^{{commit}}"], check=True)
    paths = [path for path in tracked_locks() if path.is_file()]
    with tempfile.TemporaryDirectory(prefix="axioms-osv-base-") as directory:
        root = Path(directory)
        baseline = []
        for path in paths:
            result = subprocess.run(
                ["git", "show", f"{args.base}:{path}"], capture_output=True, check=False
            )
            if result.returncode == 0:
                snapshot = root / path
                snapshot.parent.mkdir(parents=True, exist_ok=True)
                snapshot.write_bytes(result.stdout)
                baseline.append(path)
        head = scan(str(args.scanner.resolve()), Path.cwd(), paths)
        newly_vulnerable = head - scan(str(args.scanner.resolve()), root, baseline)
    for ecosystem, name, version, identifier in sorted(newly_vulnerable):
        print(f"New high-severity dependency advisory: {ecosystem}/{name}@{version} {identifier}")
    if newly_vulnerable:
        parser.exit(1)
    print(f"OSV found no new high-severity dependency advisories ({len(head)} existing IDs).")


if __name__ == "__main__":
    main()
