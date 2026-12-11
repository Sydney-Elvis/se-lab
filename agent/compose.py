"""Tier A Compose operations for explicit projects, independent of a lab's layout."""

from __future__ import annotations

import os
import re
import subprocess
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import common


def docker(*arguments: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["docker", *arguments], capture_output=True, text=True,
                          encoding="utf-8", errors="replace", check=False)


def validate_project_name(name: str) -> str:
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", name):
        raise ValueError("Compose project names may contain lowercase letters, digits, hyphens, and underscores only.")
    return name


def command(*arguments: str, project: str, files: Sequence[Path], env_file: Path | None = None,
            profiles: Sequence[str] = (), base_command: Sequence[str] = ("docker", "compose")) -> list[str]:
    validate_project_name(project)
    if not files:
        raise ValueError("At least one Compose file is required.")
    result = list(base_command)
    if env_file is not None:
        result += ["--env-file", str(env_file)]
    result += ["--project-name", project]
    for path in files:
        result += ["--file", str(path)]
    for profile in profiles:
        result += ["--profile", profile]
    return result + list(arguments)


def run(*arguments: str, project: str, files: Sequence[Path], values: dict[str, str] | None = None,
        env_file: Path | None = None, profiles: Sequence[str] = (), capture: bool = False) -> subprocess.CompletedProcess[str]:
    environment = {**os.environ, **(values or {})}
    args = command(*arguments, project=project, files=files, env_file=env_file, profiles=profiles)
    if capture:
        return subprocess.run(args, env=environment, text=True, encoding="utf-8", errors="replace",
                              capture_output=True, check=False)
    dashboard = common.active_dashboard()
    if dashboard is not None:
        return common.stream_subprocess_to_dashboard(dashboard, args, env=environment, check=False)
    return subprocess.run(args, env=environment, text=True, capture_output=False, check=False)


def service_states(output: str) -> dict[str, dict[str, Any]]:
    return {row["Service"]: {"state": row.get("State"), "health": row.get("Health"), "exit_code": row.get("ExitCode")}
            for row in common.parse_compose_ps_json(output) if isinstance(row, dict) and isinstance(row.get("Service"), str)}


def service_lines(entries: Sequence[dict[str, Any]], *, heading: str = "Services:", include_status: bool = True) -> list[str]:
    entries = [entry for entry in entries if isinstance(entry, dict)]
    if not entries:
        return [f"{heading} none"]
    rows = []
    for entry in entries:
        ports = []
        for publisher in entry.get("Publishers") or ():
            if not isinstance(publisher, dict) or not publisher.get("PublishedPort"):
                continue
            mapping = f"{publisher['PublishedPort']}->{publisher.get('TargetPort', '?')}/{publisher.get('Protocol', 'tcp')}"
            if mapping not in ports:
                ports.append(mapping)
        row = [str(entry.get("Service") or entry.get("Name") or "?"),
               str(entry.get("State") or (entry.get("Status") if not include_status else None) or "unknown"), str(entry.get("Health") or "-")]
        if include_status:
            row.append(str(entry.get("Status") or "-"))
        rows.append([*row, ", ".join(ports) or "-"])
    headings = ["SERVICE", "STATE", "HEALTH", *(["STATUS"] if include_status else []), "PORTS"]
    widths = [max(len(label), *(len(row[i]) for row in rows)) for i, label in enumerate(headings)]
    return [heading, *("  " + "  ".join(value.ljust(widths[i]) for i, value in enumerate(row))
                      for row in [headings, *rows])]


def running_image_revision(project: str, service: str, *, label: str = "org.opencontainers.image.revision") -> str | None:
    containers = subprocess.run(
        ["docker", "ps", "-q", "--filter", f"label=com.docker.compose.project={project}",
         "--filter", f"label=com.docker.compose.service={service}"],
        capture_output=True, text=True, encoding="utf-8", errors="replace", check=False,
    ).stdout.split()
    if not containers:
        return None
    result = subprocess.run(["docker", "inspect", "--format", f'{{{{index .Config.Labels "{label}"}}}}', containers[0]],
                            capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)
    return result.stdout.strip() if result.returncode == 0 else ""


def container_ids(project: str, *, include_stopped: bool = False,
                  docker: Callable[..., subprocess.CompletedProcess[str]]) -> frozenset[str]:
    result = docker("ps", *(("--all",) if include_stopped else ()), "--quiet", "--filter", f"label=com.docker.compose.project={project}")
    if result.returncode:
        raise RuntimeError(f"Could not list containers of stack {project!r}: {result.stderr.strip()}")
    return frozenset(result.stdout.split())


def published_port_conflicts(ports: dict[str, int], *, exclude_prefixes: Sequence[str] = (),
                             docker: Callable[..., subprocess.CompletedProcess[str]]) -> list[tuple[str, str, int]]:
    """Best-effort diagnostics for fixed published host ports; exclusion policy belongs to the caller."""
    result = docker("ps", "--format", "{{.Names}}\t{{.Ports}}")
    if result.returncode:
        return []
    conflicts = []
    for line in result.stdout.splitlines():
        name, _, published = line.partition("\t")
        if not name or name.startswith(tuple(exclude_prefixes)):
            continue
        conflicts.extend((name, label, port) for label, port in ports.items() if f":{port}->" in published)
    return conflicts


@dataclass(slots=True, frozen=True)
class Stack:
    project: str
    compose_file: str


def ordered_stacks(chains: Iterable[Sequence[Stack]]) -> list[Stack]:
    stacks: dict[str, Stack] = {}
    for chain in chains:
        for stack in chain:
            known = stacks.setdefault(stack.project, stack)
            if known != stack:
                raise ValueError(f"Project {stack.project!r} is given two different files ({known.compose_file} and {stack.compose_file}).")
    return list(stacks.values())


def up_stacks(chains: Sequence[Sequence[Stack]], *, container_ids: Callable[[Stack], frozenset[str]],
              run_stack: Callable[..., None], known_chains: Sequence[Sequence[Stack]] = (),
              prepare_dependents: Callable[[Sequence[Sequence[Stack]]], None] | None = None) -> None:
    """Recreate running dependents when their shared network/base container changes."""
    changed: set[str] = set()
    selected = ordered_stacks(chains)
    for stack in selected:
        base_changed = any(chain[0].project in changed for chain in chains if chain and stack in chain[1:])
        before = container_ids(stack)
        flags = ("--force-recreate",) if base_changed and before else ()
        print(f"Bringing up stack {stack.project}...", flush=True)
        run_stack(stack, "up", "--detach", "--build", "--wait", *flags)
        if container_ids(stack) != before:
            changed.add(stack.project)
    affected = [chain for chain in known_chains if chain and chain[0].project in changed]
    stranded = [stack for stack in ordered_stacks(affected) if stack not in selected and container_ids(stack)]
    if stranded and prepare_dependents is not None:
        prepare_dependents(affected)
    for stack in stranded:
        print(f"Recreating stack {stack.project}: what it joins was replaced.", flush=True)
        run_stack(stack, "up", "--detach", "--force-recreate", "--wait")


def down_stacks(chains: Sequence[Sequence[Stack]], *, container_ids: Callable[[Stack], frozenset[str]],
                run_stack: Callable[..., None], volumes: bool = False) -> list[str]:
    stopped = []
    for stack in reversed(ordered_stacks(chains)):
        if not container_ids(stack):
            continue
        run_stack(stack, "down", "--remove-orphans", *(("--volumes",) if volumes else ()))
        stopped.append(stack.project)
    return stopped
