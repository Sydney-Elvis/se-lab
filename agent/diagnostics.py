"""Tier A diagnostic capture and secret redaction; consumers supply their secret names and commands."""

from __future__ import annotations

import re
import subprocess
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path

_SENSITIVE_NAME = re.compile(r"PASSWORD|TOKEN|SECRET|API_KEY|PRIVATE_KEY", re.IGNORECASE)


def redact(text: str, values: Mapping[str, str], *, secret_names: Iterable[str] = (), configured: bool = False) -> str:
    explicit = set(secret_names)
    secrets = {value for name, value in values.items() if value and
               (name in explicit or (configured and len(value) >= 6 and _SENSITIVE_NAME.search(name)))}
    if not secrets:
        return text
    pattern = "|".join(re.escape(value) for value in sorted(secrets, key=len, reverse=True))
    return re.sub(pattern, "[REDACTED]", text)


def capture_compose(directory: Path, run_compose: Callable[..., subprocess.CompletedProcess[str]], *,
                    scrub: Callable[[str], str]) -> dict[str, str]:
    directory.mkdir(parents=True, exist_ok=True)
    files = {}
    for name, filename, arguments in (
        ("compose_ps", "compose-ps.json", ("ps", "--all", "--format", "json")),
        ("compose_config", "compose-config.yaml", ("config", "--no-interpolate")),
        ("compose_logs", "compose-logs.txt", ("logs", "--no-color")),
    ):
        result = run_compose(*arguments)
        output = (result.stdout or "") + ((result.stderr or "") if name == "compose_logs" else "")
        (directory / filename).write_text(scrub(output), encoding="utf-8")
        files[name] = filename
    return files
