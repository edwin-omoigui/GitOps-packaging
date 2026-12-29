"""The only code that writes to the registry. It checks everything first, then writes once."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .common import PipelineError
from .handoff import Handoff
from .oci import Registry
from .seal import Sealer


@dataclass(frozen=True)
class Result:
    handoff: Handoff
    outcome: str  # published, resumed, unchanged or verified


def publish(registry: Registry, folder: Path, needs: dict, sealer: Sealer, verify_only: bool = False) -> list[Result]:
    """Verify every handoff of a run, then publish them all.

    `needs` has the shape of GitHub's `toJSON(needs)`: the result and outputs of every job
    this one waited for. With verify_only every check still runs, but nothing is written.
    """
    handoffs = _verify(folder, needs, sealer)
    plan = [(handoff, _outcome(registry, handoff)) for handoff in handoffs]
    conflicts = [
        f"{handoff.kind} {handoff.name} {handoff.version}" for handoff, outcome in plan if outcome == "conflict"
    ]
    if conflicts:
        raise PipelineError(
            "conflict", f"{', '.join(conflicts)} already published with other content. Choose a new version"
        )
    if verify_only:
        return [Result(handoff, "verified") for handoff in handoffs]
    for handoff, outcome in plan:
        if outcome != "unchanged":
            _write(registry, handoff)
    return [Result(handoff, outcome) for handoff, outcome in plan]


def _verify(folder: Path, needs: dict, sealer: Sealer) -> list[Handoff]:
    failed = sorted(job for job, need in needs.items() if need["result"] != "success")
    if failed:
        raise PipelineError("job-failed", f"{', '.join(failed)} did not succeed")
    outputs = [need.get("outputs") or {} for need in needs.values()]
    announced = [each["handoff"] for each in outputs if each.get("handoff")]
    if not announced:
        raise PipelineError("nothing-to-publish", "no job announced a handoff")
    present = {path.name for path in folder.glob("*.tar")}
    unlisted = sorted(present - {entry.partition("@")[0] for entry in announced})
    if unlisted:
        raise PipelineError("handoff-unlisted", f"{', '.join(unlisted)} was built, but publish does not wait for it")

    handoffs = [sealer.verify(folder, entry) for entry in announced]
    destinations = [f"{o.reference.repository}:{o.reference.tag}" for h in handoffs for o in h.outputs]
    repeated = sorted({destination for destination in destinations if destinations.count(destination) > 1})
    if repeated:
        raise PipelineError("duplicate-destination", f"{', '.join(repeated)} would be written twice")
    return sorted(handoffs, key=lambda handoff: handoff.kind == "package")  # what packages point to goes first


def _outcome(registry: Registry, handoff: Handoff) -> str:
    """Compare what is about to be written with what is already there."""
    states = []
    for output in handoff.outputs:
        current = registry.tags(output.reference.repository).get(output.reference.tag)
        states.append("absent" if current is None else "same" if current == output.reference.digest else "different")
    if all(state == "absent" for state in states):
        return "published"
    if all(state == "same" for state in states):
        return "unchanged"
    if states == ["same", "absent"]:
        return "resumed"  # an earlier run stopped between the deployment and its package
    return "conflict"


def _write(registry: Registry, handoff: Handoff) -> None:
    for output in handoff.outputs:
        registry.push(output.reference, output.artifact)
        registry.pull(output.reference.repository, output.reference.digest)  # read it back
