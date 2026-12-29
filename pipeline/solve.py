"""Choose the packages a cluster runs, and write the answer down as a lock."""

from __future__ import annotations

from collections.abc import Collection, Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path

from .common import (
    API_VERSION,
    PipelineError,
    Repo,
    canonical_json,
    check_contract,
    content_digest,
    from_yaml,
    read_files,
    sha256,
    subfolders,
)
from .formats import unpack_package
from .oci import Registry
from .source import published_files
from .versions import Version, matches


@dataclass(frozen=True)
class Need:
    """One requirement, and who has it."""

    by: str
    name: str
    range: str
    include_prerelease: bool
    optional: bool

    @classmethod
    def read(cls, by: str, entry: dict) -> Need:
        prerelease, optional = entry.get("includePrerelease", False), entry.get("optional", False)
        return cls(by, entry["name"], entry["range"], prerelease, optional)

    def is_met_by(self, versions: Iterable[Version]) -> bool:
        return any(matches(self.range, version, self.include_prerelease) for version in versions)


@dataclass(frozen=True)
class Candidate:
    """One version of a package that the solver may choose."""

    name: str
    version: Version
    location: str
    rank: int  # the position of its source in the definition, where 0 is preferred
    spec: dict
    content: str

    @classmethod
    def read(cls, location: str, rank: int, files: dict[str, bytes]) -> Candidate:
        document = from_yaml(files.get("package.yaml", b""), location)
        check_contract(document, "package", location)
        name, spec = document["metadata"]["name"], document["spec"]
        return cls(name, Version.parse(spec["version"]), location, rank, spec, content_digest(files))

    @property
    def needs(self) -> list[Need]:
        return [Need.read(str(self), entry) for entry in self.spec.get("requires", [])]

    def offers(self, name: str) -> list[Version]:
        """What it offers under a name: its own version, or that of a capability it provides."""
        own = [self.version] if name == self.name else []
        return own + _provided(self.spec, name)

    def __str__(self) -> str:
        return f"{self.name} {self.version}"


def _provided(spec: dict, name: str) -> list[Version]:
    return [Version.parse(entry["version"]) for entry in spec.get("provides", []) if entry["name"] == name]


def select(candidates: list[Candidate], definition: dict, keep: Collection[str] = ()) -> list[Candidate]:
    """Pick at most one version of each package so that every requirement is met.

    This takes the first requirement that is still open, tries the preferred package for it,
    and comes back for the next one if that choice leads nowhere.
    """
    spec = definition["spec"]
    asked = [Need.read(f"cluster {definition['metadata']['name']}", entry) for entry in spec["requires"]]
    dead_ends: list[tuple[int, str]] = []

    def offered(name: str, chosen: list[Candidate]) -> list[Version]:
        return _provided(spec, name) + [version for package in chosen for version in package.offers(name)]

    def clash(chosen: list[Candidate], needs: list[Need]) -> str | None:
        for package in chosen:
            others = [other for other in chosen if other is not package]
            for entry in package.spec.get("conflicts", []):
                present = offered(entry["name"], others)
                if any(matches(entry.get("versionRange", "*"), version, True) for version in present):
                    return f"{package} conflicts with {entry['name']}"
        for need in needs:
            present = offered(need.name, chosen)
            if need.optional and present and not need.is_met_by(present):
                return f"{need.by} only works with {need.name} {need.range}"
        return None

    def search(chosen: list[Candidate]) -> list[Candidate] | None:
        needs = asked + [need for package in chosen for need in package.needs]
        need = next((n for n in needs if not n.optional and not n.is_met_by(offered(n.name, chosen))), None)
        if need is None:
            problem = clash(chosen, needs)
            if problem is None:
                return chosen
            dead_ends.append((len(chosen), problem))
            return None
        options = _options(need, candidates, chosen, keep)
        if not options:
            dead_ends.append((len(chosen), _why_not(need, candidates, chosen)))
        for option in options:
            solution = search([*chosen, option])
            if solution is not None:
                return solution
        return None

    solution = search([])
    if solution is None:
        raise PipelineError("unsolvable", max(dead_ends, key=lambda dead_end: dead_end[0])[1])
    return solution


def _options(
    need: Need, candidates: list[Candidate], chosen: list[Candidate], keep: Collection[str]
) -> list[Candidate]:
    """The packages that would meet a requirement, best first.

    Locked packages come first, then the package with that very name, then earlier sources,
    then newer versions.
    """
    taken = {package.name for package in chosen}
    options = [c for c in candidates if c.name not in taken and need.is_met_by(c.offers(need.name))]
    options.sort(key=lambda c: c.name)
    options.sort(key=lambda c: (c.offers(need.name), c.version), reverse=True)
    options.sort(key=lambda c: (c.location not in keep, c.name != need.name, c.rank))
    return options


def _why_not(need: Need, candidates: list[Candidate], chosen: list[Candidate]) -> str:
    present = [str(package) for package in chosen if package.offers(need.name)]
    if present:
        return f"{need.by} needs {need.name} {need.range}, which rules out {', '.join(present)}"
    known = sorted({version for candidate in candidates for version in candidate.offers(need.name)})
    found = f"only {', '.join(map(str, known))} exists" if known else "nothing offers it"
    return f"{need.by} needs {need.name} {need.range}, but {found}"


def find_candidates(repo: Repo, definition: dict) -> list[Candidate]:
    """Every package version that the sources of a definition offer."""
    found: dict[tuple[str, Version], Candidate] = {}
    for rank, source in enumerate(definition["spec"]["sources"]):
        for location, files in _read_source(repo, source["url"]):
            candidate = Candidate.read(location, rank, files)
            if candidate.name not in source.get("packages", [candidate.name]):
                continue
            first = found.setdefault((candidate.name, candidate.version), candidate)
            if first.content != candidate.content:
                raise PipelineError("source-mismatch", f"{first.location} and {location} have different content")
    return list(found.values())


def _read_source(repo: Repo, url: str) -> Iterator[tuple[str, dict[str, bytes]]]:
    if url.startswith("oci://"):
        registry = Registry(repo.registry)
        for repository in registry.repositories(url.removeprefix("oci://")):
            for digest in registry.tags(repository).values():
                yield f"oci://{repository}@{digest}", unpack_package(registry.pull(repository, digest))
    else:
        for name in subfolders(repo.root / url):
            yield f"{url}/{name}", published_files(read_files(repo.root / url / name))


def read_definition(path: Path) -> dict:
    if not path.is_file():
        raise PipelineError("not-found", f"{path.parent.name} has no {path.name}")
    definition = from_yaml(path.read_bytes(), path.name)
    check_contract(definition, "cluster-definition", f"{path.parent.name}/{path.name}")
    return definition


def trial_solve(repo: Repo, name: str, files: dict[str, bytes]) -> None:
    """Prove that an edge package can be installed, without scratch builds, before anyone publishes it."""
    definition = read_definition(repo.root / "packages" / name / "trial-cluster.yaml")
    others = [candidate for candidate in find_candidates(repo, definition) if candidate.name != name]
    selected = select([Candidate.read(f"packages/{name}", 0, files), *others], definition)
    if name not in {candidate.name for candidate in selected}:
        raise PipelineError("trial-incomplete", f"the trial cluster of {name} does not install {name}")
    scratch = [str(candidate) for candidate in selected if candidate.version.is_scratch]
    if scratch:
        raise PipelineError("scratch-in-edge", f"{name} is an edge build, but it needs {', '.join(scratch)}")


def solve(repo: Repo, definition: dict, keep: Collection[str] = ()) -> dict:
    """Return the lock for a definition. `keep` holds the locked sources to stay on where they still fit."""
    return _lock(definition, select(find_candidates(repo, definition), definition, keep))


def check_lock(repo: Repo, definition: dict, lock: dict) -> None:
    """Prove a lock by solving again with only the packages it names. The answer has to be the same lock."""
    check_contract(lock, "package-lock", "package.lock.json")
    if lock["spec"]["sourceHash"] != _source_hash(definition):
        raise PipelineError("lock-outdated", "cluster.yaml changed since the lock was made, so refresh it")
    named = {entry["source"] for entry in lock["spec"]["packages"]}
    candidates = [candidate for candidate in find_candidates(repo, definition) if candidate.location in named]
    unknown = sorted(named - {candidate.location for candidate in candidates})
    if unknown:
        raise PipelineError("lock-drift", f"{', '.join(unknown)} is not in any source of cluster.yaml")
    if _lock(definition, select(candidates, definition)) != lock:
        raise PipelineError("lock-drift", "the lock is not what its own packages solve to")


def _source_hash(definition: dict) -> str:
    return sha256(canonical_json(definition["spec"]))


def _lock(definition: dict, selected: list[Candidate]) -> dict:
    packages = [
        {
            "name": candidate.name,
            "version": str(candidate.version),
            "source": candidate.location,
            "content": {"digest": candidate.content},
            "provides": candidate.spec.get("provides", []),
            "requires": candidate.spec.get("requires", []),
            "conflicts": candidate.spec.get("conflicts", []),
        }
        for candidate in sorted(selected, key=lambda candidate: candidate.name)
    ]
    return {
        "apiVersion": API_VERSION,
        "kind": "PackageLock",
        "spec": {"sourceHash": _source_hash(definition), "packages": packages},
    }
