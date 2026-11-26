"""Fail when tracked files contain invisible or direction control characters.

Bidirectional overrides make code read differently from how it runs ("Trojan
Source", CVE-2021-42574), and zero width or Unicode tag characters can hide
instructions from a reviewer while an AI tool still reads them (OWASP Secure
Coding with AI, section 12). Write such characters as escapes (``"\\u200b"``).

    uv run python scripts/check_unicode.py            # every tracked file
    uv run python scripts/check_unicode.py a.py b.md  # just these (pre-commit)
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

# Same ranges as agentic_core.text, kept separate so this runs without the workspace.
_RANGES = (
    (0x00AD, 0x00AD),
    (0x180E, 0x180E),
    (0x200B, 0x200F),
    (0x202A, 0x202E),
    (0x2060, 0x2064),
    (0x2066, 0x2069),
    (0xFE00, 0xFE0F),
    (0xFEFF, 0xFEFF),
    (0xE0000, 0xE007F),
    (0xE0100, 0xE01EF),
)
_SKIP_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".ico", ".pdf", ".docx", ".woff", ".woff2"}


def _invisible(char: str) -> bool:
    code = ord(char)
    return any(low <= code <= high for low, high in _RANGES)


def _tracked() -> list[str]:
    out = subprocess.run(["git", "ls-files", "-z"], check=True, capture_output=True)
    return [name for name in out.stdout.decode().split("\0") if name]


def main(argv: list[str]) -> int:
    problems: list[str] = []
    for name in argv or _tracked():
        path = Path(name)
        if path.suffix.lower() in _SKIP_SUFFIXES or not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue  # binary
        for number, line in enumerate(text.splitlines(), start=1):
            found = sorted({f"U+{ord(c):04X}" for c in line if _invisible(c)})
            if found:
                problems.append(f"{name}:{number}: {', '.join(found)}")
    for problem in problems:
        print(f"invisible character: {problem}", file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
