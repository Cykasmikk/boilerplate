"""Autogenerate an Alembic migration. Usage: just migration name="add widgets"."""

from __future__ import annotations

import sys

from _common import run


def main() -> None:
    if len(sys.argv) < 2 or not sys.argv[1].strip():
        sys.exit('usage: just migration name="describe the change"')
    # Accept both `just migration "add x"` and `just migration name="add x"`.
    message = sys.argv[1].removeprefix("name=").strip()
    run(
        [
            "uv",
            "run",
            "alembic",
            "-c",
            "packages/py/db/alembic.ini",
            "revision",
            "--autogenerate",
            "-m",
            message,
        ]
    )
    run(["uv", "run", "ruff", "format", "packages/py/db/src/agentic_db/migrations/versions"])


if __name__ == "__main__":
    main()
