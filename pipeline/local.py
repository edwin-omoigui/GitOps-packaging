"""The same jobs as ci.yml, one after another on your machine."""

from __future__ import annotations

import re

from .build import build
from .common import PipelineError, Repo, content_digest, read_files, subfolders
from .handoff import save
from .oci import Reference, Registry
from .publish import Result, publish
from .seal import Sealer, local_key
from .versions import Trigger


def read_trigger(repo: Repo, name: str) -> Trigger:
    """Act as a push to `main`, as a pull request (`pr:61`), or as yourself (`local`)."""
    sha = _source_sha(repo)
    pull = re.fullmatch(r"pr:([0-9]+)", name)
    if pull:
        return Trigger(f"refs/pull/{pull[1]}/merge", sha, f"pr{pull[1]}")
    if name == "main":
        return Trigger("refs/heads/main", sha, "ci")
    if name == "local":
        return Trigger("local", sha, "local")
    raise PipelineError("bad-trigger", f"{name!r} is not main, local or pr:<number>")


def _source_sha(repo: Repo) -> str:
    """Name the source by its content, so this works without a commit, or without git at all."""
    files = {"VERSION": repo.version.encode()}
    for folder in ("images", "charts", "packages"):
        files |= {f"{folder}/{path}": data for path, data in read_files(repo.root / folder).items()}
    return content_digest(files).removeprefix("sha256:")[:40]


def build_all(repo: Repo, trigger: Trigger) -> tuple[str, dict, Sealer]:
    """Build and seal everything. Returns the run id, the `needs` of the publish job, and the sealer."""
    run_id = str(max(map(int, subfolders(repo.out / "handoffs")), default=0) + 1)
    sealer = Sealer(run_id, trigger.sha, local_key(repo))
    needs: dict[str, dict] = {}
    references: list[Reference] = []
    for kind in ("image", "chart", "package"):
        for name in subfolders(repo.root / f"{kind}s"):
            handoff = build(repo, kind, name, trigger, references)
            announced = save(repo.handoffs(run_id), handoff)
            sealer.seal(repo.handoffs(run_id), announced)
            needs[f"{kind}-{name}"] = {"result": "success", "outputs": {"handoff": announced}}
            references.append(handoff.outputs[-1].reference)
    return run_id, needs, sealer


def release(repo: Repo, trigger: Trigger) -> list[Result]:
    """Build, seal, verify and publish. A pull request stops after verifying."""
    run_id, needs, sealer = build_all(repo, trigger)
    registry = Registry(repo.registry)
    return publish(registry, repo.handoffs(run_id), needs, sealer, verify_only=trigger.is_pull_request)
