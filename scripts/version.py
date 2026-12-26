#!/usr/bin/env python3
"""Writes the version of the next commit where it is read: README.md, package.blood and shared/api.blood.

    scripts/version.py             the last tag with its third number + 1
    scripts/version.py v0.2.0      another one: the first commit of a new phase
    scripts/version.py --check     fails when the places do not name the same one

A tag comes after its commit, so the commit cannot read it. The pre-commit hook runs this and predicts it.
"""
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TAG = re.compile(r"v(\d+)\.(\d+)\.(\d+)")
PLACES = {
    "README.md": r"(img\.shields\.io/badge/version-v)([\d.]+)(-)",
    "package.blood": r'(\n    version: ")([\d.]+)(")',
    "shared/api.blood": r'(\npub const VERSION: str = ")([\d.]+)(")',
}


def after(tag):
    major, phase, revision = TAG.fullmatch(tag).groups()
    return f"{major}.{phase}.{int(revision) + 1}"


def last_tag():
    describe = ["git", "describe", "--tags", "--abbrev=0", "--match", "v*"]
    return subprocess.run(describe, cwd=ROOT, check=True, capture_output=True, text=True).stdout.strip()


def main(args):
    texts = {name: (ROOT / name).read_text() for name in PLACES}
    if args == ["--check"]:
        found = {name: re.findall(PLACES[name], text) for name, text in texts.items()}
        versions = {name: [version for _, version, _ in all] for name, all in found.items()}
        first = versions["package.blood"]
        if len(first) != 1 or any(other != first for other in versions.values()):
            sys.exit(f"version: the places differ: {versions}")
        return
    if len(args) > 1 or (args and not TAG.fullmatch(args[0])):
        sys.exit(__doc__)
    version = args[0][1:] if args else after(last_tag())
    for name, text in texts.items():
        new, count = re.subn(PLACES[name], rf"\g<1>{version}\g<3>", text)
        if count != 1:
            sys.exit(f"version: {name} names it {count} times, not once")
        if new != text:
            (ROOT / name).write_text(new)
            print(f"{name}: {version}")


main(sys.argv[1:])
