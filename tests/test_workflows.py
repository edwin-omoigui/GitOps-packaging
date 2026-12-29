"""The GitHub workflows, run job by job with the values GitHub would give them."""

import json
import re
from graphlib import TopologicalSorter

import pytest
import yaml
from helpers import ROOT, refused

from pipeline import github
from pipeline.common import subfolders

BUILD_FILE = "./.github/workflows/build.yml"
JOBS = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_bytes())["jobs"]
BUILDS = {name: job for name, job in JOBS.items() if job.get("uses") == BUILD_FILE}


def run_workflow(repo, event, ref):
    """Follow ci.yml: every build and seal job in order, then the publish job."""
    env = {"GITHUB_EVENT_NAME": event, "GITHUB_REF": ref, "GITHUB_SHA": "a" * 40, "GITHUB_RUN_ID": "7"}
    outputs = {}

    def fill_in(text):
        return re.sub(r"\$\{\{ needs\.([\w-]+)\.outputs\.(\w+) }}", lambda match: outputs[match[1]][match[2]], text)

    for name in TopologicalSorter({name: job.get("needs", []) for name, job in BUILDS.items()}).static_order():
        inputs = {key: fill_in(value) for key, value in BUILDS[name]["with"].items()}
        build_env = env | {"REFERENCES": inputs.get("references", "")}
        outputs[name] = github.build_job(repo, build_env, inputs["kind"], inputs["name"])
        github.seal_job(repo, env | {"SEAL_KEY": "secret"}, outputs[name]["handoff"])
    # A job without outputs has {} on GitHub, and null when `act` runs the workflow on your machine.
    needs = {name: {"result": "success", "outputs": outputs.get(name)} for name in JOBS["publish"]["needs"]}
    return github.publish_job(repo, env | {"SEAL_KEY": "secret", "NEEDS": json.dumps(needs)})


def test_a_pull_request_only_verifies(repo):
    results = run_workflow(repo, "pull_request", "refs/pull/61/merge")
    assert {result.outcome for result in results} == {"verified"}
    assert {result.handoff.version for result in results} == {"1.0.0-scratch.pr61.gaaaaaaa"}
    assert not repo.registry.exists()


def test_a_push_to_main_publishes_every_component(repo):
    results = run_workflow(repo, "push", "refs/heads/main")
    published = {(result.handoff.kind, result.handoff.name) for result in results if result.outcome == "published"}
    folders = {(kind, name) for kind in ("image", "chart", "package") for name in subfolders(ROOT / f"{kind}s")}
    assert published == folders, "every folder under images/, charts/ and packages/ needs a job in ci.yml"


def test_code_from_a_build_never_meets_the_key():
    jobs = yaml.safe_load((ROOT / BUILD_FILE).read_bytes())["jobs"]
    assert "SEAL_KEY" not in str(jobs["build"])
    assert "SEAL_KEY" in str(jobs["seal"])


def test_pull_request_target_is_refused(repo):
    with refused("event-refused"):
        run_workflow(repo, "pull_request_target", "refs/heads/main")


def test_the_gate_opens_only_when_every_job_succeeded():
    needs = {name: {"result": "success"} for name in JOBS["ci-gate"]["needs"]}
    github.check_gate({"jobs": JOBS}, "ci-gate", needs)

    skipped = needs | {"publish": {"result": "skipped"}}
    with refused("gate-closed", "publish"):
        github.check_gate({"jobs": JOBS}, "ci-gate", skipped)
    github.check_gate({"jobs": JOBS}, "ci-gate", skipped, may_skip=["publish"])


@pytest.mark.parametrize(
    ("jobs", "problem"),
    [
        (JOBS | {"scan": {}}, "scan"),
        (JOBS | {"ci-gate": {"needs": JOBS["ci-gate"]["needs"]}}, "always()"),
    ],
)
def test_the_gate_notices_a_hole_in_the_workflow(jobs, problem):
    needs = {name: {"result": "success"} for name in JOBS["ci-gate"]["needs"]}
    with refused("gate-closed", problem):
        github.check_gate({"jobs": jobs}, "ci-gate", needs)
