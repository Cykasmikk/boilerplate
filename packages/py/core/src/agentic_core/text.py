"""Text hygiene shared by ingestion and the guardrails."""

from __future__ import annotations

import re

#: Characters that render as nothing but still reach the model, the classic way
#: to smuggle instructions past a human reviewer: zero width and joiner
#: characters, bidirectional overrides, variation selectors and the Unicode tag
#: block (OWASP LLM01:2026 mitigation 5, Secure Coding with AI section 12).
_INVISIBLE = re.compile(
    "[\u00ad\u180e\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u2069"
    "\ufe00-\ufe0f\ufeff\U000e0000-\U000e007f\U000e0100-\U000e01ef]"
)


def strip_invisible(text: str) -> tuple[str, int]:
    """Remove invisible and direction control characters; return the count removed."""
    return _INVISIBLE.subn("", text)
