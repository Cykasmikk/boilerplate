"""Helpers shared by the developer scripts. Standard library only."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def load_dotenv(path: Path | None = None) -> dict[str, str]:
    """Parse KEY=VALUE lines from .env without overriding the real environment."""
    values: dict[str, str] = {}
    env_file = path or ROOT / ".env"
    if not env_file.exists():
        return values
    for raw in env_file.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        values[key.strip()] = value.strip()
    return values


def env_with_dotenv() -> dict[str, str]:
    merged = {**load_dotenv(), **os.environ}
    return merged


def which(name: str) -> str:
    found = shutil.which(name)
    if found is None:
        sys.exit(f"error: required tool '{name}' was not found on PATH")
    return found


def run(cmd: list[str], *, env: dict[str, str] | None = None, check: bool = True) -> int:
    """Run a command from the repo root, echoing it first."""
    print(f"$ {' '.join(cmd)}", flush=True)
    resolved = [which(cmd[0]), *cmd[1:]]
    completed = subprocess.run(resolved, cwd=ROOT, env=env, check=False)
    if check and completed.returncode != 0:
        sys.exit(completed.returncode)
    return completed.returncode
