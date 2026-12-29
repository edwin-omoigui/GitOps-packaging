"""Shared pieces: names, error codes, paths, YAML and JSON output, and schema checks."""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml
from jsonschema import Draft202012Validator

REGISTRY_BASE = "registry.example.com/demo"

API_GROUP = "packaging.example.com"
API_VERSION = f"{API_GROUP}/v1alpha1"
CHART_ANNOTATION = f"{API_GROUP}/chart"
IMAGES_ANNOTATION = f"{API_GROUP}/images"
PACKAGE_LABEL = f"{API_GROUP}/package"

FLUX_NAMESPACE = "flux-system"
KEEP_ON_PRUNE = {"kustomize.toolkit.fluxcd.io/prune": "disabled"}
RELOAD_ON_CHANGE = {"reconcile.fluxcd.io/watch": "Enabled"}

CONTRACT = Path(__file__).resolve().parent.parent / "contract"


class PipelineError(Exception):
    """A broken rule. The code is stable, so tests and callers can rely on it."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code


@dataclass(frozen=True)
class Repo:
    """A repository on disk. Everything the pipeline generates outside environments/ is in out/."""

    root: Path

    @property
    def version(self) -> str:
        return (self.root / "VERSION").read_text("utf-8").strip()

    @property
    def out(self) -> Path:
        return long_path(self.root / "out")

    @property
    def registry(self) -> Path:
        return self.out / "registry"

    def handoffs(self, run_id: str) -> Path:
        return self.out / "handoffs" / run_id

    def environment(self, name: str) -> Path:
        return self.root / "environments" / name


def long_path(path: Path) -> Path:
    """Blob names are long. This prefix lifts the 260 character path limit on Windows."""
    full = str(path.resolve())
    if os.name == "nt" and not full.startswith("\\\\"):
        full = f"\\\\?\\{full}"
    return Path(full)


def read_files(folder: Path) -> dict[str, bytes]:
    """Every file under a folder, keyed by its path with forward slashes."""
    return {
        path.relative_to(folder).as_posix(): path.read_bytes()
        for path in sorted(folder.rglob("*"))
        if path.is_file() and "__pycache__" not in path.parts
    }


def write_file(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def subfolders(folder: Path) -> list[str]:
    return sorted(path.name for path in folder.iterdir() if path.is_dir()) if folder.is_dir() else []


def sha256(data: bytes) -> str:
    return f"sha256:{hashlib.sha256(data).hexdigest()}"


def content_digest(files: dict[str, bytes]) -> str:
    """One digest for a set of files: the hash of a sorted `sha256sum` listing."""
    listing = "".join(f"{hashlib.sha256(files[path]).hexdigest()}  {path}\n" for path in sorted(files))
    return sha256(listing.encode())


def canonical_json(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def pretty_json(value: Any) -> bytes:
    return (json.dumps(value, indent=2, ensure_ascii=False) + "\n").encode()


class _Dumper(yaml.SafeDumper):
    def increase_indent(self, flow: bool = False, indentless: bool = False) -> None:
        super().increase_indent(flow, False)

    def ignore_aliases(self, data: Any) -> bool:
        return True


_Dumper.add_representer(
    str,
    lambda dumper, text: dumper.represent_scalar("tag:yaml.org,2002:str", text, style="|" if "\n" in text else None),
)


def to_yaml(*documents: Any) -> bytes:
    return yaml.dump_all(documents, Dumper=_Dumper, sort_keys=False, allow_unicode=True, width=1000).encode()


def from_yaml(data: bytes, where: str) -> Any:
    try:
        return yaml.safe_load(data)
    except yaml.YAMLError as error:
        raise PipelineError("bad-yaml", f"{where}: {error}") from error


def config_map(name: str, data: dict[str, str]) -> dict:
    """A ConfigMap that makes Flux reconcile its readers as soon as it changes."""
    metadata = {"name": name, "namespace": FLUX_NAMESPACE, "labels": dict(RELOAD_ON_CHANGE)}
    return {"apiVersion": "v1", "kind": "ConfigMap", "metadata": metadata, "data": data}


def check_contract(document: Any, contract: str, where: str) -> None:
    """Check a document against one of the schemas in contract/."""
    schema = json.loads((CONTRACT / f"{contract}.schema.json").read_text("utf-8"))
    check_schema(document, schema, "contract-violation", where)


def check_schema(document: Any, schema: dict, code: str, where: str) -> None:
    errors = sorted(Draft202012Validator(schema).iter_errors(document), key=lambda error: error.json_path)
    if errors:
        details = "; ".join(f"{error.json_path} {error.message}" for error in errors)
        raise PipelineError(code, f"{where}: {details}")
