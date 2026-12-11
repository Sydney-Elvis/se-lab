from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent import common, compose


def test_explicit_project_command_preserves_file_order_profiles_and_arguments():
    args = compose.command("up", "--wait", project="example-case", files=[Path("base.yaml"), Path("extra.yaml")],
                           env_file=Path("lab.env"), profiles=["test", "smtp"])
    assert args == ["docker", "compose", "--env-file", "lab.env", "--project-name", "example-case",
                    "--file", "base.yaml", "--file", "extra.yaml", "--profile", "test", "--profile", "smtp", "up", "--wait"]
    with pytest.raises(ValueError):
        compose.command("ps", project="unsafe name", files=[Path("x")])
    with pytest.raises(ValueError):
        compose.command("ps", project="valid", files=[])


def test_capture_uses_utf8_replacement_and_explicit_values_override_environment(monkeypatch):
    calls = []
    monkeypatch.setenv("EXAMPLE", "old")
    monkeypatch.setattr(compose.subprocess, "run", lambda args, **kwargs: calls.append((args, kwargs)) or SimpleNamespace(returncode=0))
    compose.run("ps", project="example", files=[Path("x")], values={"EXAMPLE": "new"}, capture=True)
    assert calls[0][1]["env"]["EXAMPLE"] == "new"
    assert calls[0][1]["encoding"] == "utf-8" and calls[0][1]["errors"] == "replace"


def test_non_capture_uses_shared_dashboard_streaming(monkeypatch):
    dashboard = object()
    seen = []
    monkeypatch.setattr(common, "active_dashboard", lambda: dashboard)
    monkeypatch.setattr(common, "stream_subprocess_to_dashboard", lambda *args, **kwargs: seen.append((args, kwargs)) or "streamed")
    assert compose.run("up", project="example", files=[Path("x")]) == "streamed"
    assert seen[0][0][0] is dashboard and seen[0][1]["check"] is False


def test_service_json_forms_and_display_share_the_same_interpretation():
    entry = {"Service": "app", "State": "running", "Health": "healthy", "Status": "Up",
             "Publishers": [{"PublishedPort": 1234, "TargetPort": 80}, {"PublishedPort": 1234, "TargetPort": 80}, None]}
    assert compose.service_states(json.dumps([entry, 3]))["app"]["state"] == "running"
    assert compose.service_states(json.dumps(entry)) == compose.service_states(json.dumps(entry) + "\n")
    lines = compose.service_lines([entry, 3])
    assert sum(line.count("1234->80/tcp") for line in lines) == 1
    assert "STATUS" in lines[1] and "STATUS" not in compose.service_lines([entry], include_status=False)[1]
    assert compose.service_lines([]) == ["Services: none"]


def test_stack_replacement_recreates_running_dependents_but_never_starts_unselected_ones():
    base, one, two, absent = [compose.Stack(name, name + ".yaml") for name in ("base", "one", "two", "absent")]
    containers = {"base": frozenset({"old"}), "one": frozenset({"one-old"}), "two": frozenset({"two-old"})}
    calls, prepared = [], []

    def run(stack, *args):
        calls.append((stack.project, args))
        if stack == base:
            containers["base"] = frozenset({"new"})

    compose.up_stacks([(base, one)], known_chains=[(base, one), (base, two), (base, absent)],
        container_ids=lambda stack: containers.get(stack.project, frozenset()), run_stack=run,
        prepare_dependents=lambda chains: prepared.extend(chains))
    assert [name for name, _ in calls] == ["base", "one", "two"]
    assert "--force-recreate" in calls[1][1] and "--force-recreate" in calls[2][1]
    assert (base, two) in prepared
    stopped = compose.down_stacks([(base, one), (base, two)], container_ids=lambda stack: containers.get(stack.project, frozenset()),
                                  run_stack=run, volumes=True)
    assert stopped == ["two", "one", "base"]
    assert all("--volumes" in args for _, args in calls[-3:])


def test_stacks_are_deduplicated_and_conflicting_definitions_are_rejected():
    base = compose.Stack("base", "base.yaml")
    assert compose.ordered_stacks([(base,), (base,)]) == [base]
    with pytest.raises(ValueError, match="two different files"):
        compose.ordered_stacks([(base,), (compose.Stack("base", "different.yaml"),)])


@pytest.mark.parametrize("container,code,label,expected", [("", 0, "", None), ("id", 0, "revision", "revision"), ("id", 1, "", "")])
def test_image_revision_distinguishes_missing_service_from_missing_label(monkeypatch, container, code, label, expected):
    responses = iter([SimpleNamespace(stdout=container), SimpleNamespace(returncode=code, stdout=label)])
    monkeypatch.setattr(compose.subprocess, "run", lambda *_, **__: next(responses))
    assert compose.running_image_revision("project", "service") == expected


def test_published_port_diagnostics_do_not_confuse_similar_ports_or_owned_services():
    output = "old-case\t0.0.0.0:8080->80/tcp\nother\t0.0.0.0:18080->80/tcp\nshared-owned\t[::]:8080->80/tcp\n"
    conflicts = compose.published_port_conflicts({"app": 8080}, exclude_prefixes=["shared-"],
        docker=lambda *args: SimpleNamespace(returncode=0, stdout=output))
    assert conflicts == [("old-case", "app", 8080)]
