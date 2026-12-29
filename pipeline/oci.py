"""OCI artifacts, and a folder that stands in for the registry.

Every artifact is built byte for byte from its inputs, so the same source always gives
the same digest. That is why publishing the same commit twice changes nothing.
"""

from __future__ import annotations

import io
import json
import re
import struct
import tarfile
import zlib
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from .common import PipelineError, canonical_json, long_path, sha256, write_file

MANIFEST_TYPE = "application/vnd.oci.image.manifest.v1+json"
INDEX_TYPE = "application/vnd.oci.image.index.v1+json"
TAG_KEY = "org.opencontainers.image.ref.name"


@dataclass(frozen=True)
class Reference:
    """An address and a digest: <base>/<kind>/<channel>/<name>:<tag>@<digest>."""

    repository: str
    tag: str
    digest: str

    @classmethod
    def parse(cls, text: str) -> Reference:
        match = re.fullmatch(r"([^@\s]+):([\w.-]+)@(sha256:[0-9a-f]{64})", text)
        if not match:
            raise PipelineError("bad-reference", f"{text!r} is not repository:tag@digest")
        return cls(*match.groups())

    @property
    def kind(self) -> str:
        return self.repository.split("/")[-3]

    @property
    def channel(self) -> str:
        return self.repository.split("/")[-2]

    @property
    def name(self) -> str:
        return self.repository.split("/")[-1]

    def __str__(self) -> str:
        return f"{self.repository}:{self.tag}@{self.digest}"


@dataclass(frozen=True)
class Artifact:
    """An OCI manifest and the content it points to."""

    manifest: bytes
    blobs: dict[str, bytes]

    @property
    def digest(self) -> str:
        return sha256(self.manifest)

    @property
    def layers(self) -> list[tuple[dict, bytes]]:
        return [(layer, self.blobs[layer["digest"]]) for layer in json.loads(self.manifest)["layers"]]


def make_artifact(
    config: tuple[str, bytes],
    layers: list[tuple[str, bytes, dict[str, str]]],
    artifact_type: str | None = None,
) -> Artifact:
    """config is (media type, content). Each layer adds its annotations."""
    blobs: dict[str, bytes] = {}

    def descriptor(media_type: str, data: bytes, annotations: dict[str, str]) -> dict:
        digest = sha256(data)
        blobs[digest] = data
        entry = {"mediaType": media_type, "digest": digest, "size": len(data)}
        return entry | ({"annotations": annotations} if annotations else {})

    manifest = {
        "schemaVersion": 2,
        "mediaType": MANIFEST_TYPE,
        "config": descriptor(*config, {}),
        "layers": [descriptor(*layer) for layer in layers],
    }
    if artifact_type:
        manifest["artifactType"] = artifact_type
    return Artifact(canonical_json(manifest), blobs)


def tar(files: dict[str, bytes]) -> bytes:
    """A tar in name order, with no times, owners or anything else about this machine."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w", format=tarfile.USTAR_FORMAT) as archive:
        for name in sorted(files):
            entry = tarfile.TarInfo(name)
            entry.size = len(files[name])
            archive.addfile(entry, io.BytesIO(files[name]))
    return buffer.getvalue()


def untar(data: bytes) -> dict[str, bytes]:
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:") as archive:
        return {entry.name: archive.extractfile(entry).read() for entry in archive if entry.isfile()}


def gzip_stored(data: bytes) -> bytes:
    """gzip that stores instead of compressing.

    Compressed bytes differ between zlib builds, so they would change the digest from one
    machine to the next. Stored bytes never do.
    """
    limit = 0xFFFF
    result = bytearray(b"\x1f\x8b\x08\x00\x00\x00\x00\x00\x00\xff")
    for start in range(0, max(len(data), 1), limit):
        chunk = data[start : start + limit]
        is_last = start + limit >= len(data)
        result += struct.pack("<BHH", is_last, len(chunk), len(chunk) ^ limit) + chunk
    return bytes(result + struct.pack("<II", zlib.crc32(data), len(data) & 0xFFFFFFFF))


def layout_files(artifact: Artifact, tag: str) -> dict[str, bytes]:
    """The files of a standard OCI image layout that holds one artifact."""
    blobs = {artifact.digest: artifact.manifest, **artifact.blobs}
    return {
        "oci-layout": canonical_json({"imageLayoutVersion": "1.0.0"}),
        "index.json": _index([_index_entry(artifact, tag)]),
        **{_blob_path(digest): data for digest, data in blobs.items()},
    }


def read_artifact(read: Callable[[str], bytes | None], digest: str) -> Artifact:
    """Read an artifact out of a layout, checking every byte against its digest."""

    def blob(wanted: str) -> bytes:
        data = read(_blob_path(wanted))
        if data is None:
            raise PipelineError("not-found", f"{wanted} is missing")
        if sha256(data) != wanted:
            raise PipelineError("corrupt-content", f"{wanted} has other content")
        return data

    manifest = blob(digest)
    document = json.loads(manifest)
    parts = [document["config"], *document["layers"]]
    return Artifact(manifest, {part["digest"]: blob(part["digest"]) for part in parts})


class Registry:
    """A folder in which each repository is a standard OCI image layout."""

    def __init__(self, root: Path) -> None:
        self.root = long_path(root)

    def _folder(self, repository: str) -> Path:
        return self.root / repository.replace(":", "_")

    def _entries(self, repository: str) -> list[dict]:
        index = self._folder(repository) / "index.json"
        return json.loads(index.read_bytes())["manifests"] if index.is_file() else []

    def repositories(self, prefix: str) -> list[str]:
        folder = self._folder(prefix)
        return sorted(f"{prefix}/{index.parent.name}" for index in folder.glob("*/index.json"))

    def tags(self, repository: str) -> dict[str, str]:
        return {entry["annotations"][TAG_KEY]: entry["digest"] for entry in self._entries(repository)}

    def push(self, reference: Reference, artifact: Artifact) -> None:
        """Write the content first and the tag last. A tag never moves to other content."""
        current = self.tags(reference.repository).get(reference.tag)
        if current == artifact.digest:
            return
        if current:
            raise PipelineError("tag-exists", f"{reference.repository}:{reference.tag} is already {current}")
        folder = self._folder(reference.repository)
        for path, data in layout_files(artifact, reference.tag).items():
            if path != "index.json":
                write_file(folder / path, data)
        entries = [*self._entries(reference.repository), _index_entry(artifact, reference.tag)]
        write_file(folder / "index.json", _index(entries))

    def pull(self, repository: str, digest: str) -> Artifact:
        folder = self._folder(repository)

        def read(path: str) -> bytes | None:
            file = folder / path
            return file.read_bytes() if file.is_file() else None

        return read_artifact(read, digest)


def _blob_path(digest: str) -> str:
    return f"blobs/sha256/{digest.removeprefix('sha256:')}"


def _index_entry(artifact: Artifact, tag: str) -> dict:
    return {
        "mediaType": MANIFEST_TYPE,
        "digest": artifact.digest,
        "size": len(artifact.manifest),
        "annotations": {TAG_KEY: tag},
    }


def _index(entries: list[dict]) -> bytes:
    return canonical_json({"schemaVersion": 2, "mediaType": INDEX_TYPE, "manifests": entries})
