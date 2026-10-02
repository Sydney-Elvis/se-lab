"""`lab sync` — update this lab checkout from git without ever discarding local work."""

from __future__ import annotations

import argparse

from .. import local_edits, registry, runtime
from ..config import Config

HELP = (
    "Fast-forward this lab checkout (and its submodules) from its upstream with `git pull --ff-only`. "
    "Takes a recoverable snapshot first and refuses while tracked files have uncommitted edits; "
    "pass --stash to set them aside with git stash instead. Never discards anything."
)


def _configure_sync(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--stash",
        action="store_true",
        help="Set uncommitted tracked edits aside with `git stash push` so the pull can proceed",
    )


@registry.command("sync", help=HELP, configure=_configure_sync)
def handle_sync(args: argparse.Namespace, config: Config) -> int:
    return local_edits.sync(runtime.REPO_ROOT, stash=args.stash)
