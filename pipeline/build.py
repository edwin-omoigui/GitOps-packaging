"""Turn one source folder into one handoff. Nothing here can publish."""

from __future__ import annotations

import copy
from collections.abc import Iterable

from .common import (
    CHART_ANNOTATION,
    IMAGES_ANNOTATION,
    REGISTRY_BASE,
    PipelineError,
    Repo,
    check_contract,
    config_map,
    from_yaml,
    read_files,
    to_yaml,
)
from .formats import pack_chart, pack_deployment, pack_image, pack_package
from .handoff import Handoff, Output
from .oci import Artifact, Reference
from .solve import trial_solve
from .source import PackageSource, load_package, published_files
from .versions import Trigger, choose_channel


def build(repo: Repo, kind: str, name: str, trigger: Trigger, references: Iterable[Reference] = ()) -> Handoff:
    """Build an image, a chart or a package. Only packages use references to earlier builds."""
    channel, version = choose_channel(repo.version, trigger)
    if kind == "image":
        artifact = pack_image(_files(repo, "images", name))
        outputs = [_output("image", "images", channel, name, version, artifact)]
    elif kind == "chart":
        files = _files(repo, "charts", name)
        metadata = from_yaml(files["Chart.yaml"], f"charts/{name}/Chart.yaml") | {"version": version}
        outputs = [_output("chart", "charts", channel, name, version, pack_chart(metadata, files))]
    elif kind == "package":
        outputs = _build_package(repo, name, channel, version, references)
    else:
        raise PipelineError("bad-kind", f"{kind!r} is not image, chart or package")
    return Handoff(kind, name, version, channel, trigger.sha, tuple(outputs))


def _files(repo: Repo, kind: str, name: str) -> dict[str, bytes]:
    files = read_files(repo.root / kind / name)
    if not files:
        raise PipelineError("not-found", f"{kind}/{name} is empty or does not exist")
    return files


def _output(role: str, kind: str, channel: str, name: str, version: str, artifact: Artifact) -> Output:
    repository = f"{REGISTRY_BASE}/{kind}/{channel}/{name}"
    return Output(role, Reference(repository, version, artifact.digest), artifact)


def _build_package(repo: Repo, name: str, channel: str, version: str, references: Iterable[Reference]) -> list[Output]:
    """Render the manifests into a deployment, then complete the package that points to it."""
    source = load_package(repo.root, name)
    manifests = render(source, channel, references)
    entrypoint = source.document["spec"]["deployment"]["entrypoint"]
    deployment = _output("deployment", "flux", channel, name, version, pack_deployment(entrypoint, manifests))

    document = copy.deepcopy(source.document)
    document["spec"]["version"] = version
    document["spec"]["deployment"] |= {
        "repository": f"oci://{deployment.reference.repository}",
        "digest": deployment.reference.digest,
    }
    check_contract(document, "package", f"{name}/package.yaml after the build")
    files = published_files(source.files) | {"package.yaml": to_yaml(document)}
    if channel == "edge" and document["spec"].get("requires"):
        trial_solve(repo, name, files)
    return [deployment, _output("package", "packages", channel, name, version, pack_package(files))]


def render(source: PackageSource, channel: str, references: Iterable[Reference]) -> list[dict]:
    """Fill in the chart and image digests that the developer leaves out."""
    built = {(reference.kind, reference.name): reference for reference in references}

    def pin(kind: str, wanted: str) -> Reference:
        reference = built.get((kind, wanted))
        if reference is None:
            raise PipelineError("missing-reference", f"{source.name} needs {kind}/{wanted} from this run")
        if channel == "edge" and reference.channel != "edge":
            raise PipelineError("scratch-in-edge", f"{source.name} is an edge build, but {reference} is not")
        return reference

    rendered = []
    for manifest in copy.deepcopy(source.manifests):
        annotations = manifest["metadata"].get("annotations", {})
        if CHART_ANNOTATION in annotations:
            chart = pin("charts", annotations[CHART_ANNOTATION])
            manifest["spec"] |= {
                "url": f"oci://{chart.repository}",
                "ref": {"tag": chart.tag, "digest": chart.digest},
            }
        if IMAGES_ANNOTATION in annotations:
            images = from_yaml(annotations[IMAGES_ANNOTATION].encode(), f"{source.name}: {IMAGES_ANNOTATION}")
            pins = _image_pins(manifest, {path: pin("images", image) for path, image in images.items()})
            manifest["spec"]["valuesFrom"] = [
                {"kind": "ConfigMap", "name": pins["metadata"]["name"], "valuesKey": "values.yaml"},
                *manifest["spec"].get("valuesFrom", []),
            ]
            rendered.append(pins)
        rendered.append(manifest)
    return rendered


def _image_pins(release: dict, images: dict[str, Reference]) -> dict:
    """Image digests live in a ConfigMap that the release reads, so a new image needs no new chart."""
    values: dict = {}
    for path, image in images.items():
        *parents, leaf = path.split(".")
        target = values
        for parent in parents:
            target = target.setdefault(parent, {})
        target[leaf] = {"repository": image.repository, "tag": image.tag, "digest": image.digest}
    return config_map(f"{release['metadata']['name']}-images", {"values.yaml": to_yaml(values).decode()})
