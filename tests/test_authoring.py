"""What a developer may not write in a package."""

import pytest
from helpers import edit, refused

from pipeline.source import load_package


@pytest.mark.parametrize(
    ("path", "old", "new", "problem"),
    [
        ("orders/package.yaml", "version: 0.0.0", "version: 1.4.0", "keep the placeholder version"),
        ("orders/package.yaml", "registry.example.com", "${REGISTRY}", "${...} is not allowed"),
        ("orders/flux-kustomization.yaml", "./manifests", "./other", "spec.path must be ./manifests"),
        ("orders/flux-kustomization.yaml", "wait: true", "targetNamespace: a", "spec.targetNamespace is not allowed"),
        ("orders/manifests/kustomization.yaml", "namespace.yaml", "gone.yaml", "orders has no manifests/gone.yaml"),
        ("orders/manifests/namespace.yaml", "disabled", "enabled", "Namespace/orders: add the prune: disabled"),
        ("orders/manifests/oci-repository.yaml", "/chart:", "/other:", "name a chart from this repository or pin"),
        ("orders/manifests/helm-release.yaml", "serviceAccountName: orders", "", "serviceAccountName must be orders"),
        ("orders/configuration/settings.schema.json", '"object"', '"thing"', "not a valid JSON Schema"),
        ("postgres/manifests/statefulset.yaml", "@sha256:", "-", "pin docker.io/library/postgres"),
    ],
)
def test_a_package_that_breaks_a_rule_is_refused(repo, path, old, new, problem):
    edit(repo.root / "packages" / path, old, new)
    with refused("invalid-package", problem):
        load_package(repo.root, path.split("/")[0])
