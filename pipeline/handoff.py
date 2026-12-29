"""The handoff: one archive that carries a build's output to the publish job.

A build has no credentials, so it cannot publish. It writes a handoff and announces the
digest. Whoever receives it can check that not a single byte changed on the way.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from .common import PipelineError, canonical_json, sha256, write_file
from .oci import Artifact, Reference, layout_files, read_artifact, tar, untar


@dataclass(frozen=True)
class Output:
    """One artifact and the exact place it will be published. Publishing cannot change either."""

    role: str
    reference: Reference
    artifact: Artifact


@dataclass(frozen=True)
class Handoff:
    kind: str
    name: str
    version: str
    channel: str
    source_sha: str
    outputs: tuple[Output, ...]  # in the order they have to be published


def save(folder: Path, handoff: Handoff) -> str:
    """Write the archive and return <file>@<digest>, which is what a build job outputs."""
    document = {
        "kind": handoff.kind,
        "name": handoff.name,
        "version": handoff.version,
        "channel": handoff.channel,
        "source_sha": handoff.source_sha,
        "artifacts": [{"role": output.role, "reference": str(output.reference)} for output in handoff.outputs],
    }
    files = {"handoff.json": canonical_json(document)}
    for output in handoff.outputs:
        for path, data in layout_files(output.artifact, output.reference.tag).items():
            files[f"layouts/{output.role}/{path}"] = data
    archive = tar(files)
    file = f"{handoff.kind}-{handoff.name}.tar"
    write_file(folder / file, archive)
    return f"{file}@{sha256(archive)}"


def load(folder: Path, announced: str) -> Handoff:
    """Read an archive, refusing it unless it is exactly what the build announced."""
    file, _, digest = announced.partition("@")
    path = folder / file
    if Path(file).name != file or not path.is_file():
        raise PipelineError("handoff-missing", f"{file!r} is not in this run")
    archive = path.read_bytes()
    if sha256(archive) != digest:
        raise PipelineError("handoff-changed", f"{file} is not the file the build announced")
    files = untar(archive)
    document = json.loads(files["handoff.json"])

    def output(entry: dict) -> Output:
        role, reference = entry["role"], Reference.parse(entry["reference"])
        artifact = read_artifact(lambda path: files.get(f"layouts/{role}/{path}"), reference.digest)
        return Output(role, reference, artifact)

    return Handoff(
        document["kind"],
        document["name"],
        document["version"],
        document["channel"],
        document["source_sha"],
        tuple(output(entry) for entry in document["artifacts"]),
    )
