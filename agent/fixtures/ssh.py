"""Tier A disposable SSH credentials for isolated SFTP/SSH fixtures."""

from __future__ import annotations

import subprocess
from pathlib import Path


def ensure_test_keypair(directory: Path, *, comment: str = "lab-sftp-test") -> tuple[str, Path]:
    directory.mkdir(parents=True, exist_ok=True)
    private = directory / "id_ed25519"
    public = directory / "id_ed25519.pub"
    if not private.exists():
        subprocess.run(["ssh-keygen", "-t", "ed25519", "-N", "", "-C", comment, "-f", str(private)],
                       check=True, capture_output=True)
    if not public.exists():
        derived = subprocess.run(["ssh-keygen", "-y", "-f", str(private)], check=True, capture_output=True, text=True)
        public.write_text(derived.stdout, encoding="utf-8")
    private.chmod(0o600)
    public.chmod(0o644)
    return private.read_text(encoding="utf-8"), directory
