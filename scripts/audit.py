"""`just audit`: dependency vulnerability audit for Python and JavaScript."""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

from _common import run


def main() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        requirements = Path(tmp) / "requirements.txt"
        run(
            [
                "uv", "export", "--all-packages", "--no-dev", "--no-emit-workspace",
                "--format", "requirements-txt", "--output-file", str(requirements), "--quiet",
            ]
        )  # fmt: skip
        python = run(
            ["uv", "run", "pip-audit", "--requirement", str(requirements), "--disable-pip"],
            check=False,
        )
    javascript = run(["pnpm", "audit", "--prod"], check=False)
    sys.exit(1 if python or javascript else 0)


if __name__ == "__main__":
    main()
