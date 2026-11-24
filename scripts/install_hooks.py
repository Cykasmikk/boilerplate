"""Install pre-commit hooks when the checkout is a git repository."""

from __future__ import annotations

from _common import ROOT, run


def main() -> None:
    if not (ROOT / ".git").exists():
        print("not a git repository, skipping git hook installation")
        return
    hooks = ["--hook-type", "pre-commit", "--hook-type", "commit-msg"]
    run(["uv", "run", "pre-commit", "install", *hooks])


if __name__ == "__main__":
    main()
