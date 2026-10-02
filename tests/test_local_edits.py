"""agent/local_edits.py: uncommitted edits on a lab checkout are announced, snapshotted, and never lost by `sync`.

Uses real git against throwaway repositories (a bare "origin" plus a working clone), because the behavior under
test *is* git's: a snapshot ref that restores edits, and a fast-forward pull that must not discard anything."""

from __future__ import annotations

import io
import subprocess
from pathlib import Path

import pytest

from agent import local_edits

ENV = {
    "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.test",
    "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.test",
}


def git(cwd: Path, *args: str) -> str:
    import os

    result = subprocess.run(
        ["git", *args], cwd=cwd, capture_output=True, text=True, check=True, env={**os.environ, **ENV}
    )
    return result.stdout.strip()


@pytest.fixture
def lab(tmp_path: Path) -> Path:
    """A working clone with one tracked file, tracking a bare origin."""
    origin = tmp_path / "origin.git"
    git(tmp_path, "init", "--bare", "-b", "main", str(origin))
    work = tmp_path / "work"
    git(tmp_path, "clone", str(origin), str(work))
    (work / "app.py").write_text("one\n")
    (work / "notes.txt").write_text("notes\n")
    git(work, "add", "app.py", "notes.txt")
    git(work, "commit", "-m", "first")
    git(work, "push", "-u", "origin", "main")
    return work


def push_upstream_change(lab: Path, text: str = "two\n") -> None:
    """Advance origin from a second clone, as another developer's push would."""
    other = lab.parent / "other"
    if not other.exists():
        git(lab.parent, "clone", str(lab.parent / "origin.git"), str(other))
    (other / "app.py").write_text(text)
    git(other, "commit", "-am", "upstream")
    git(other, "push")


def test_clean_checkout_is_silent_and_takes_no_snapshot(lab: Path):
    out = io.StringIO()
    local_edits.guard(lab, out=out)
    assert out.getvalue() == ""
    assert git(lab, "for-each-ref", local_edits.SNAPSHOT_REF_PREFIX) == ""


def test_guard_announces_edits_and_saves_a_recoverable_snapshot(lab: Path):
    (lab / "app.py").write_text("edited on the host\n")
    out = io.StringIO()
    local_edits.guard(lab, out=out)
    text = out.getvalue()
    assert "LOCAL EDITS ON THIS LAB CHECKOUT" in text
    assert "app.py" in text
    assert "No LOCAL_EDITS.md entry explains these" in text

    ref = git(lab, "for-each-ref", local_edits.SNAPSHOT_REF_PREFIX, "--format=%(refname)")
    assert ref.startswith(local_edits.SNAPSHOT_REF_PREFIX)
    # The whole point: the edit survives being thrown away.
    git(lab, "checkout", "--", "app.py")
    assert (lab / "app.py").read_text() == "one\n"
    git(lab, "stash", "apply", ref)
    assert (lab / "app.py").read_text() == "edited on the host\n"


def test_guard_shows_the_declared_reason_instead_of_the_warning(lab: Path):
    (lab / "app.py").write_text("edited\n")
    (lab / local_edits.DECLARATION_FILE).write_text("app.py: testing a retry change. Agent X, 2026-10-02.\n")
    out = io.StringIO()
    local_edits.guard(lab, out=out)
    assert "testing a retry change" in out.getvalue()
    assert "No LOCAL_EDITS.md entry" not in out.getvalue()


def test_same_edits_are_not_snapshotted_twice(lab: Path):
    (lab / "app.py").write_text("edited\n")
    first = local_edits.snapshot(lab)
    assert first is not None
    assert local_edits.snapshot(lab) is None
    (lab / "app.py").write_text("edited again\n")
    assert local_edits.snapshot(lab) is not None


def test_old_snapshots_are_pruned(lab: Path):
    (lab / "app.py").write_text("edited\n")
    ref = local_edits.snapshot(lab)
    assert ref
    assert local_edits.prune_snapshots(lab) == 0
    assert local_edits.prune_snapshots(lab, now=10**11) == 1
    assert git(lab, "for-each-ref", local_edits.SNAPSHOT_REF_PREFIX) == ""


def test_opt_out_and_non_git_roots_do_nothing(lab: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    (lab / "app.py").write_text("edited\n")
    monkeypatch.setenv(local_edits.OPT_OUT_ENV, "1")
    out = io.StringIO()
    local_edits.guard(lab, out=out)
    assert out.getvalue() == ""
    monkeypatch.delenv(local_edits.OPT_OUT_ENV)
    plain = tmp_path / "plain"
    plain.mkdir()
    local_edits.guard(plain, out=out)
    assert out.getvalue() == ""


def test_guard_never_raises(lab: Path, monkeypatch: pytest.MonkeyPatch):
    (lab / "app.py").write_text("edited\n")
    monkeypatch.setattr(local_edits, "modified_files", lambda _root: (_ for _ in ()).throw(RuntimeError("boom")))
    local_edits.guard(lab, out=io.StringIO())


def test_sync_fast_forwards_a_clean_checkout(lab: Path):
    push_upstream_change(lab)
    messages: list[str] = []
    assert local_edits.sync(lab, say=messages.append) == 0
    assert (lab / "app.py").read_text() == "two\n"
    assert any("Synced:" in line for line in messages)


def test_sync_refuses_with_edits_and_discards_nothing(lab: Path):
    push_upstream_change(lab)
    (lab / "app.py").write_text("my unfinished work\n")
    messages: list[str] = []
    assert local_edits.sync(lab, say=messages.append) == 1
    assert (lab / "app.py").read_text() == "my unfinished work\n"
    joined = "\n".join(messages)
    assert "Refusing to sync" in joined and "--stash" in joined
    assert git(lab, "for-each-ref", local_edits.SNAPSHOT_REF_PREFIX, "--format=%(refname)")


def test_sync_stash_sets_edits_aside_pulls_and_says_how_to_get_them_back(lab: Path):
    push_upstream_change(lab)
    (lab / "notes.txt").write_text("my unfinished work\n")
    messages: list[str] = []
    assert local_edits.sync(lab, stash=True, say=messages.append) == 0
    assert (lab / "app.py").read_text() == "two\n"
    assert (lab / "notes.txt").read_text() == "notes\n"
    assert "lab sync" in git(lab, "stash", "list")
    assert "git stash pop" in "\n".join(messages)
    git(lab, "stash", "pop")
    assert (lab / "notes.txt").read_text() == "my unfinished work\n"


def test_sync_reports_a_failed_pull_and_keeps_the_stash(lab: Path):
    (lab / "app.py").write_text("my unfinished work\n")
    # A diverged history cannot fast-forward.
    (lab / "other.txt").write_text("local commit\n")
    git(lab, "add", "other.txt")
    git(lab, "commit", "-m", "local only")
    push_upstream_change(lab)
    messages: list[str] = []
    assert local_edits.sync(lab, stash=True, say=messages.append) == 1
    joined = "\n".join(messages)
    assert "git pull --ff-only failed" in joined
    assert "stash@{0}" in joined
    assert "lab sync" in git(lab, "stash", "list")


def test_sync_on_a_non_git_directory_is_an_error(tmp_path: Path):
    messages: list[str] = []
    assert local_edits.sync(tmp_path, say=messages.append) == 1
    assert "not a git checkout" in messages[0]
