"""Which packages the solver picks, and how it explains that it cannot."""

import pytest
from helpers import edit, refused

from pipeline.common import API_VERSION, to_yaml
from pipeline.solve import Candidate, find_candidates, select


def package(name, version, rank=0, **spec):
    deployment = {"repository": "oci://example.com/x", "digest": f"sha256:{'0' * 64}", "entrypoint": "manifests"}
    document = {
        "apiVersion": API_VERSION,
        "kind": "Package",
        "metadata": {"name": name},
        "spec": {"version": version, "deployment": deployment, **spec},
    }
    return Candidate.read(f"{name}@{version}", rank, {"package.yaml": to_yaml(document)})


def needs(text, **options):
    name, _, wanted = text.partition(" ")
    return {"name": name, "range": wanted, **options}


def cluster(*asked, **spec):
    return {"metadata": {"name": "demo"}, "spec": {"requires": [needs(text) for text in asked], **spec}}


def picked(candidates, definition, keep=()):
    return sorted(str(candidate) for candidate in select(candidates, definition, keep))


DATABASE = {"name": "database", "version": "16.2.0"}


@pytest.mark.parametrize(
    ("candidates", "asked", "expected"),
    [
        pytest.param(
            [package("a", "1.0.0"), package("a", "1.1.0"), package("a", "2.0.0")],
            ["a ^1.0.0"],
            ["a 1.1.0"],
            id="the newest version that fits",
        ),
        pytest.param(
            [package("a", "1.0.0", rank=0), package("a", "1.1.0", rank=1)],
            ["a ^1.0.0"],
            ["a 1.0.0"],
            id="an earlier source before a newer version",
        ),
        pytest.param(
            [package("a", "1.0.0"), package("a", "1.1.0-rc.1")],
            ["a *"],
            ["a 1.0.0"],
            id="no prerelease unless someone asks",
        ),
        pytest.param(
            [package("postgres", "3.0.0", provides=[DATABASE])],
            ["database ^16.0.0"],
            ["postgres 3.0.0"],
            id="the version of a capability, not of the package behind it",
        ),
        pytest.param(
            [package("postgres", "99.0.0", provides=[DATABASE]), package("database", "16.0.0")],
            ["database ^16.0.0"],
            ["database 16.0.0"],
            id="the package with that very name before one that stands in for it",
        ),
        pytest.param(
            [
                package("a", "2.0.0", requires=[needs("b ^2.0.0")]),
                package("a", "1.0.0", requires=[needs("b ^1.0.0")]),
                package("b", "1.0.0"),
            ],
            ["a *"],
            ["a 1.0.0", "b 1.0.0"],
            id="an older version when the newest one leads nowhere",
        ),
        pytest.param(
            [package("a", "1.0.0", requires=[needs("b ^1.0.0", optional=True)]), package("b", "1.0.0")],
            ["a *"],
            ["a 1.0.0"],
            id="nothing for an optional requirement",
        ),
        pytest.param(
            [
                package("a", "1.0.0", requires=[needs("b ^1.0.0", optional=True)]),
                package("b", "1.0.0"),
                package("b", "2.0.0"),
            ],
            ["a *", "b *"],
            ["a 1.0.0", "b 1.0.0"],
            id="a version that fits an optional requirement",
        ),
        pytest.param(
            [
                package("a", "1.0.0", conflicts=[{"name": "b", "versionRange": "^2.0.0"}]),
                package("b", "1.0.0"),
                package("b", "2.0.0"),
            ],
            ["a *", "b *"],
            ["a 1.0.0", "b 1.0.0"],
            id="a version without a conflict",
        ),
    ],
)
def test_the_solver_picks(candidates, asked, expected):
    assert picked(candidates, cluster(*asked)) == expected


def test_a_locked_version_stays_until_it_no_longer_fits():
    candidates = [package("a", "1.0.0"), package("a", "1.1.0")]
    assert picked(candidates, cluster("a *"), keep=["a@1.0.0"]) == ["a 1.0.0"]
    assert picked(candidates, cluster("a >=1.1.0"), keep=["a@1.0.0"]) == ["a 1.1.0"]


def test_a_cluster_that_has_a_database_gets_no_package_for_it():
    candidates = [package("postgres", "3.0.0", provides=[DATABASE])]
    assert picked(candidates, cluster("database ^16.0.0", provides=[DATABASE])) == []


@pytest.mark.parametrize(
    ("candidates", "asked", "reason"),
    [
        ([], ["a *"], "nothing offers it"),
        ([package("a", "1.0.0")], ["a ^2.0.0"], "only 1.0.0"),
        (
            [package("a", "1.0.0", requires=[needs("b ^1.0.0")]), package("b", "1.0.0"), package("b", "2.0.0")],
            ["b ^2.0.0", "a *"],
            "b ^1.0.0",
        ),
        (
            [package("a", "1.0.0", conflicts=[{"name": "b"}]), package("b", "1.0.0")],
            ["a *", "b *"],
            "conflict",
        ),
    ],
)
def test_the_solver_explains_why_it_cannot(candidates, asked, reason):
    with refused("unsolvable", reason):
        select(candidates, cluster(*asked))


def test_one_version_cannot_have_two_contents(repo):
    (repo.root / "packages").rename(repo.root / "mirror")
    sources = [{"url": "./mirror"}, {"url": "./packages"}]
    package_file = repo.root / "packages" / "postgres" / "package.yaml"
    package_file.parent.mkdir(parents=True)
    package_file.write_bytes((repo.root / "mirror" / "postgres" / "package.yaml").read_bytes())
    edit(package_file, "version: 16.2.0", "version: 16.3.0")
    with refused("source-mismatch", "postgres"):
        find_candidates(repo, cluster("database *", sources=sources))
