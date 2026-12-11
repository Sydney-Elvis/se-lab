"""Tier A Docker volume inspection and verified copy migration; consumers choose names and ownership."""

from __future__ import annotations

import subprocess
from collections.abc import Callable

Docker = Callable[..., subprocess.CompletedProcess[str]]


def exists(volume: str, *, docker: Docker) -> bool:
    return docker("volume", "inspect", volume).returncode == 0


def listing(volume: str, *, image: str, docker: Docker) -> str:
    script = ("cd /v && find . -type f -exec sha256sum {} + | sort -k2; "
              "find . -exec stat -c '%F %a %u:%g %n' {} + | sort -k4")
    result = docker("run", "--rm", "-v", f"{volume}:/v:ro", image, "sh", "-ec", script)
    if result.returncode:
        raise RuntimeError(f"Could not list volume {volume!r}: {result.stderr.strip()}")
    return result.stdout


def is_empty(volume: str, *, image: str, docker: Docker) -> bool:
    result = docker("run", "--rm", "-v", f"{volume}:/v:ro", image, "sh", "-ec", "ls -A /v")
    if result.returncode:
        raise RuntimeError(f"Could not inspect volume {volume!r}: {result.stderr.strip()}")
    return not result.stdout.strip()


def has_marker(volume: str, marker: str, *, image: str, docker: Docker) -> bool:
    return docker("run", "--rm", "-v", f"{volume}:/v:ro", image, "test", "-f", f"/v/{marker}").returncode == 0


def migrate_copy(old: str, new: str, *, marker: str, allowed_service: str, image: str,
                 docker: Docker, labels: dict[str, str] | None = None) -> bool:
    """Copy once, preserving the source and refusing unrelated writers or populated targets."""
    if not exists(old, docker=docker):
        return False
    if exists(new, docker=docker):
        if has_marker(new, marker, image=image, docker=docker):
            return False
        if not is_empty(new, image=image, docker=docker):
            raise RuntimeError(f"Volume {new!r} holds data but was not migrated from {old!r} by the lab (no {marker}); refusing to overwrite it.")
    else:
        arguments = [argument for key, value in (labels or {}).items() for argument in ("--label", f"{key}={value}")]
        created = docker("volume", "create", *arguments, new)
        if created.returncode:
            raise RuntimeError(f"Could not create volume {new!r}: {created.stderr.strip()}")
    users = docker("ps", "-q", "--filter", f"volume={old}")
    if users.returncode:
        raise RuntimeError(f"Could not identify containers using volume {old!r}: {users.stderr.strip()}")
    active = users.stdout.split()
    if active:
        allowed = docker("ps", "-q", "--filter", f"volume={old}", "--filter", f"label=com.docker.compose.service={allowed_service}")
        if allowed.returncode or set(active) - set(allowed.stdout.split()):
            raise RuntimeError(f"Containers other than {allowed_service!r} may still use volume {old!r}; stop them first.")
        print(f"Stopping {allowed_service} to migrate volume {old} -> {new}...", flush=True)
        if docker("stop", *active).returncode:
            raise RuntimeError(f"Could not stop {allowed_service!r}.")
    print(f"Copying volume {old} -> {new} (old volume is kept)...", flush=True)
    copied = docker("run", "--rm", "-v", f"{old}:/from:ro", "-v", f"{new}:/to", image, "sh", "-ec", "cp -a /from/. /to/")
    if copied.returncode:
        raise RuntimeError(f"Copying {old!r} to {new!r} failed: {copied.stderr.strip()}")
    if listing(old, image=image, docker=docker) != listing(new, image=image, docker=docker):
        raise RuntimeError(f"Verification failed: {new!r} does not match {old!r}. Old volume untouched; do not proceed.")
    marked = docker("run", "--rm", "-v", f"{new}:/to", image, "touch", f"/to/{marker}")
    if marked.returncode:
        raise RuntimeError(f"Could not mark verified migration to {new!r}: {marked.stderr.strip()}")
    print(f"Volume {new} verified identical to {old}.", flush=True)
    return True
