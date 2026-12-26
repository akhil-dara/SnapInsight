"""Write requirements-lock.txt: the exact versions installed here of everything the build needs, with every
file hash PyPI publishes for those versions.  CI and the release build install only from this file
(pip --require-hashes), so a changed or substituted package fails the build instead of running in it.
tests/requirements.txt does the same for what only the tests need.

Run after upgrading a package and re-running the tests:   python tools/lock_requirements.py [file]
It contacts pypi.org to read the published hashes (package names and versions only)."""
from __future__ import annotations

import json
import os
import sys
import urllib.request
from importlib import metadata

from packaging.requirements import Requirement

LISTS = {
    "requirements-lock.txt": (["PySide6", "Pillow", "cryptography", "bcrypt", "pyinstaller"], "every package the build and CI install"),
    "tests/requirements.txt": (["protobuf"], "every package only the tests need"),
}
HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def closure(roots):
    seen, todo = {}, list(roots)
    while todo:
        name = todo.pop()
        key = name.lower().replace("_", "-")
        if key in seen:
            continue
        dist = metadata.distribution(name)
        seen[key] = (dist.metadata["Name"], dist.version)
        for spec in dist.requires or []:
            req = Requirement(spec)
            if req.marker is None or req.marker.evaluate({"extra": ""}):
                todo.append(req.name)
    return sorted(seen.values(), key=lambda nv: nv[0].lower())


def hashes(name: str, version: str):
    with urllib.request.urlopen(f"https://pypi.org/pypi/{name}/{version}/json", timeout=60) as r:
        data = json.load(r)
    return sorted({u["digests"]["sha256"] for u in data["urls"]})


def main(only=None):
    for file, (roots, what) in LISTS.items():
        if only not in (None, file):
            continue
        lines = [f"# Exact versions and hashes of {what} (tested together).",
                 f"# Regenerate after an upgrade: python tools/lock_requirements.py {file}",
                 f"# Install with: python -m pip install --require-hashes --no-deps -r {file}", ""]
        for name, version in closure(roots):
            hs = hashes(name, version)
            if not hs:
                sys.exit(f"PyPI lists no files for {name} {version}")
            lines.append(f"{name.lower()}=={version} \\")
            lines += [f"    --hash=sha256:{h}" + (" \\" if i < len(hs) - 1 else "") for i, h in enumerate(hs)]
        with open(os.path.join(HERE, *file.split("/")), "w", encoding="utf-8", newline="\n") as fh:
            fh.write("\n".join(lines) + "\n")
        print(f"{file}: {len(closure(roots))} packages")


if __name__ == "__main__":
    main(*sys.argv[1:2])
