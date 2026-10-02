"""Make uncommitted edits to a product lab's own checkout obvious and recoverable.

A lab host runs committed code; real changes belong in git. Edits made directly on the host are sometimes the
quickest way to test something, so this does not forbid them. It makes sure they are never silent and never
lost:

* every command snapshots modified tracked files under ``refs/lab-snapshots/`` (a ``git stash create`` commit:
  it does not touch the work tree, and ``git stash apply <ref>`` restores it);
* every command prints a banner naming the edited files and the ``LOCAL_EDITS.md`` entry that explains them,
  or says there is none;
* ``lab sync`` updates the checkout (``git pull --ff-only``) without ever discarding work, so nobody needs
  ``git restore`` or ``git reset --hard`` to get unblocked.

Scope: tracked files only. Untracked and gitignored files (a host's local overlays and env file) are not
snapshotted -- keep a dated ``.bak`` beside any such edit and declare it in ``LOCAL_EDITS.md``.

Nothing here may ever stop a lab command. The guard swallows its own failures; only ``sync`` reports errors,
because that is the command the user asked to do it.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Callable, TextIO

SNAPSHOT_REF_PREFIX = "refs/lab-snapshots/"
DECLARATION_FILE = "LOCAL_EDITS.md"
RETENTION_DAYS = 30
OPT_OUT_ENV = "LAB_NO_LOCAL_EDIT_GUARD"
_MAX_DECLARATION_LINES = 8

# Snapshot commits need an author; a lab host may have no git identity configured.
_IDENTITY = ("-c", "user.name=lab-snapshot", "-c", "user.email=lab-snapshot@localhost")


def _git(root: Path, *args: str, identity: bool = False) -> subprocess.CompletedProcess[str]:
    command = ["git", *(_IDENTITY if identity else ()), *args]
    return subprocess.run(
        command, cwd=str(root), capture_output=True, text=True, encoding="utf-8", errors="replace", check=False
    )


def is_git_checkout(root: Path) -> bool:
    return (root / ".git").exists()


def modified_files(root: Path) -> list[str]:
    """Tracked files with uncommitted changes, as ``git status --porcelain`` lines (``" M path"``)."""
    result = _git(root, "status", "--porcelain", "--untracked-files=no")
    if result.returncode != 0:
        return []
    return [line for line in result.stdout.splitlines() if line.strip()]


def snapshot(root: Path, *, now: datetime | None = None) -> str | None:
    """Save modified tracked files as ``refs/lab-snapshots/<UTC time>``; return the ref, or None.

    None means there was nothing to save, or an identical snapshot already exists (the same edits are not
    re-saved on every command)."""
    created = _git(root, "stash", "create", identity=True)
    commit = created.stdout.strip()
    if created.returncode != 0 or not commit:
        return None
    tree = _git(root, "rev-parse", f"{commit}^{{tree}}").stdout.strip()
    for line in _git(root, "for-each-ref", SNAPSHOT_REF_PREFIX, "--format=%(objectname)").stdout.split():
        if _git(root, "rev-parse", f"{line}^{{tree}}").stdout.strip() == tree:
            return None
    stamp = (now or datetime.now(UTC)).strftime("%Y%m%dT%H%M%SZ")
    ref = f"{SNAPSHOT_REF_PREFIX}{stamp}"
    if _git(root, "update-ref", ref, commit).returncode != 0:
        return None
    return ref


def prune_snapshots(root: Path, *, retention_days: int = RETENTION_DAYS, now: float | None = None) -> int:
    """Delete snapshot refs older than the retention window; return how many were removed."""
    cutoff = (time.time() if now is None else now) - retention_days * 86400
    listing = _git(root, "for-each-ref", SNAPSHOT_REF_PREFIX, "--format=%(refname) %(creatordate:unix)")
    removed = 0
    for line in listing.stdout.splitlines():
        ref, _, created = line.rpartition(" ")
        if ref and created.isdigit() and int(created) < cutoff and _git(root, "update-ref", "-d", ref).returncode == 0:
            removed += 1
    return removed


def declaration(root: Path) -> str | None:
    """The product lab's ``LOCAL_EDITS.md`` text, or None if it is absent or empty."""
    path = root / DECLARATION_FILE
    try:
        text = path.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return text or None


def banner_lines(files: list[str], declared: str | None, saved_as: str | None) -> list[str]:
    lines = ["", "!! LOCAL EDITS ON THIS LAB CHECKOUT (uncommitted, tracked files)"]
    lines += [f"   {entry}" for entry in files]
    lines.append("   These are for testing only. When done, commit and push from a normal clone, then run")
    lines.append("   `lab sync` here -- or revert them. Do not leave them on the lab.")
    if saved_as:
        lines.append(f"   Saved a recoverable copy: {saved_as}  (restore with: git stash apply {saved_as})")
    if declared:
        shown = declared.splitlines()
        lines.append(f"   {DECLARATION_FILE}:")
        lines += [f"     {text}" for text in shown[:_MAX_DECLARATION_LINES]]
        if len(shown) > _MAX_DECLARATION_LINES:
            lines.append(f"     ... ({len(shown) - _MAX_DECLARATION_LINES} more lines)")
    else:
        lines.append(f"   No {DECLARATION_FILE} entry explains these. Add one: what changed, why, who or which")
        lines.append("   agent, the date, and when it comes out.")
    lines.append("")
    return lines


def guard(root: Path, *, out: TextIO | None = None) -> None:
    """Snapshot and announce uncommitted tracked edits. Never raises, never blocks."""
    if os.environ.get(OPT_OUT_ENV) or not is_git_checkout(root):
        return
    try:
        files = modified_files(root)
        if not files:
            return
        saved_as = snapshot(root)
        prune_snapshots(root)
        print("\n".join(banner_lines(files, declaration(root), saved_as)), file=out or sys.stderr, flush=True)
    except Exception:  # noqa: BLE001 - a guard must never be the reason a lab command fails
        return


def sync(root: Path, *, stash: bool = False, say: Callable[[str], None] = print) -> int:
    """Fast-forward the checkout (and its submodules) to its upstream without discarding anything.

    Refuses while tracked files are modified, unless ``stash`` is set, which saves them with
    ``git stash push`` first. Either way a snapshot is taken before anything changes."""
    if not is_git_checkout(root):
        say(f"{root} is not a git checkout; nothing to sync.")
        return 1

    saved_as = snapshot(root)
    files = modified_files(root)
    stashed = False
    if files:
        if not stash:
            # `lab`'s entry point already printed the full banner (files, declaration, snapshot) above this.
            say(f"Refusing to sync: {len(files)} tracked file(s) have uncommitted edits.")
            if saved_as:
                say(f"A recoverable copy was saved: {saved_as}")
            say("Resolve them first, then re-run `lab sync`:")
            say("  * keep them:    commit and push from a normal clone, then `lab sync`")
            say("  * set aside:    `lab sync --stash` (saved with git stash; nothing is discarded)")
            say("  * abandon them: they are already saved; revert them deliberately yourself")
            return 1
        stamp = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        pushed = _git(root, "stash", "push", "-m", f"lab sync {stamp}: {len(files)} local edit(s)", identity=True)
        if pushed.returncode != 0:
            say(f"Could not stash the local edits, so nothing was changed:\n{pushed.stderr.strip()}")
            return 1
        stashed = True

    before = _git(root, "rev-parse", "--short", "HEAD").stdout.strip()
    pulled = _git(root, "pull", "--ff-only")
    if pulled.returncode != 0:
        say(f"git pull --ff-only failed; the checkout was not changed.\n{(pulled.stderr or pulled.stdout).strip()}")
        if stashed:
            say("Your local edits are saved in `git stash list` (stash@{0}); `git stash pop` puts them back.")
        return 1
    if (root / ".gitmodules").exists():
        updated = _git(root, "submodule", "update", "--init", "--recursive")
        if updated.returncode != 0:
            say(f"Pulled, but updating submodules failed:\n{(updated.stderr or updated.stdout).strip()}")
            return 1
    after = _git(root, "rev-parse", "--short", "HEAD").stdout.strip()
    say(f"Synced: {before} -> {after}." if before != after else f"Already up to date at {after}.")
    if stashed:
        say("Your local edits are saved as stash@{0}. Decide now: `git stash pop` to continue testing them")
        say(f"(then commit them in git properly and update {DECLARATION_FILE}), or `git stash drop` to abandon.")
    return 0
