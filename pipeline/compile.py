"""Turn a lock and a stage's configuration into the objects that Flux applies."""

from __future__ import annotations

import json
from graphlib import CycleError, TopologicalSorter

from .common import (
    FLUX_NAMESPACE,
    KEEP_ON_PRUNE,
    PACKAGE_LABEL,
    PipelineError,
    Repo,
    check_schema,
    config_map,
    from_yaml,
    pretty_json,
    to_yaml,
)
from .formats import unpack_package
from .oci import Registry

HEADER = b"# Generated from package.lock.json and configuration. Do not edit.\n"


def compile_stage(repo: Repo, stage: str, lock: dict) -> dict[str, bytes]:
    """Return the files of environments/<stage>/generated. The same input always gives the same files."""
    registry = Registry(repo.registry)
    files, kustomizations = {}, []
    for entry in lock["spec"]["packages"]:
        name = entry["name"]
        repository, _, digest = entry["source"].removeprefix("oci://").partition("@")
        package = unpack_package(registry.pull(repository, digest))
        spec = from_yaml(package["package.yaml"], f"{name}/package.yaml")["spec"]
        kustomization = from_yaml(package["flux-kustomization.yaml"], f"{name}/flux-kustomization.yaml")
        kustomizations.append(kustomization)
        files[f"{name}.yaml"] = HEADER + to_yaml(
            *_identity(name),
            _deployment_source(name, spec["deployment"]),
            *_configuration(repo, stage, name, spec, package),
            kustomization,
        )
    install_order(kustomizations)  # refuses a dependsOn that can never be met
    index = {"apiVersion": "kustomize.config.k8s.io/v1beta1", "kind": "Kustomization", "resources": sorted(files)}
    return files | {"kustomization.yaml": HEADER + to_yaml(index)}


def _identity(name: str) -> list[dict]:
    """Every package gets its own identity. It outlives the package, so Flux can still clean up."""
    labels = {PACKAGE_LABEL: name}
    account = {"name": name, "namespace": FLUX_NAMESPACE, "labels": labels, "annotations": dict(KEEP_ON_PRUNE)}
    binding = {"name": f"package-{name}", "labels": labels, "annotations": dict(KEEP_ON_PRUNE)}
    role = {"apiGroup": "rbac.authorization.k8s.io", "kind": "ClusterRole", "name": "cluster-admin"}
    return [
        {"apiVersion": "v1", "kind": "ServiceAccount", "metadata": account},
        {
            "apiVersion": "rbac.authorization.k8s.io/v1",
            "kind": "ClusterRoleBinding",
            "metadata": binding,
            "roleRef": role,
            "subjects": [{"kind": "ServiceAccount", "name": name, "namespace": FLUX_NAMESPACE}],
        },
    ]


def _deployment_source(name: str, deployment: dict) -> dict:
    return {
        "apiVersion": "source.toolkit.fluxcd.io/v1",
        "kind": "OCIRepository",
        "metadata": {"name": name, "namespace": FLUX_NAMESPACE},
        "spec": {"interval": "10m", "url": deployment["repository"], "ref": {"digest": deployment["digest"]}},
    }


def _configuration(repo: Repo, stage: str, name: str, spec: dict, package: dict[str, bytes]) -> list[dict]:
    """Merge the common values with the stage's own, check them against the package's schema, and wrap them."""
    data: dict[str, dict[str, str]] = {}
    for interface in spec.get("configuration", []):
        values: dict = {}
        for level in ("common", stage):
            path = repo.environment(level) / "configuration" / name / f"{interface['name']}.yaml"
            if path.is_file():
                values = merge(values, from_yaml(path.read_bytes(), f"{level}/{name}/{path.name}") or {})
        where = f"{name}/{interface['name']} in {stage}"
        check_schema(values, json.loads(package[interface["schema"]]), "bad-configuration", where)
        target = interface["target"]
        rendered = pretty_json(values) if target["key"].endswith(".json") else to_yaml(values)
        data.setdefault(target["name"], {})[target["key"]] = rendered.decode()
    return [config_map(target, keys) for target, keys in data.items()]


def merge(base: dict, override: dict) -> dict:
    """Objects merge key by key. Anything else, lists included, is replaced."""
    merged = dict(base)
    for key, value in override.items():
        both = isinstance(value, dict) and isinstance(merged.get(key), dict)
        merged[key] = merge(merged[key], value) if both else value
    return merged


def install_order(kustomizations: list[dict]) -> list[str]:
    """Order packages by dependsOn. This is about startup, and has no say in what gets selected."""
    waits_for = {
        kustomization["metadata"]["name"]: [other["name"] for other in kustomization["spec"].get("dependsOn", [])]
        for kustomization in kustomizations
    }
    for name, others in waits_for.items():
        absent = sorted(set(others) - set(waits_for))
        if absent:
            raise PipelineError("dependency-missing", f"{name} waits for {', '.join(absent)}, which is not selected")
    try:
        return list(TopologicalSorter(waits_for).static_order())
    except CycleError as error:
        raise PipelineError("dependency-cycle", " waits for ".join(reversed(error.args[1]))) from error
