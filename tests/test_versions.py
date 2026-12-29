"""Which channel a build goes to, and which versions a range accepts."""

import pytest
from helpers import refused

from pipeline.versions import Trigger, Version, choose_channel, matches


@pytest.mark.parametrize(
    ("version", "ref", "who", "expected"),
    [
        ("1.2.0", "refs/heads/main", "ci", ("edge", "1.2.0")),
        ("1.2.0-rc.1", "refs/heads/release/1.2", "ci", ("edge", "1.2.0-rc.1")),
        ("1.2.0-scratch.me", "refs/heads/main", "ci", ("scratch", "1.2.0-scratch.me")),
        ("1.2.0", "refs/pull/61/merge", "pr61", ("scratch", "1.2.0-scratch.pr61.gabc1234")),
        ("1.2.0-alpha.3", "refs/pull/61/merge", "pr61", ("scratch", "1.2.0-alpha.3.scratch.pr61.gabc1234")),
        ("1.2.0", "refs/heads/feature/main", "ci", ("scratch", "1.2.0-scratch.ci.gabc1234")),
        ("1.2.0", "refs/tags/v1.2.0", "ci", ("scratch", "1.2.0-scratch.ci.gabc1234")),
        ("1.2.0", "local", "local", ("scratch", "1.2.0-scratch.local.gabc1234")),
    ],
)
def test_channel(version, ref, who, expected):
    assert choose_channel(version, Trigger(ref, "abc1234def", who)) == expected


@pytest.mark.parametrize(
    ("range_text", "accepted", "rejected"),
    [
        ("^1.2.0", ["1.2.0", "1.9.9"], ["1.1.9", "2.0.0", "1.3.0-rc.1"]),
        ("^0.2.0", ["0.2.5"], ["0.3.0"]),
        ("^0.0.3", ["0.0.3"], ["0.0.4"]),
        ("~1.2.0", ["1.2.9"], ["1.3.0"]),
        (">=1.0.0 <2.0.0", ["1.0.0", "1.5.0"], ["0.9.0", "2.0.0"]),
        ("1.0.0-rc.1", ["1.0.0-rc.1"], ["1.0.0", "1.0.0-rc.2"]),
        ("*", ["0.0.1", "9.0.0"], ["1.0.0-rc.1"]),
    ],
)
def test_range(range_text, accepted, rejected):
    assert [text for text in accepted + rejected if matches(range_text, Version.parse(text))] == accepted


def test_a_range_can_include_prereleases_but_not_those_of_the_next_major_version():
    assert matches("^1.0.0", Version.parse("1.1.0-rc.1"), include_prerelease=True)
    assert not matches("^1.0.0", Version.parse("2.0.0-rc.1"), include_prerelease=True)


def test_versions_sort_as_semver_says():
    ordered = ["1.0.0-alpha", "1.0.0-alpha.1", "1.0.0-alpha.beta", "1.0.0-beta.2", "1.0.0-beta.11"]
    ordered += ["1.0.0-rc.1", "1.0.0", "1.0.1"]
    assert [str(version) for version in sorted(map(Version.parse, reversed(ordered)))] == ordered


@pytest.mark.parametrize("text", ["1.0", "01.0.0", "1.0.0-01", "1.0.0+build", "v1.0.0"])
def test_a_version_that_cannot_be_a_tag_is_refused(text):
    with refused("bad-version"):
        Version.parse(text)
