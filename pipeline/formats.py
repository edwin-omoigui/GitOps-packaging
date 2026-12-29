"""How each kind of artifact is packed.

Images, charts and deployments use the formats that Docker, Helm and Flux read.
A package is a small artifact of its own: one layer per file.
"""

from __future__ import annotations

import zlib

import yaml

from .common import PipelineError, canonical_json, from_yaml, sha256, to_yaml
from .oci import Artifact, gzip_stored, make_artifact, tar, untar

IMAGE_CONFIG = "application/vnd.oci.image.config.v1+json"
IMAGE_LAYER = "application/vnd.oci.image.layer.v1.tar+gzip"
CHART_CONFIG = "application/vnd.cncf.helm.config.v1+json"
CHART_LAYER = "application/vnd.cncf.helm.chart.content.v1.tar+gzip"
FLUX_CONFIG = "application/vnd.cncf.flux.config.v1+json"
FLUX_LAYER = "application/vnd.cncf.flux.content.v1.tar+gzip"
PACKAGE_TYPE = "application/vnd.example.package.v1alpha1"
EMPTY_CONFIG = "application/vnd.oci.empty.v1+json"
TITLE_KEY = "org.opencontainers.image.title"


def pack_image(files: dict[str, bytes]) -> Artifact:
    """Stands in for `docker build`: a valid image that holds the app but no operating system."""
    layer = tar({f"app/{path}": data for path, data in files.items()})
    config = {
        "architecture": "amd64",
        "os": "linux",
        "config": {"Entrypoint": ["python", "/app/main.py"]},
        "rootfs": {"type": "layers", "diff_ids": [sha256(layer)]},
    }
    return make_artifact((IMAGE_CONFIG, canonical_json(config)), [(IMAGE_LAYER, gzip_stored(layer), {})])


def pack_chart(metadata: dict, files: dict[str, bytes]) -> Artifact:
    """The same content as `helm package`, with a digest that does not change between runs."""
    files = files | {"Chart.yaml": to_yaml(metadata)}
    layer = gzip_stored(tar({f"{metadata['name']}/{path}": data for path, data in files.items()}))
    return make_artifact((CHART_CONFIG, canonical_json(metadata)), [(CHART_LAYER, layer, {})])


def unpack_chart(artifact: Artifact) -> dict:
    """Return Chart.yaml, which sits one folder down in a chart archive."""
    for path, data in _untar_layer(artifact).items():
        if path.split("/")[1:] == ["Chart.yaml"]:
            return from_yaml(data, path)
    raise PipelineError("not-a-chart", f"{artifact.digest} has no Chart.yaml")


def pack_deployment(entrypoint: str, manifests: list[dict]) -> Artifact:
    """What Flux applies: every rendered manifest in one file."""
    layer = gzip_stored(tar({f"{entrypoint}/manifest.yaml": to_yaml(*manifests)}))
    return make_artifact((FLUX_CONFIG, b"{}"), [(FLUX_LAYER, layer, {})])


def unpack_deployment(artifact: Artifact) -> list[dict]:
    return [document for data in _untar_layer(artifact).values() for document in yaml.safe_load_all(data)]


def pack_package(files: dict[str, bytes]) -> Artifact:
    layers = [
        ("application/yaml" if path.endswith(".yaml") else "application/schema+json", files[path], {TITLE_KEY: path})
        for path in sorted(files)
    ]
    return make_artifact((EMPTY_CONFIG, b"{}"), layers, artifact_type=PACKAGE_TYPE)


def unpack_package(artifact: Artifact) -> dict[str, bytes]:
    return {layer["annotations"][TITLE_KEY]: data for layer, data in artifact.layers}


def _untar_layer(artifact: Artifact) -> dict[str, bytes]:
    return untar(zlib.decompress(artifact.layers[0][1], wbits=31))
