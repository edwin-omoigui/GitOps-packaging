"""A stand-in for Flux and the cluster. The cluster is only a record in out/clusters/."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import yaml

from .common import PipelineError, Repo, from_yaml, pretty_json, sha256, write_file
from .compile import install_order, merge
from .formats import unpack_chart, unpack_deployment
from .oci import Artifact, Registry
from .source import container_images


def deploy(repo: Repo, stage: str) -> list[dict]:
    """Follow every digest from generated/ to the images, in startup order, and record what runs.

    Flux takes the same path: package, deployment, chart, images. Anything that is missing
    from the registry stops this just as it would stop the cluster.
    """
    registry = Registry(repo.registry)
    objects = _read_generated(repo, stage)
    kustomizations = [document for (kind, _), document in objects.items() if kind == "Kustomization"]
    packages = []
    for name in install_order(kustomizations):
        manifests = unpack_deployment(_pull(registry, objects["OCIRepository", name]))
        visible = objects | {(manifest["kind"], manifest["metadata"]["name"]): manifest for manifest in manifests}
        packages.append({"name": name, "workloads": [_workload(registry, m, visible) for m in manifests if _runs(m)]})
    lock = sha256((repo.environment(stage) / "package.lock.json").read_bytes())
    write_file(_record(repo, stage), pretty_json({"lock": lock, "packages": packages}))
    return packages


def running_lock(repo: Repo, stage: str) -> str | None:
    """The digest of the lock that a stage runs, or None when nothing was deployed yet."""
    path = _record(repo, stage)
    return json.loads(path.read_bytes())["lock"] if path.is_file() else None


def _record(repo: Repo, stage: str) -> Path:
    return repo.out / "clusters" / f"{stage}.json"


def _read_generated(repo: Repo, stage: str) -> dict[tuple[str, str], dict]:
    folder = repo.environment(stage) / "generated"
    index = from_yaml((folder / "kustomization.yaml").read_bytes(), f"{stage}/generated/kustomization.yaml")
    documents = [d for path in index["resources"] for d in yaml.safe_load_all((folder / path).read_bytes())]
    return {(document["kind"], document["metadata"]["name"]): document for document in documents}


def _pull(registry: Registry, source: dict) -> Artifact:
    spec = source["spec"]
    return registry.pull(spec["url"].removeprefix("oci://"), spec["ref"]["digest"])


def _runs(manifest: dict) -> bool:
    return manifest["kind"] == "HelmRelease" or bool(container_images(manifest))


def _workload(registry: Registry, manifest: dict, visible: dict[tuple[str, str], dict]) -> dict:
    name, spec = f"{manifest['kind']}/{manifest['metadata']['name']}", manifest["spec"]
    if manifest["kind"] != "HelmRelease":
        return {"name": name, "images": container_images(manifest)}
    chart = unpack_chart(_pull(registry, _find(visible, "OCIRepository", spec["chartRef"]["name"])))
    values: dict = {}
    for source in spec.get("valuesFrom", []):
        if source["kind"] == "Secret":
            continue  # this stand-in has no secrets
        key, data = source.get("valuesKey", "values.yaml"), _find(visible, "ConfigMap", source["name"])["data"]
        if key not in data:
            raise PipelineError("not-found", f"{name} reads {key}, which ConfigMap/{source['name']} does not have")
        values = merge(values, from_yaml(data[key].encode(), source["name"]) or {})
    values = merge(values, spec.get("values", {}))
    images = list(_image_values(values))
    for image in images:
        registry.pull(image["repository"], image["digest"])
    return {
        "name": name,
        "chart": f"{chart['name']} {chart['version']}",
        "images": [f"{image['repository']}:{image['tag']}@{image['digest']}" for image in images],
        "values": {key: value for key, value in values.items() if not isinstance(value, dict)},
    }


def _find(visible: dict[tuple[str, str], dict], kind: str, name: str) -> dict:
    if (kind, name) not in visible:
        raise PipelineError("not-found", f"{kind}/{name} is not on the cluster")
    return visible[kind, name]


def _image_values(values: Any) -> Iterator[dict]:
    if isinstance(values, dict):
        if {"repository", "tag", "digest"} <= values.keys():
            yield values
        else:
            for value in values.values():
                yield from _image_values(value)
