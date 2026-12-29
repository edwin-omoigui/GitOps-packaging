"""The seal: proof that a handoff came from the build of this commit, in this run.

This is a stand-in for GitHub artifact attestations. It uses one shared key, so whoever can
check a seal could also make one. A real attestation does not have that weakness.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
from dataclasses import dataclass
from pathlib import Path

from .common import PipelineError, Repo, canonical_json, pretty_json, write_file
from .handoff import Handoff, load


@dataclass(frozen=True)
class Sealer:
    """Makes and checks seals for one run of one commit."""

    run_id: str
    source_sha: str
    key: bytes

    def seal(self, folder: Path, announced: str) -> None:
        """Sign a handoff. This runs apart from the build, so no code from a build can reach the key."""
        handoff = load(folder, announced)
        if handoff.source_sha != self.source_sha:
            raise PipelineError("seal-refused", f"{announced} was built from {handoff.source_sha}")
        statement = self._statement(announced, handoff)
        document = {"statement": statement, "signature": self._sign(statement)}
        write_file(_seal_file(folder, announced), pretty_json(document))

    def verify(self, folder: Path, announced: str) -> Handoff:
        """Return the handoff if its bytes, its signature and its origin are all right."""
        handoff = load(folder, announced)
        path = _seal_file(folder, announced)
        if not path.is_file():
            raise PipelineError("seal-missing", f"{announced} was never sealed")
        document = json.loads(path.read_bytes())
        if not hmac.compare_digest(self._sign(document["statement"]), document["signature"]):
            raise PipelineError("seal-invalid", f"{announced} has a seal with a bad signature")
        if document["statement"] != self._statement(announced, handoff):
            raise PipelineError("seal-mismatch", f"{announced} was sealed for another run, commit or content")
        return handoff

    def _statement(self, announced: str, handoff: Handoff) -> dict:
        return {
            "run_id": self.run_id,
            "source_sha": self.source_sha,
            "handoff": announced,
            "kind": handoff.kind,
            "artifacts": [str(output.reference) for output in handoff.outputs],
        }

    def _sign(self, statement: dict) -> str:
        return hmac.new(self.key, canonical_json(statement), hashlib.sha256).hexdigest()


def local_key(repo: Repo) -> bytes:
    """The key for runs on your machine, made on first use and never committed."""
    path = repo.out / "seal.key"
    if not path.is_file():
        write_file(path, secrets.token_hex(32).encode())
    return path.read_bytes()


def _seal_file(folder: Path, announced: str) -> Path:
    return folder / f"{announced.partition('@')[0]}.seal.json"
