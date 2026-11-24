"""Chunking strategies.

A :class:`Chunker` turns document text into retrievable passages. Two
strategies ship; add another by implementing the protocol and returning it
from :func:`chunker_for`.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Protocol

from agentic_rag.parsing import DocumentKind
from agentic_runtime.llm.base import estimate_tokens

_HEADING = re.compile(r"^(#{1,6})\s+(.*)$")
_SEPARATORS = ("\n\n", "\n", ". ", "? ", "! ", "; ", ", ", " ")


@dataclass(frozen=True, slots=True)
class TextChunk:
    index: int
    content: str
    token_count: int
    metadata: dict[str, object] = field(default_factory=dict)


class Chunker(Protocol):
    def split(self, text: str) -> list[TextChunk]: ...


class RecursiveChunker:
    """Split on the largest natural boundary that keeps chunks under ``max_chars``.

    Tries paragraphs, then lines, sentences and words, and overlaps adjacent
    chunks so a fact that straddles a boundary is still retrievable.
    """

    def __init__(self, *, max_chars: int = 1200, overlap: int = 150) -> None:
        if overlap >= max_chars:
            raise ValueError("overlap must be smaller than max_chars")
        self.max_chars = max_chars
        self.overlap = overlap

    def split(self, text: str) -> list[TextChunk]:
        return _number(self._pieces(text.strip()))

    def _pieces(self, text: str) -> list[str]:
        if not text:
            return []
        merged: list[str] = []
        current = ""
        for part in self._atoms(text, 0):
            if current and len(current) + len(part) > self.max_chars:
                merged.append(current.strip())
                tail = current[-self.overlap :] if self.overlap else ""
                # Start the overlap at a word boundary.
                current = tail[tail.find(" ") + 1 :] if " " in tail else tail
            current += part
        if current.strip():
            merged.append(current.strip())
        return merged

    def _atoms(self, text: str, level: int) -> list[str]:
        """Break ``text`` into parts no longer than ``max_chars`` each."""
        if len(text) <= self.max_chars:
            return [text]
        if level >= len(_SEPARATORS):
            return [text[i : i + self.max_chars] for i in range(0, len(text), self.max_chars)]
        separator = _SEPARATORS[level]
        parts = text.split(separator)
        atoms: list[str] = []
        for position, part in enumerate(parts):
            piece = part + (separator if position < len(parts) - 1 else "")
            atoms += self._atoms(piece, level + 1) if len(piece) > self.max_chars else [piece]
        return atoms


class MarkdownChunker:
    """Split at headings first and keep the heading path with every chunk.

    The path ("Handbook > Leave > Carry over") is prepended to the chunk text so
    both the embedding and full text search see the section context.
    """

    def __init__(self, *, max_chars: int = 1200, overlap: int = 150) -> None:
        self._inner = RecursiveChunker(max_chars=max_chars, overlap=overlap)

    def split(self, text: str) -> list[TextChunk]:
        sections: list[tuple[list[str], list[str]]] = []
        path: list[str] = []
        body: list[str] = []
        in_fence = False
        for line in text.splitlines():
            if line.lstrip().startswith("```"):
                in_fence = not in_fence
            match = None if in_fence else _HEADING.match(line)
            if match:
                if "".join(body).strip():
                    sections.append((list(path), body))
                level = len(match.group(1))
                path = [*path[: level - 1], match.group(2).strip()]
                body = []
            else:
                body.append(line + "\n")
        if "".join(body).strip():
            sections.append((list(path), body))

        chunks: list[tuple[str, dict[str, object]]] = []
        for headings, lines in sections:
            prefix = " > ".join(headings)
            for piece in self._inner._pieces("".join(lines).strip()):
                content = f"{prefix}\n\n{piece}" if prefix else piece
                chunks.append((content, {"headings": headings} if headings else {}))
        return [
            TextChunk(index=i, content=content, token_count=estimate_tokens(content), metadata=meta)
            for i, (content, meta) in enumerate(chunks)
        ]


def _number(pieces: list[str]) -> list[TextChunk]:
    return [
        TextChunk(index=i, content=piece, token_count=estimate_tokens(piece))
        for i, piece in enumerate(pieces)
    ]


def chunker_for(kind: DocumentKind, *, max_chars: int = 1200, overlap: int = 150) -> Chunker:
    if kind == "markdown":
        return MarkdownChunker(max_chars=max_chars, overlap=overlap)
    return RecursiveChunker(max_chars=max_chars, overlap=overlap)
