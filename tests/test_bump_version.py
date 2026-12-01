"""Tests for working out the next release's version."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import ModuleType

from awesomeversion import AwesomeVersion, AwesomeVersionStrategy
import pytest

ROOT = Path(__file__).resolve().parent.parent
# What Home Assistant accepts in a custom integration's version (loader.py).
HOME_ASSISTANT_STRATEGIES = [
    AwesomeVersionStrategy.CALVER,
    AwesomeVersionStrategy.SEMVER,
    AwesomeVersionStrategy.SIMPLEVER,
    AwesomeVersionStrategy.BUILDVER,
    AwesomeVersionStrategy.PEP440,
]


@pytest.fixture(name="script")
def script_fixture() -> ModuleType:
    """Load the script the Release workflow runs."""
    spec = importlib.util.spec_from_file_location(
        "bump_version", ROOT / "scripts" / "bump_version.py"
    )
    assert spec
    assert spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(
    ("tags", "bump", "beta", "version", "previous"),
    [
        # Before the first stable release, its betas count on.
        (["1.0.0b1"], "minor", True, "1.0.0b2", "1.0.0b1"),
        # Tags are compared as versions, and other tags are left out.
        (
            ["1.0.0b2", "1.0.0b10", "1.0.0b9", "v0.1", "1.1", "draft"],
            "minor",
            True,
            "1.0.0b11",
            "1.0.0b10",
        ),
        # The first stable release lists what changed since the first beta,
        # whichever was asked for.
        (["1.0.0b1", "1.0.0b2", "1.0.0b4"], "minor", False, "1.00", "1.0.0b1"),
        (["1.0.0b1", "1.0.0b4"], "major", False, "1.00", "1.0.0b1"),
        # Then a minor release adds one hundredth, and lists what changed
        # since the last stable one.
        (["1.0.0b4", "1.00"], "minor", False, "1.01", "1.00"),
        (["1.00", "1.09", "1.08"], "minor", False, "1.10", "1.09"),
        (["1.98", "1.99"], "minor", False, "2.00", "1.99"),
        (["2.00", "2.01"], "minor", False, "2.02", "2.01"),
        # A major release is the next whole number.
        (["1.00", "1.02"], "major", False, "2.00", "1.02"),
        (["2.17"], "major", False, "3.00", "2.17"),
        # Betas lead to the version they're named after, counting on.
        (["1.02"], "minor", True, "1.3.0b1", "1.02"),
        (["1.02", "1.3.0b1"], "minor", True, "1.3.0b2", "1.3.0b1"),
        (["1.09"], "minor", True, "1.10.0b1", "1.09"),
        (["1.99"], "minor", True, "2.0.0b1", "1.99"),
        (["1.02"], "major", True, "2.0.0b1", "1.02"),
        (["1.02", "2.0.0b1", "2.0.0b2"], "major", True, "2.0.0b3", "2.0.0b2"),
        # Releasing the version itself ends its betas, and its notes list
        # everything since the last stable release.
        (["1.02", "1.3.0b1", "1.3.0b2"], "minor", False, "1.03", "1.02"),
        (["1.02", "2.0.0b1"], "major", False, "2.00", "1.02"),
        # A fix can go out while the next major's betas run, and a beta of
        # the major after it lists what changed since the last of its own.
        (["1.02", "2.0.0b1"], "minor", False, "1.03", "1.02"),
        (["1.02", "2.0.0b1"], "minor", True, "1.3.0b1", "1.02"),
        (["1.02", "2.0.0b1", "1.03"], "major", True, "2.0.0b2", "2.0.0b1"),
    ],
)
def test_next_release(
    script: ModuleType,
    *,
    tags: list[str],
    bump: str,
    beta: bool,
    version: str,
    previous: str,
) -> None:
    """The next version follows the releases' tags."""
    assert script.next_release(tags, bump, beta) == (version, previous)


def test_versions_home_assistant_loads(script: ModuleType) -> None:
    """Every version the script makes is one Home Assistant accepts and orders.

    A long run of betas, minor and major releases, in the order they'd come,
    gives versions that keep rising, as Home Assistant and the Marketplace
    compare them.
    """
    tags = ["1.0.0b4"]
    steps = [("minor", False), ("minor", True), ("minor", True), ("minor", False)]
    steps += [("major", True), ("major", False)] + [("minor", False)] * 99
    steps += [("minor", True), ("minor", False), ("major", True), ("major", False)]
    for bump, beta in steps:
        tags.append(script.next_release(tags, bump, beta)[0])
    assert tags[1:7] == ["1.00", "1.1.0b1", "1.1.0b2", "1.01", "2.0.0b1", "2.00"]
    assert tags[-5:] == ["2.99", "3.0.0b1", "3.00", "4.0.0b1", "4.00"]
    assert all(script.format_version(script.parse(tag)) == tag for tag in tags)
    versions = [
        AwesomeVersion(tag, ensure_strategy=HOME_ASSISTANT_STRATEGIES) for tag in tags
    ]
    assert versions == sorted(versions)
    assert len(set(versions)) == len(versions)


def test_unknown_bump(script: ModuleType) -> None:
    """A release is minor or major."""
    with pytest.raises(ValueError, match="minor or major"):
        script.next_release(["1.02"], "stable")


def test_no_release_yet(script: ModuleType) -> None:
    """Without a release to follow, there's no next version."""
    with pytest.raises(ValueError, match="no release"):
        script.next_release(["draft"], "minor", beta=True)


def test_write_version(script: ModuleType, tmp_path: Path) -> None:
    """Only the version changes in the manifest, which keeps its formatting."""
    text = script.MANIFEST.read_text()
    manifest = tmp_path / "manifest.json"
    manifest.write_text(text)

    script.write_version(manifest, "9.99")
    old = json.loads(text)["version"]
    assert manifest.read_text() == text.replace(
        f'"version": "{old}"', '"version": "9.99"'
    )
