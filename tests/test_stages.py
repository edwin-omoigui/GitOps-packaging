"""How a release reaches production, and what keeps the repository honest on the way."""

import shutil

import pytest
from helpers import edit, refused

from pipeline.common import read_files
from pipeline.compile import install_order, merge
from pipeline.deploy import deploy
from pipeline.local import read_trigger, release
from pipeline.stages import check, current_lock, promote, refresh


def publish_version(repo, version):
    (repo.root / "VERSION").write_text(version)
    release(repo, read_trigger(repo, "main"))


def versions(lock):
    return {entry["name"]: entry["version"] for entry in lock["spec"]["packages"]}


def test_a_new_release_moves_only_what_someone_asks_for(repo):
    publish_version(repo, "1.0.0")
    refresh(repo, "dev")
    publish_version(repo, "1.1.0")
    assert versions(refresh(repo, "dev")) == {"orders": "1.0.0", "postgres": "1.0.0"}
    assert versions(refresh(repo, "dev", upgrade=["orders"])) == {"orders": "1.1.0", "postgres": "1.0.0"}
    assert versions(refresh(repo, "dev", latest=True)) == {"orders": "1.1.0", "postgres": "1.1.0"}


def test_production_runs_what_dev_ran_with_its_own_settings(repo):
    publish_version(repo, "1.0.0")
    refresh(repo, "dev")
    dev = deploy(repo, "dev")
    promote(repo, "staging")
    deploy(repo, "staging")
    promote(repo, "production", approved=True)
    production = deploy(repo, "production")

    locks = {(repo.environment(stage) / "package.lock.json").read_bytes() for stage in ("dev", "staging", "production")}
    assert len(locks) == 1
    assert [package["name"] for package in production] == ["postgres", "orders"]
    in_dev, in_production = (packages[1]["workloads"][0] for packages in (dev, production))
    assert in_dev.pop("values") == {"replicas": 1, "logLevel": "debug"}
    assert in_production.pop("values") == {"replicas": 3, "logLevel": "info"}
    assert in_dev == in_production


def test_a_stage_cannot_run_a_chart_that_the_registry_lost(repo):
    publish_version(repo, "1.0.0")
    refresh(repo, "dev")
    shutil.rmtree(repo.registry / "registry.example.com/demo/charts/edge/orders")
    with refused("not-found"):
        deploy(repo, "dev")


def test_a_scratch_build_runs_on_dev_and_goes_no_further(repo):
    publish_version(repo, "1.0.0")
    refresh(repo, "dev")
    mine = release(repo, read_trigger(repo, "local"))[0].handoff.version
    cluster = repo.environment("dev") / "cluster.yaml"
    source = "{name: scratch, kind: PackageRegistry, url: oci://registry.example.com/demo/packages/scratch}"
    edit(cluster, "  requires:", f"    - {source}\n  requires:")
    edit(cluster, "^1.0.0", mine)
    assert versions(refresh(repo, "dev")) == {"orders": mine, "postgres": "1.0.0"}
    deploy(repo, "dev")
    with refused("scratch-refused", "staging does not take scratch builds: orders"):
        promote(repo, "staging")
    assert current_lock(repo, "staging") is None


def test_only_the_first_stage_chooses_versions(repo):
    with refused("receives-lock"):
        refresh(repo, "staging")
    with refused("first-stage"):
        promote(repo, "dev")


@pytest.mark.parametrize(
    ("path", "old", "new", "code"),
    [
        ("cluster.yaml", "^1.0.0", "~1.0.0", "lock-outdated"),
        ("package.lock.json", '"version": "1.0.0"', '"version": "1.0.1"', "lock-drift"),
        ("generated/orders.yaml", "logLevel: debug", "logLevel: error", "generated-drift"),
        ("configuration/orders/settings.yaml", "debug", "warn", "generated-drift"),
    ],
)
def test_an_edit_that_skips_the_pipeline_is_caught(repo, path, old, new, code):
    publish_version(repo, "1.0.0")
    refresh(repo, "dev")
    check(repo, "dev")
    edit(repo.environment("dev") / path, old, new)
    with refused(code):
        check(repo, "dev")


def test_settings_outside_the_schema_leave_the_stage_as_it_was(repo):
    publish_version(repo, "1.0.0")
    refresh(repo, "dev")
    before = read_files(repo.environment("dev") / "generated")
    edit(repo.environment("dev") / "configuration" / "orders" / "settings.yaml", "debug", "loud")
    with refused("bad-configuration", "logLevel"):
        refresh(repo, "dev")
    assert read_files(repo.environment("dev") / "generated") == before


def test_settings_merge_by_key_and_lists_are_replaced():
    common, stage = {"log": {"level": "info", "to": ["file", "screen"]}}, {"log": {"to": ["file"]}}
    assert merge(common, stage) == {"log": {"level": "info", "to": ["file"]}}


@pytest.mark.parametrize(
    ("waits_for", "code"),
    [({"a": ["b"]}, "dependency-missing"), ({"a": ["b"], "b": ["a"]}, "dependency-cycle")],
)
def test_a_startup_order_that_cannot_work_is_refused(waits_for, code):
    kustomizations = [
        {"metadata": {"name": name}, "spec": {"dependsOn": [{"name": other} for other in others]}}
        for name, others in waits_for.items()
    ]
    with refused(code):
        install_order(kustomizations)
