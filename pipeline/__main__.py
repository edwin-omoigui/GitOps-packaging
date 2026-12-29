"""The command line. Run `python -m pipeline --help` for the list."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from . import demo, github, local, report
from .common import PipelineError, Repo
from .deploy import deploy
from .stages import check, current_lock, promote, refresh


def main() -> int:
    try:
        execute(sys.argv[1:], Repo(Path.cwd()))
    except PipelineError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0


def execute(arguments: list[str], repo: Repo) -> None:
    options = _parser().parse_args(arguments)
    match options.command:
        case "demo":
            demo.run(repo.root, execute)
        case "release":
            report.show_results(local.release(repo, local.read_trigger(repo, options.trigger)))
        case "refresh":
            before = current_lock(repo, options.stage)
            report.show_lock(refresh(repo, options.stage, latest=options.latest), before)
        case "upgrade":
            before = current_lock(repo, options.stage)
            report.show_lock(refresh(repo, options.stage, upgrade=options.packages), before)
        case "promote":
            before = current_lock(repo, options.stage)
            report.show_lock(promote(repo, options.stage, approved=options.approve), before)
        case "check":
            check(repo, options.stage)
            report.say(f"{options.stage} is exactly what the pipeline would write")
        case "deploy":
            check(repo, options.stage)
            report.show_cluster(deploy(repo, options.stage))
        case "build":
            outputs = github.build_job(repo, os.environ, options.kind, options.name)
            with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as file:
                file.writelines(f"{key}={value}\n" for key, value in outputs.items())
            for key, value in outputs.items():
                report.say(f"{key}: {value}")
        case "seal":
            github.seal_job(repo, os.environ, options.handoff)
        case "publish":
            report.show_results(github.publish_job(repo, os.environ))
        case "gate":
            github.gate_job(repo, os.environ)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m pipeline", description="Package, release and promote.")
    commands = parser.add_subparsers(dest="command", required=True, metavar="command")

    commands.add_parser("demo", help="see everything happen once, in a throwaway copy")
    command = commands.add_parser("release", help="build, seal, verify and publish everything")
    command.add_argument("--as", dest="trigger", default="local", metavar="main|pr:<n>|local", help="who to act as")
    command = commands.add_parser("refresh", help="solve the first stage, keeping locked versions that still fit")
    command.add_argument("stage")
    command.add_argument("--latest", action="store_true", help="let every package move to its newest version")
    command = commands.add_parser("upgrade", help="solve the first stage, letting only the named packages move")
    command.add_argument("stage")
    command.add_argument("packages", nargs="+")
    command = commands.add_parser("check", help="prove that a stage's lock and generated files are untouched")
    command.add_argument("stage")
    command = commands.add_parser("deploy", help="check a stage, then roll it out to the stand-in cluster")
    command.add_argument("stage")
    command = commands.add_parser("promote", help="give a stage the lock that the stage before it runs")
    command.add_argument("stage")
    command.add_argument("--approve", action="store_true", help="confirm a stage that needs a person")

    command = commands.add_parser("build", help="CI job: build one artifact into a handoff")
    command.add_argument("kind", choices=("image", "chart", "package"))
    command.add_argument("name")
    command = commands.add_parser("seal", help="CI job: sign a handoff")
    command.add_argument("handoff")
    commands.add_parser("publish", help="CI job: verify every handoff, then publish")
    commands.add_parser("gate", help="CI job: the one required check")
    return parser


if __name__ == "__main__":
    sys.exit(main())
