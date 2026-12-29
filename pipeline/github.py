"""The jobs of .github/workflows. Each function is one job and reads what GitHub gives it."""

from __future__ import annotations

import json
import re
from collections.abc import Collection, Mapping

from .build import build
from .common import PipelineError, Repo, from_yaml
from .handoff import save
from .oci import Reference, Registry
from .publish import Result, publish
from .seal import Sealer
from .versions import Trigger

WORKFLOW = ".github/workflows/ci.yml"


def read_trigger(env: Mapping[str, str]) -> Trigger:
    if env["GITHUB_EVENT_NAME"] == "pull_request_target":
        raise PipelineError("event-refused", "pull_request_target gives untrusted code access to secrets")
    pull = re.fullmatch(r"refs/pull/([0-9]+)/merge", env["GITHUB_REF"])
    return Trigger(env["GITHUB_REF"], env["GITHUB_SHA"], f"pr{pull[1]}" if pull else "ci")


def build_job(repo: Repo, env: Mapping[str, str], kind: str, name: str) -> dict[str, str]:
    """Build one artifact and return the job's outputs. This job has no key and no credentials."""
    references = [Reference.parse(text) for text in env.get("REFERENCES", "").split()]
    handoff = build(repo, kind, name, read_trigger(env), references)
    announced = save(repo.handoffs(env["GITHUB_RUN_ID"]), handoff)
    return {"reference": str(handoff.outputs[-1].reference), "handoff": announced}


def seal_job(repo: Repo, env: Mapping[str, str], announced: str) -> None:
    """Sign what a build announced. It runs on another machine than the build."""
    _sealer(env).seal(repo.handoffs(env["GITHUB_RUN_ID"]), announced)


def publish_job(repo: Repo, env: Mapping[str, str]) -> list[Result]:
    """Verify everything, then publish. A pull request stops after verifying."""
    registry, folder = Registry(repo.registry), repo.handoffs(env["GITHUB_RUN_ID"])
    verify_only = read_trigger(env).is_pull_request
    return publish(registry, folder, json.loads(env["NEEDS"]), _sealer(env), verify_only)


def gate_job(repo: Repo, env: Mapping[str, str]) -> None:
    workflow = from_yaml((repo.root / WORKFLOW).read_bytes(), WORKFLOW)
    check_gate(workflow, env["GITHUB_JOB"], json.loads(env["NEEDS"]))


def check_gate(workflow: dict, gate: str, needs: dict, may_skip: Collection[str] = ()) -> None:
    """The one required check. It passes only when every other job is accounted for and succeeded."""
    problems = []
    if workflow["jobs"][gate].get("if") != "${{ always() }}":
        problems.append(f"{gate} needs `if: always()`, because GitHub counts a skipped check as passed")
    for job in sorted(set(workflow["jobs"]) - {gate} - set(needs)):
        problems.append(f"{gate} does not wait for {job}")
    for job, need in needs.items():
        if need["result"] != "success" and not (need["result"] == "skipped" and job in may_skip):
            problems.append(f"{job}: {need['result']}")
    if problems:
        raise PipelineError("gate-closed", "; ".join(problems))


def _sealer(env: Mapping[str, str]) -> Sealer:
    key = env.get("SEAL_KEY")
    if not key:
        raise PipelineError("no-seal-key", "add a repository secret named SEAL_KEY, for example 64 random characters")
    return Sealer(env["GITHUB_RUN_ID"], env["GITHUB_SHA"], key.encode())
