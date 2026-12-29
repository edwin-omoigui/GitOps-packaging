"""Read what developers write, and refuse a package that breaks an authoring rule."""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator, SchemaError

from .common import (
    CHART_ANNOTATION,
    FLUX_NAMESPACE,
    IMAGES_ANNOTATION,
    KEEP_ON_PRUNE,
    PipelineError,
    check_contract,
    from_yaml,
    read_files,
)

PLACEHOLDER_VERSION = "0.0.0"
PLACEHOLDER_DIGEST = f"sha256:{'0' * 64}"


@dataclass(frozen=True)
class PackageSource:
    """One folder under packages/."""

    name: str
    document: dict  # package.yaml
    flux: dict  # flux-kustomization.yaml
    manifests: list[dict]  # in the order kustomization.yaml lists them
    files: dict[str, bytes]


def published_files(files: dict[str, bytes]) -> dict[str, bytes]:
    """The files that travel in the package itself. The manifests travel in the deployment."""
    return {
        path: data
        for path, data in files.items()
        if path in ("package.yaml", "flux-kustomization.yaml") or path.startswith("configuration/")
    }


def load_package(root: Path, name: str) -> PackageSource:
    files = read_files(root / "packages" / name)
    document = _read(name, files, "package.yaml")
    check_contract(document, "package", f"{name}/package.yaml")
    flux = _read_object(name, files, "flux-kustomization.yaml")
    manifests = _read_manifests(name, files, document["spec"]["deployment"]["entrypoint"])
    source = PackageSource(name, document, flux, manifests, files)
    problems = [*_package_problems(source), *_flux_problems(source), *_manifest_problems(source)]
    if problems:
        raise PipelineError("invalid-package", "".join(f"\n  {name}: {problem}" for problem in problems))
    return source


def _read(name: str, files: dict[str, bytes], path: str) -> Any:
    if path not in files:
        raise PipelineError("invalid-package", f"{name} has no {path}")
    return from_yaml(files[path], f"{name}/{path}")


def _read_object(name: str, files: dict[str, bytes], path: str) -> dict:
    document = _read(name, files, path)
    if not isinstance(document, dict) or "kind" not in document or "name" not in document.get("metadata", {}):
        raise PipelineError("invalid-package", f"{name}/{path} is not a Kubernetes object with a kind and a name")
    return document


def _read_manifests(name: str, files: dict[str, bytes], entrypoint: str) -> list[dict]:
    path = f"{entrypoint}/kustomization.yaml"
    kustomization = _read(name, files, path) or {}
    if set(kustomization) - {"apiVersion", "kind"} != {"resources"}:
        raise PipelineError(
            "invalid-package", f"{name}/{path} has to list the manifests under resources, and only that"
        )
    return [_read_object(name, files, f"{entrypoint}/{resource}") for resource in kustomization["resources"]]


def _package_problems(source: PackageSource) -> Iterator[str]:
    spec = source.document["spec"]
    if source.document["metadata"]["name"] != source.name:
        yield "package.yaml: metadata.name must be the folder name"
    if (spec["version"], spec["deployment"]["digest"]) != (PLACEHOLDER_VERSION, PLACEHOLDER_DIGEST):
        yield "package.yaml: keep the placeholder version and digest, the build fills them in"
    for path in ("package.yaml", "flux-kustomization.yaml"):
        if b"${" in source.files[path]:
            yield f"{path}: ${{...}} is not allowed, the published file has to be final"
    for interface in spec.get("configuration", []):
        path = interface["schema"]
        if path not in source.files:
            yield f"package.yaml: {path} does not exist"
            continue
        try:
            Draft202012Validator.check_schema(json.loads(source.files[path]))
        except (ValueError, SchemaError) as error:
            yield f"{path}: not a valid JSON Schema ({error})"


def _flux_problems(source: PackageSource) -> Iterator[str]:
    """The package owns its Kustomization, but its identity and its source are fixed."""
    metadata, spec = source.flux["metadata"], source.flux.get("spec", {})
    if (metadata.get("name"), metadata.get("namespace")) != (source.name, FLUX_NAMESPACE):
        yield f"flux-kustomization.yaml: must be {source.name} in {FLUX_NAMESPACE}"
    expected = {
        "path": f"./{source.document['spec']['deployment']['entrypoint']}",
        "prune": True,
        "sourceRef": {"kind": "OCIRepository", "name": source.name},
        "serviceAccountName": source.name,
    }
    for field, value in expected.items():
        if spec.get(field) != value:
            yield f"flux-kustomization.yaml: spec.{field} must be {value}"
    for field in ("targetNamespace", "kubeConfig"):
        if field in spec:
            yield f"flux-kustomization.yaml: spec.{field} is not allowed"


def _manifest_problems(source: PackageSource) -> Iterator[str]:
    for manifest in source.manifests:
        kind, spec = manifest["kind"], manifest.get("spec", {})
        label = f"{kind}/{manifest['metadata']['name']}"
        annotations = manifest["metadata"].get("annotations", {})
        if kind in ("Namespace", "CustomResourceDefinition") and not KEEP_ON_PRUNE.items() <= annotations.items():
            yield f"{label}: add the prune: disabled annotation, because deleting it deletes data"
        for annotation, owner in ((CHART_ANNOTATION, "OCIRepository"), (IMAGES_ANNOTATION, "HelmRelease")):
            if annotation in annotations and kind != owner:
                yield f"{label}: {annotation} belongs on a {owner}"
        if kind == "OCIRepository" and (CHART_ANNOTATION in annotations) == ("digest" in spec.get("ref", {})):
            yield f"{label}: either name a chart from this repository or pin a digest"
        if kind == "HelmRelease":
            if spec.get("serviceAccountName") != source.name:
                yield f"{label}: spec.serviceAccountName must be {source.name}"
            if spec.get("chartRef", {}).get("kind") != "OCIRepository":
                yield f"{label}: spec.chartRef must point to an OCIRepository"
            if not spec.get("targetNamespace"):
                yield f"{label}: spec.targetNamespace is required"
        for image in container_images(manifest):
            if "@sha256:" not in image:
                yield f"{label}: pin {image} by digest"


def container_images(manifest: dict) -> list[str]:
    """Images named directly in a workload, which is how third-party images are used."""
    spec = manifest.get("spec", {})
    spec = spec.get("jobTemplate", {}).get("spec", spec)  # only a CronJob has this
    pod = spec.get("template", {}).get("spec", spec)  # everything but a bare Pod has this
    containers = [*pod.get("initContainers", []), *pod.get("containers", [])]
    return [container["image"] for container in containers]
