"""What it takes to get into the registry, and what happens when something is already there."""

import gzip
import json
from dataclasses import replace

import pytest
from helpers import edit, refused

from pipeline.build import build
from pipeline.common import read_files, sha256
from pipeline.local import build_all, read_trigger, release
from pipeline.oci import Registry, gzip_stored, tar
from pipeline.publish import publish


def outcomes(repo, trigger="main"):
    results = release(repo, read_trigger(repo, trigger))
    return {f"{result.handoff.kind}-{result.handoff.name}": result.outcome for result in results}


def test_publishing_the_same_source_again_changes_nothing(repo):
    assert set(outcomes(repo).values()) == {"published"}
    before = read_files(repo.registry)
    assert set(outcomes(repo).values()) == {"unchanged"}
    assert read_files(repo.registry) == before


def test_new_code_needs_a_new_version(repo):
    outcomes(repo)
    before = read_files(repo.registry)
    edit(repo.root / "images" / "orders-api" / "main.py", "import", "# changed\nimport")
    with refused("conflict", "orders-api"):
        outcomes(repo)
    assert read_files(repo.registry) == before
    edit(repo.root / "VERSION", "1.0.0", "1.0.1")
    assert set(outcomes(repo).values()) == {"published"}


def test_a_package_that_was_published_halfway_is_finished(repo):
    deployment, _ = build(repo, "package", "postgres", read_trigger(repo, "main")).outputs
    Registry(repo.registry).push(deployment.reference, deployment.artifact)
    assert outcomes(repo)["package-postgres"] == "resumed"
    assert outcomes(repo)["package-postgres"] == "unchanged"


def test_a_package_whose_deployment_is_gone_is_not_trusted(repo):
    _, package = build(repo, "package", "postgres", read_trigger(repo, "main")).outputs
    Registry(repo.registry).push(package.reference, package.artifact)
    with refused("conflict", "package postgres 1.0.0"):
        outcomes(repo)


def test_packages_are_published_after_everything_they_point_to(repo):
    run_id, needs, sealer = build_all(repo, read_trigger(repo, "main"))
    backwards = dict(reversed(needs.items()))
    results = publish(Registry(repo.registry), repo.handoffs(run_id), backwards, sealer)
    assert [result.handoff.kind for result in results][-2:] == ["package", "package"]


IMAGE = "image-orders-api"


def changed_after_the_build(folder, needs, sealer):
    archive = folder / f"{IMAGE}.tar"
    archive.write_bytes(archive.read_bytes() + b"more")


def never_sealed(folder, needs, sealer):
    (folder / f"{IMAGE}.tar.seal.json").unlink()


def sealed_with_another_key(folder, needs, sealer):
    replace(sealer, key=b"a guess").seal(folder, needs[IMAGE]["outputs"]["handoff"])


def sealed_in_another_run(folder, needs, sealer):
    replace(sealer, run_id="99").seal(folder, needs[IMAGE]["outputs"]["handoff"])


def sealed_for_another_commit(folder, needs, sealer):
    replace(sealer, source_sha="b" * 40).seal(folder, needs[IMAGE]["outputs"]["handoff"])


def a_test_failed(folder, needs, sealer):
    needs["tests"] = {"result": "failure", "outputs": {}}


def built_but_not_waited_for(folder, needs, sealer):
    del needs[IMAGE]


def announced_twice(folder, needs, sealer):
    needs["again"] = needs[IMAGE]


@pytest.mark.parametrize(
    ("problem", "code"),
    [
        (changed_after_the_build, "handoff-changed"),
        (never_sealed, "seal-missing"),
        (sealed_with_another_key, "seal-invalid"),
        (sealed_in_another_run, "seal-mismatch"),
        (sealed_for_another_commit, "seal-refused"),
        (a_test_failed, "job-failed"),
        (built_but_not_waited_for, "handoff-unlisted"),
        (announced_twice, "duplicate-destination"),
    ],
)
def test_one_problem_stops_the_whole_run(repo, problem, code):
    run_id, needs, sealer = build_all(repo, read_trigger(repo, "main"))
    with refused(code):
        problem(repo.handoffs(run_id), needs, sealer)
        publish(Registry(repo.registry), repo.handoffs(run_id), needs, sealer)
    assert not repo.registry.exists()


def test_an_edge_package_refuses_a_scratch_image(repo):
    main, pull_request = read_trigger(repo, "main"), read_trigger(repo, "pr:61")
    parts = [build(repo, "chart", "orders", main), build(repo, "image", "orders-api", pull_request)]
    with refused("scratch-in-edge", "images/scratch/orders-api"):
        build(repo, "package", "orders", main, [part.outputs[0].reference for part in parts])


def test_an_edge_package_refuses_to_depend_on_a_scratch_package(repo):
    outcomes(repo, "local")
    trial = repo.root / "packages" / "orders" / "trial-cluster.yaml"
    edit(trial, "url: ./packages", "url: oci://registry.example.com/demo/packages/scratch")
    with refused("scratch-in-edge", "postgres 1.0.0-scratch.local"):
        outcomes(repo)


def test_a_package_that_nobody_could_install_is_not_published(repo):
    edit(repo.root / "packages" / "postgres" / "package.yaml", "version: 16.2.0", "version: 15.0.0")
    with refused("unsolvable", "database ^16.0.0"):
        outcomes(repo)
    assert not repo.registry.exists()


def test_the_registry_notices_damaged_content(repo):
    outcomes(repo)
    registry, repository = Registry(repo.registry), "registry.example.com/demo/images/edge/orders-api"
    digest = registry.tags(repository)["1.0.0"]
    (repo.registry / repository / "blobs" / "sha256" / digest.removeprefix("sha256:")).write_bytes(b"{}")
    with refused("corrupt-content"):
        registry.pull(repository, digest)


def test_archives_do_not_depend_on_the_machine():
    """If this digest changes, so does the digest of everything that gets published."""
    archive = gzip_stored(tar({"b.txt": b"two\n", "a/a.txt": b"one\n"}))
    assert sha256(archive) == "sha256:9a6c22bcbd3826e73a3be96f91d41e5c901f711eae16badbbc2db9f8e5405d0d"


def test_the_image_describes_its_own_layer(repo):
    """Container tools unpack a layer and compare it with the digest in the image config."""
    image = build(repo, "image", "orders-api", read_trigger(repo, "main")).outputs[0].artifact
    config = json.loads(image.blobs[json.loads(image.manifest)["config"]["digest"]])
    assert config["rootfs"]["diff_ids"] == [sha256(gzip.decompress(data)) for _, data in image.layers]


@pytest.mark.parametrize("size", [0, 1, 65535, 65536, 200_000])
def test_every_gzip_reader_can_open_our_archives(size):
    assert gzip.decompress(gzip_stored(b"x" * size)) == b"x" * size
