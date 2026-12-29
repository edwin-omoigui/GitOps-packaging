"""Versions, ranges, and the rule that picks a channel."""

from __future__ import annotations

import re
from dataclasses import dataclass
from fnmatch import fnmatchcase
from functools import total_ordering
from operator import eq, ge, gt, le, lt

from .common import PipelineError

RELEASE_REFS = ("refs/heads/main", "refs/heads/master", "refs/heads/release/*")

_NUMBER = r"(0|[1-9][0-9]*)"
_SEMVER = re.compile(rf"{_NUMBER}\.{_NUMBER}\.{_NUMBER}(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?")
_COMPARATOR = re.compile(r"(\^|~|>=|<=|>|<|=)?(.+)")
_OPERATORS = {"=": eq, ">=": ge, "<=": le, ">": gt, "<": lt}


@total_ordering
@dataclass(frozen=True)
class Version:
    """A semantic version. Build metadata is refused because an OCI tag cannot hold a plus sign."""

    major: int
    minor: int
    patch: int
    prerelease: tuple[str, ...] = ()

    @classmethod
    def parse(cls, text: str) -> Version:
        match = _SEMVER.fullmatch(text)
        prerelease = tuple(match[4].split(".")) if match and match[4] else ()
        if not match or any(re.fullmatch(r"0[0-9]+", part) for part in prerelease):
            raise PipelineError("bad-version", f"{text!r} is not a semantic version")
        return cls(int(match[1]), int(match[2]), int(match[3]), prerelease)

    @property
    def is_scratch(self) -> bool:
        """Scratch builds are for trying things out. They never reach edge, or a stage after the first."""
        return "scratch" in self.prerelease

    def _order(self) -> tuple:
        # Numbers sort before words, and a release sorts after its own prereleases.
        parts = tuple((0, int(part), "") if part.isdigit() else (1, 0, part) for part in self.prerelease)
        return self.major, self.minor, self.patch, not self.prerelease, parts

    def __lt__(self, other: Version) -> bool:
        return self._order() < other._order()

    def __str__(self) -> str:
        release = f"{self.major}.{self.minor}.{self.patch}"
        return f"{release}-{'.'.join(self.prerelease)}" if self.prerelease else release


def matches(range_text: str, version: Version, include_prerelease: bool = False) -> bool:
    """Check a version against a range: exact, ^, ~, *, or comparators separated by spaces.

    A prerelease has to be asked for, with include_prerelease or as the exact version.
    """
    bounds = [bound for token in range_text.split() if token != "*" for bound in _bounds(token, range_text)]
    if version.prerelease and not include_prerelease and bounds != [("=", version)]:
        return False
    return all(_OPERATORS[operator](version, bound) for operator, bound in bounds)


def _bounds(token: str, range_text: str) -> list[tuple[str, Version]]:
    operator, text = _COMPARATOR.fullmatch(token).groups()
    try:
        low = Version.parse(text)
    except PipelineError as error:
        raise PipelineError("bad-range", f"{range_text!r} is not a version range") from error
    if operator not in ("^", "~"):
        return [(operator or "=", low)]
    if operator == "~" or (low.major == 0 and low.minor > 0):
        high = Version(low.major, low.minor + 1, 0, ("0",))
    elif low.major > 0:
        high = Version(low.major + 1, 0, 0, ("0",))
    else:
        high = Version(0, 0, low.patch + 1, ("0",))
    return [(">=", low), ("<", high)]


@dataclass(frozen=True)
class Trigger:
    """What started a run. github.py and local.py each make one."""

    ref: str
    sha: str  # the commit on GitHub, a hash of the source folders on your machine
    who: str  # pr<number>, ci or local

    @property
    def is_pull_request(self) -> bool:
        return self.who.startswith("pr")


def choose_channel(version: str, trigger: Trigger) -> tuple[str, str]:
    """Return the channel and the final version. The first rule that applies wins.

    1. A version already marked scratch stays exactly as it is and never reaches edge.
    2. A build from a release branch goes to edge with its version unchanged.
    3. Everything else goes to scratch, with a suffix that says who built it from what.
    """
    parsed = Version.parse(version)
    if parsed.is_scratch:
        return "scratch", version
    if any(fnmatchcase(trigger.ref, pattern) for pattern in RELEASE_REFS):
        return "edge", version
    joiner = "." if parsed.prerelease else "-"
    return "scratch", f"{version}{joiner}scratch.{trigger.who}.g{trigger.sha[:7]}"
