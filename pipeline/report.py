"""What the commands print."""

from __future__ import annotations

from .publish import Result


def say(text: str) -> None:
    print(f"   {text}".rstrip())


def show_results(results: list[Result]) -> None:
    for result in results:
        handoff = result.handoff
        digest = _short(str(handoff.outputs[-1].reference))
        say(f"{handoff.kind:<8} {handoff.name:<11} {handoff.version:<32} {digest}  {result.outcome}")


def show_lock(lock: dict, before: dict | None) -> None:
    """List what is locked now, and how that differs from the lock before it."""
    old = {entry["name"]: entry["version"] for entry in before["spec"]["packages"]} if before else {}
    for entry in lock["spec"]["packages"]:
        name, version = entry["name"], entry["version"]
        was = old.pop(name, None)
        note = "new" if was is None else "stays" if was == version else f"was {was}"
        say(f"locked   {name:<11} {version:<32} {_short(entry['source'])}  {note}")
    for name, version in old.items():
        say(f"removed  {name:<11} {version}")


def show_cluster(packages: list[dict]) -> None:
    for position, package in enumerate(packages, start=1):
        for workload in package["workloads"]:
            settings = " ".join(f"{key}={value}" for key, value in workload.get("values", {}).items())
            say(f"start {position}  {workload['name']:<21} {settings}")


def _short(reference: str) -> str:
    return reference.rpartition("sha256:")[2][:12]
