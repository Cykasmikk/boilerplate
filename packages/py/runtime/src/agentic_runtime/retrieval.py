"""Retrieval contract used by the ``retrieve`` tool.

The runtime only knows this protocol. ``agentic_rag`` implements it on
Postgres (pgvector + full text); :class:`InMemoryRetriever` implements it for
unit tests and evals so they need no database.
"""

from __future__ import annotations

from collections.abc import Hashable, Sequence
from typing import Protocol, runtime_checkable
from uuid import UUID, uuid5

from pydantic import BaseModel

from agentic_runtime.llm.fake import content_words, hash_embedding

_NAMESPACE = UUID("6f1c2a0e-5b7d-4c3a-9e21-0a4b8c7d6e5f")


class RetrievedChunk(BaseModel):
    chunk_id: UUID
    document_id: UUID
    title: str
    content: str
    score: float
    vector_rank: int | None = None
    text_rank: int | None = None


@runtime_checkable
class Retriever(Protocol):
    async def search(self, query: str, *, limit: int = 5) -> list[RetrievedChunk]: ...


def reciprocal_rank_fusion[K: Hashable](
    rankings: Sequence[Sequence[K]], *, k: int = 60
) -> dict[K, float]:
    """Fuse ranked lists: ``score(d) = sum(1 / (k + rank_i(d)))``."""
    scores: dict[K, float] = {}
    for ranking in rankings:
        for rank, key in enumerate(ranking, start=1):
            scores[key] = scores.get(key, 0.0) + 1.0 / (k + rank)
    return scores


class InMemoryRetriever:
    """Hybrid (hashed vector + keyword) search over an in memory corpus."""

    def __init__(self, documents: Sequence[tuple[str, str]], *, dimensions: int = 256) -> None:
        self._dimensions = dimensions
        self._chunks = [
            RetrievedChunk(
                chunk_id=uuid5(_NAMESPACE, f"chunk:{title}:{index}"),
                document_id=uuid5(_NAMESPACE, f"doc:{title}"),
                title=title,
                content=content,
                score=0.0,
            )
            for index, (title, content) in enumerate(documents)
        ]
        self._vectors = [hash_embedding(chunk.content, dimensions) for chunk in self._chunks]

    async def search(self, query: str, *, limit: int = 5) -> list[RetrievedChunk]:
        query_vector = hash_embedding(query, self._dimensions)
        query_words = set(content_words(query))
        similarity = [
            sum(a * b for a, b in zip(query_vector, vector, strict=True))
            for vector in self._vectors
        ]
        overlap = [len(query_words & set(content_words(chunk.content))) for chunk in self._chunks]
        indexes = range(len(self._chunks))
        by_vector = [i for i in sorted(indexes, key=lambda i: -similarity[i]) if similarity[i] > 0]
        by_text = [i for i in sorted(indexes, key=lambda i: -overlap[i]) if overlap[i] > 0]
        fused = reciprocal_rank_fusion([by_vector, by_text])
        ranked = sorted(fused, key=lambda i: -fused[i])[:limit]
        return [
            self._chunks[i].model_copy(
                update={
                    "score": fused[i],
                    "vector_rank": by_vector.index(i) + 1 if i in by_vector else None,
                    "text_rank": by_text.index(i) + 1 if i in by_text else None,
                }
            )
            for i in ranked
        ]
