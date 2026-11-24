"""Remove build output and caches. Leaves .env, .venv and node_modules alone
unless --all is passed."""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

from _common import ROOT

CACHE_DIRS = {
    ".mypy_cache",
    ".ruff_cache",
    ".pytest_cache",
    ".import_linter_cache",
    ".turbo",
    "__pycache__",
    "htmlcov",
    "playwright-report",
    "test-results",
}
TOP_LEVEL = ["reports", "coverage.xml", ".coverage", "apps/web/dist"]
HEAVY = [".venv", "node_modules"]
SKIP = {".git", ".venv", "node_modules"}


def remove(target: Path) -> None:
    if target.is_dir():
        shutil.rmtree(target, ignore_errors=True)
    elif target.exists():
        target.unlink()
    print(f"removed {target.relative_to(ROOT)}")


def main() -> None:
    everything = "--all" in sys.argv
    for current, dirs, _files in ROOT.walk():
        dirs[:] = [d for d in dirs if d not in SKIP]
        for name in list(dirs):
            if name in CACHE_DIRS:
                remove(current / name)
                dirs.remove(name)
    for rel in TOP_LEVEL:
        if (ROOT / rel).exists():
            remove(ROOT / rel)
    if everything:
        for rel in HEAVY:
            for found in [ROOT / rel, *ROOT.glob(f"*/*/{rel}"), *ROOT.glob(f"*/*/*/{rel}")]:
                if found.exists():
                    remove(found)


if __name__ == "__main__":
    main()
