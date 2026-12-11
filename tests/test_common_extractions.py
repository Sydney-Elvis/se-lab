from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent import common, polling


def test_strict_environment_loading_preserves_shell_precedence_and_does_not_print_bad_values(tmp_path, monkeypatch):
    path = tmp_path / "lab.env"
    path.write_text("# comment\nVALUE=file\nEMPTY=\n")
    monkeypatch.setenv("VALUE", "shell")
    assert common.load_env_file(path, required=True, strict=True, environment=True) == {"VALUE": "shell", "EMPTY": ""}
    assert common.load_env_file(path)["VALUE"] == "file"
    path.write_text("secret-that-must-not-be-echoed")
    with pytest.raises(SystemExit, match="line 1") as error:
        common.load_env_file(path, strict=True)
    assert "secret-that" not in str(error.value)
    assert common.load_env_file(path) == {}
    with pytest.raises(SystemExit, match="Missing"):
        common.load_env_file(tmp_path / "missing", required=True)


def test_keyed_git_checkout_uses_the_key_for_validation_and_every_command(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(common, "repo_dir", lambda key=None: tmp_path / (key or "default"))
    monkeypatch.setattr(common, "git_assert_remote_branch", lambda branch, **kwargs: calls.append((branch, kwargs)))
    monkeypatch.setattr(common, "run", lambda command, **kwargs: calls.append((command, kwargs)))
    common.git_prepare_branch("feature/test", key="component")
    assert calls[1] == ("feature/test", {"key": "component"})
    assert all(kwargs["cwd"] == tmp_path / "component" for command, kwargs in calls if isinstance(command, list))
    assert calls[-1][0] == ["git", "reset", "--hard", "origin/feature/test"]


def test_scenario_names_remain_unique_with_a_frozen_clock(monkeypatch):
    monkeypatch.setattr(common, "datetime", SimpleNamespace(now=lambda _: datetime(2026, 12, 10, tzinfo=UTC)))
    names = {common.unique_project_name("example-lab", "CASE-01") for _ in range(20)}
    assert len(names) == 20 and all(name.startswith("example-lab-case-01-") for name in names)
    with pytest.raises(ValueError):
        common.unique_project_name("Unsafe Name")


def test_build_stamp_uses_commit_date_and_consumer_chosen_environment_prefix(monkeypatch):
    monkeypatch.setattr(common, "git_commit", lambda _: "revision")
    monkeypatch.setattr(common, "run_capture", lambda *_, **__: SimpleNamespace(returncode=0, stdout="2026-12-10T00:00:00Z\n"))
    assert common.source_build_stamp("EXAMPLE_SOURCE_DIR", Path(".")) == {
        "EXAMPLE_BUILD_REVISION": "revision", "EXAMPLE_BUILD_DATE": "2026-12-10T00:00:00Z",
    }
    assert common.source_build_stamp("UNRELATED_SETTING", Path(".")) == {}


@pytest.mark.parametrize("value", ["not-a-number", "0", "65536"])
def test_tcp_port_rejects_invalid_values(value):
    with pytest.raises(SystemExit):
        common.tcp_port({"EXAMPLE_PORT": value}, "EXAMPLE_PORT", 80)


def test_polling_returns_the_observation_and_obeys_the_actual_timeout(monkeypatch):
    now = [0.0]
    monkeypatch.setattr(polling.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(polling.time, "sleep", lambda seconds: now.__setitem__(0, now[0] + seconds))
    result = {"status": "ready"}
    assert polling.wait_for(lambda: result if now[0] >= 2 else None, timeout=3) is result
    with pytest.raises(TimeoutError, match="waiting for service"):
        polling.wait_for(lambda: False, timeout=1, what="service")
    assert now[0] == 3
