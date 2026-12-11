from __future__ import annotations

import subprocess

import pytest

from agent import diagnostics, volumes


def test_redaction_handles_overlapping_secrets_and_configured_names_without_hiding_ordinary_values():
    values = {"EXPLICIT": "abc", "relay_password": "abcdef", "API_TOKEN": "long-token", "PORT": "123456"}
    text = diagnostics.redact("abc abcdef long-token 123456", values, secret_names=["EXPLICIT"], configured=True)
    assert text == "[REDACTED] [REDACTED] [REDACTED] 123456"
    assert diagnostics.redact("abc", values) == "abc"


def test_capture_preserves_utf8_combines_log_streams_and_redacts_every_artifact(tmp_path):
    calls = []

    def run(*args):
        calls.append(args)
        return subprocess.CompletedProcess(args, 1, "secret ┌", " stderr")

    files = diagnostics.capture_compose(tmp_path, run, scrub=lambda text: text.replace("secret", "[REDACTED]"))
    assert list(files) == ["compose_ps", "compose_config", "compose_logs"]
    assert (tmp_path / files["compose_logs"]).read_text(encoding="utf-8") == "[REDACTED] ┌ stderr"
    assert "--no-interpolate" in calls[1] and "--no-color" in calls[2]
    assert all("secret" not in (tmp_path / filename).read_text() for filename in files.values())


def test_volume_inspection_is_read_only_and_preserves_empty_marker_contracts():
    calls = []

    def docker(*args):
        calls.append(args)
        return subprocess.CompletedProcess(args, 0, "", "")

    assert volumes.exists("v", docker=docker)
    assert volumes.is_empty("v", image="helper", docker=docker)
    assert volumes.has_marker("v", "marker", image="helper", docker=docker)
    volumes.listing("v", image="helper", docker=docker)
    assert all("v:/v:ro" in args for args in calls[1:])
    assert "sha256sum" in calls[-1][-1]


@pytest.mark.parametrize("failure", ["populated", "other-user", "ownership-query", "copy", "verification", "marker"])
def test_volume_migration_rejects_unsafe_or_unverified_copies(failure):
    calls = []

    def docker(*args):
        calls.append(args)
        code, output = 0, ""
        if args[:2] == ("volume", "inspect"):
            code = 0
        elif args[0] == "ps":
            output = "writer" if failure in ("other-user", "ownership-query") else ""
            if "--filter" in args and any("compose.service" in arg for arg in args):
                output = ""
                code = 1 if failure == "ownership-query" else 0
        elif args[-1] == "ls -A /v":
            output = "existing data" if failure == "populated" else ""
        elif args[-3:-1] == ("test", "-f"):
            code = 1
        elif args[-1] == "cp -a /from/. /to/":
            code = 1 if failure == "copy" else 0
        elif args[-2] == "touch":
            code = 1 if failure == "marker" else 0
        elif args[0] == "run":
            output = "different" if failure == "verification" and "new:/v:ro" in args else "same"
        return subprocess.CompletedProcess(args, code, output, "failure" if code else "")

    with pytest.raises(RuntimeError):
        volumes.migrate_copy("old", "new", marker="marker", allowed_service="app", image="helper", docker=docker)
    assert not any(args[:2] == ("volume", "rm") for args in calls)
    if failure in ("populated", "other-user", "ownership-query"):
        assert not any("cp -a" in str(args) for args in calls)
