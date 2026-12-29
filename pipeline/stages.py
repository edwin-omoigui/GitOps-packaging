"""The way to production. The first stage picks versions, and every other stage receives them."""

from __future__ import annotations

import json
import shutil
from collections.abc import Collection
from dataclasses import dataclass

from .common import PipelineError, Repo, from_yaml, pretty_json, read_files, sha256, write_file
from .compile import compile_stage
from .deploy import running_lock
from .solve import check_lock, read_definition, solve
from .versions import Version


@dataclass(frozen=True)
class Stage:
    name: str
    receives_from: str | None
    needs_approval: bool


def find_stage(repo: Repo, name: str) -> Stage:
    path = repo.root / "environments" / "stages.yaml"
    for entry in from_yaml(path.read_bytes(), path.name)["stages"]:
        if entry["name"] == name:
            return Stage(name, entry.get("from"), entry.get("approval", False))
    raise PipelineError("unknown-stage", f"{name!r} is not in environments/stages.yaml")


def current_lock(repo: Repo, name: str) -> dict | None:
    path = repo.environment(name) / "package.lock.json"
    return json.loads(path.read_bytes()) if path.is_file() else None


def refresh(repo: Repo, name: str, latest: bool = False, upgrade: Collection[str] = ()) -> dict:
    """Solve the first stage again and return its new lock.

    Locked versions stay where they still fit, so a new release never moves a cluster by
    accident. `upgrade` lets the named packages move, and `latest` lets all of them move.
    """
    stage = find_stage(repo, name)
    if stage.receives_from:
        raise PipelineError("receives-lock", f"{name} gets its lock from {stage.receives_from}, so promote instead")
    before = current_lock(repo, name)
    locked = before["spec"]["packages"] if before else []
    unknown = sorted(set(upgrade) - {entry["name"] for entry in locked})
    if unknown:
        raise PipelineError("not-locked", f"{', '.join(unknown)} is not in the lock of {name}")
    keep = [entry["source"] for entry in locked if not latest and entry["name"] not in upgrade]
    definition = repo.environment(name) / "cluster.yaml"
    lock = solve(repo, read_definition(definition), keep)
    _save(repo, stage, definition.read_bytes(), lock)
    return lock


def check(repo: Repo, name: str) -> dict:
    """Prove that the lock and the generated files are what the pipeline would write. Returns the lock."""
    stage, lock = find_stage(repo, name), current_lock(repo, name)
    if lock is None:
        raise PipelineError("no-lock", f"{name} has no package.lock.json yet")
    folder = repo.environment(name)
    check_lock(repo, read_definition(folder / "cluster.yaml"), lock)
    expected, actual = _generate(repo, stage, lock), read_files(folder / "generated")
    different = sorted(path for path in expected.keys() | actual.keys() if expected.get(path) != actual.get(path))
    if different:
        raise PipelineError("generated-drift", f"{name}/generated/{', '.join(different)} was not made by the pipeline")
    return lock


def promote(repo: Repo, name: str, approved: bool = False) -> dict:
    """Give a stage the exact lock that the stage before it runs, and return that lock.

    Nothing is solved or built again. The digests stay the same, and only the stage's own
    configuration differs.
    """
    stage = find_stage(repo, name)
    if not stage.receives_from:
        raise PipelineError("first-stage", f"{name} is the first stage, so refresh it instead")
    source = repo.environment(stage.receives_from)
    lock = check(repo, stage.receives_from)
    if running_lock(repo, stage.receives_from) != sha256((source / "package.lock.json").read_bytes()):
        raise PipelineError("not-proven", f"{stage.receives_from} does not run this lock yet")
    if stage.needs_approval and not approved:
        raise PipelineError("approval-required", f"{name} needs a person to approve the promotion")
    _save(repo, stage, (source / "cluster.yaml").read_bytes(), lock)
    return lock


def _generate(repo: Repo, stage: Stage, lock: dict) -> dict[str, bytes]:
    """What belongs in generated/. Only the first stage may run scratch builds."""
    scratch = [entry["name"] for entry in lock["spec"]["packages"] if Version.parse(entry["version"]).is_scratch]
    if scratch and stage.receives_from:
        raise PipelineError("scratch-refused", f"{stage.name} does not take scratch builds: {', '.join(scratch)}")
    return compile_stage(repo, stage.name, lock)


def _save(repo: Repo, stage: Stage, definition: bytes, lock: dict) -> None:
    """Write a stage. Generating comes first, so a mistake leaves the stage as it was."""
    generated = _generate(repo, stage, lock)
    folder = repo.environment(stage.name)
    write_file(folder / "cluster.yaml", definition)
    write_file(folder / "package.lock.json", pretty_json(lock))
    if (folder / "generated").exists():
        shutil.rmtree(folder / "generated")
    for path, data in generated.items():
        write_file(folder / "generated" / path, data)
