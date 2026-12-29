"""The whole story in one run. It works in demo-run/, a throwaway copy of this repository."""

from __future__ import annotations

import shutil
from collections.abc import Callable
from pathlib import Path

from .common import PipelineError, Repo, from_yaml, long_path, read_files, to_yaml, write_file
from .local import build_all, read_trigger
from .oci import Registry
from .publish import publish
from .report import say


def copy_sources(root: Path, target: Path) -> Repo:
    """Copy what people write, without anything generated, and start again at version 1.0.0."""
    for folder in ("images", "charts", "packages", "environments"):
        for path, data in read_files(root / folder).items():
            if "generated" not in path.split("/") and not path.endswith("package.lock.json"):
                write_file(target / folder / path, data)
    write_file(target / "VERSION", b"1.0.0\n")
    dev = target / "environments" / "dev" / "cluster.yaml"
    definition = from_yaml(dev.read_bytes(), dev.name)
    definition["spec"]["requires"] = [{"name": "orders", "range": "^1.0.0"}]
    write_file(dev, to_yaml(definition))
    return Repo(target)


def run(root: Path, execute: Callable[[list[str], Repo], None]) -> None:
    """Tell the story. This fails if a command that has to be refused goes through."""
    folder = root / "demo-run"
    if folder.exists():
        shutil.rmtree(long_path(folder))
    repo = copy_sources(root, folder)
    code = folder / "images" / "orders-api" / "main.py"

    def refused(code: str, action: Callable[[], object]) -> None:
        try:
            action()
        except PipelineError as error:
            if error.code != code:
                raise
            say(f"refused  {error}")
        else:
            raise AssertionError(f"this should have been refused with {code}")

    def command(line: str, refused_with: str | None = None) -> None:
        say(f"> {line}")
        if refused_with:
            refused(refused_with, lambda: execute(line.split(), repo))
        else:
            execute(line.split(), repo)

    print("A line that starts with > is a command. Put `python -m pipeline` in front to run it yourself.")

    _title("1. A pull request builds and checks everything, and publishes nothing")
    command("release --as pr:61")

    _title("2. Merging to main publishes each artifact once, to the edge channel")
    command("release --as main")

    _title("3. Running the same commit again changes nothing")
    command("release --as main")

    _title("4. A handoff that changed after its build never reaches the registry")
    run_id, needs, sealer = build_all(repo, read_trigger(repo, "main"))
    archive = repo.handoffs(run_id) / "image-orders-api.tar"
    write_file(archive, archive.read_bytes().replace(b"orders api", b"orders apl"))
    refused("handoff-changed", lambda: publish(Registry(repo.registry), archive.parent, needs, sealer))

    _title("5. Dev solves its cluster definition into a lock, and the cluster follows the lock")
    say("cluster.yaml only asks for orders. postgres joins because orders needs a database.")
    command("refresh dev")
    command("deploy dev")

    _title("6. The same digests move to staging and then to production")
    command("promote production --approve", refused_with="no-lock")
    command("promote staging")
    command("deploy staging")
    command("promote production", refused_with="approval-required")
    command("promote production --approve")
    command("deploy production")

    _title("7. Version 1.1.0 is published, and each stage moves only when someone asks")
    write_file(folder / "VERSION", b"1.1.0\n")
    write_file(code, code.read_bytes() + b"# a change\n")
    command("release --as main")
    command("refresh dev")
    command("upgrade dev orders")
    command("promote staging", refused_with="not-proven")
    command("deploy dev")
    command("promote staging")

    _title("8. A generated file that was edited by hand is caught")
    generated = folder / "environments" / "dev" / "generated" / "orders.yaml"
    write_file(generated, generated.read_bytes().replace(b"logLevel: debug", b"logLevel: error"))
    command("check dev", refused_with="generated-drift")

    _title("9. New code under an old version is caught")
    write_file(code, code.read_bytes() + b"# another change\n")
    command("release --as main", refused_with="conflict")

    print("\nDone. Every file this made is in demo-run/.")


def _title(text: str) -> None:
    print(f"\n{text}")
