"""Create .env from .env.example on first setup. Never overwrites an existing .env."""

from __future__ import annotations

import shutil

from _common import ROOT


def main() -> None:
    target = ROOT / ".env"
    if target.exists():
        print(".env already exists, leaving it untouched")
        return
    shutil.copyfile(ROOT / ".env.example", target)
    print("created .env from .env.example")


if __name__ == "__main__":
    main()
