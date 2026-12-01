#!/usr/bin/env python3
"""Work out the next release's version, from the releases' tags.

Stable versions have two digits after the point: 1.00, 1.01 … 1.99, then
2.00. Tags are the bare version, with no "v" in front, and the version lives
in the integration's manifest.json.

- minor: the next hundredth after the last stable release, so 1.02 is
  followed by 1.03, and 1.99 by 2.00.
- major: the next whole number, so 1.02 is followed by 2.00.
- --beta: a pre-release on the way to that version instead. Betas are named
  after the version they lead to, as major.minor.0bN, so 1.3.0b1, then
  1.3.0b2, come before 1.03, and 2.0.0b1 before 2.00. Home Assistant doesn't
  load a version like 1.03b1, but it loads 1.3.0b1 and orders it between
  1.02 and 1.03, as the Marketplace does. Releasing the version itself, with
  the same choice and no --beta, ends its betas.

Before the first stable release, both lead to the version its betas lead to,
such as 1.00 after 1.0.0b4.

  python3 scripts/bump_version.py minor                  # print the next version
  python3 scripts/bump_version.py major --beta           # the next major's beta
  python3 scripts/bump_version.py minor --write          # and save it in manifest.json

The Release workflow (.github/workflows/release.yml) runs this, and reads the
version, the release its notes start from, and whether it's a pre-release from
what it prints.
"""

from __future__ import annotations

import argparse
from collections.abc import Iterable
import json
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parent.parent
MANIFEST = ROOT / "custom_components" / "sailcast" / "manifest.json"
BUMPS = ("minor", "major")
# A stable release, such as 1.00 or 2.17.
STABLE = re.compile(r"([1-9]\d*)\.(\d{2})")
# A beta, named after the version it leads to, such as 1.3.0b2 for 1.03.
BETA = re.compile(r"(0|[1-9]\d*)\.(0|[1-9]\d*)\.0b([1-9]\d*)")
MANIFEST_VERSION = re.compile(r'"version"\s*:\s*"[^"]*"')
# A stable version's minor part runs up to 99.
TOP_MINOR = 99

# Major and minor, then the beta's number, or None for a stable release.
type Version = tuple[int, int, int | None]


def git(*args: str) -> str:
    """Run git in the repository and return its output."""
    return subprocess.run(
        ["git", *args], check=True, capture_output=True, text=True, cwd=ROOT
    ).stdout


def parse(tag: str) -> Version | None:
    """Return the version a tag names, or None if it isn't a release's."""
    if match := STABLE.fullmatch(tag):
        return int(match[1]), int(match[2]), None
    if match := BETA.fullmatch(tag):
        minor = int(match[2])
        return (int(match[1]), minor, int(match[3])) if minor <= TOP_MINOR else None
    return None


def format_version(version: Version) -> str:
    """Write a version as its tag, such as 1.00, or 1.0.0b4 for a beta."""
    major, minor, beta = version
    if beta is None:
        return f"{major}.{minor:02d}"
    return f"{major}.{minor}.0b{beta}"


def _order(version: Version) -> tuple[int, int, bool, int]:
    """Sort a version after its betas, and its betas by number."""
    major, minor, beta = version
    return major, minor, beta is None, beta or 0


def _target(released: list[Version], bump: str) -> tuple[int, int]:
    """Return the stable version a minor or major release leads to."""
    stable = [version for version in released if version[2] is None]
    if not stable:
        # Before the first stable release: the one its betas lead to.
        major, minor, _ = released[-1]
        return major, minor
    major, minor, _ = stable[-1]
    if bump == "major" or minor == TOP_MINOR:
        return major + 1, 0
    return major, minor + 1


def next_release(tags: Iterable[str], bump: str, beta: bool = False) -> tuple[str, str]:
    """Return the next version, and the release its notes list changes since.

    A beta's notes start from the release before it. A stable release's start
    from the stable release before it, so they also list what its betas
    brought; the first one's start from the first beta.
    """
    if bump not in BUMPS:
        raise ValueError(f"a release is {' or '.join(BUMPS)}, not {bump}")
    released = sorted(filter(None, map(parse, tags)), key=_order)
    if not released:
        raise ValueError("there's no release to follow")
    major, minor = _target(released, bump)
    version: Version = (major, minor, None)
    if beta:
        # The next number for its version's betas, so a version's betas
        # count on even when another version's came in between.
        version = (
            major,
            minor,
            1
            + max(
                (old[2] or 0 for old in released if old[:2] == version[:2]), default=0
            ),
        )
    before = [old for old in released if _order(old) < _order(version)]
    if not beta:
        before = [old for old in before if old[2] is None]
    return format_version(version), format_version(
        before[-1] if before else released[0]
    )


def write_version(path: Path, version: str) -> None:
    """Change only the version in manifest.json, keeping its formatting."""
    text = path.read_text()
    manifest = json.loads(text)
    updated, count = MANIFEST_VERSION.subn(f'"version": "{version}"', text)
    if count != 1 or json.loads(updated) != {**manifest, "version": version}:
        raise SystemExit(f"{path}: couldn't find the version to change")
    path.write_text(updated)


def main() -> int:
    """Print the next release, and save its version with --write."""
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("bump", choices=BUMPS, help="a minor or a major release")
    parser.add_argument(
        "--beta", action="store_true", help="a pre-release on the way to it"
    )
    parser.add_argument(
        "--write", action="store_true", help="save the version in manifest.json"
    )
    args = parser.parse_args()

    try:
        version, since = next_release(
            git("tag", "--list").split(), args.bump, args.beta
        )
    except ValueError as err:
        print(f"Can't work out the version: {err}", file=sys.stderr)
        return 1
    if args.write:
        write_version(MANIFEST, version)
    print(f"version={version}")
    print(f"previous={since}")
    print(f"prerelease={'true' if args.beta else 'false'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
