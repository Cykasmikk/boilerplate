"""Embedding and hybrid retrieval on Postgres.

Search runs two rankings in one statement and fuses them with reciprocal rank
fusion (RRF):

* **vector**: cosine distance on pgvector, served by the HNSW index;
* **text**: Postgres full text search on the generated ``tsv`` column.

RRF needs no score normalisation, which makes it robust across embedding
models: ``score = sum(1 / (k + rank))`` over the rankings a chunk appears in.
"""

from __future__ import annotations

from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from agentic_core.errors import ConfigurationError
from agentic_db.uow import Database
from agentic_runtime.llm.route import ModelRoute
from agentic_runtime.llm.types import Usage
from agentic_runtime.retrieval import RetrievedChunk

RRF_K = 60
_CANDIDATES = 40
_BATCH = 64

_HYBRID_SQL = text(
    """
WITH query AS (
    -- OR the query terms: a natural language question rarely contains only
    -- words that all appear in one passage.
    SELECT to_tsquery(
        'english',
        replace(plainto_tsquery('english', :query)::text, '&', '|')
    ) AS tsq
),
vector_hits AS (
    SELECT e.chunk_id AS id,
           row_number() OVER (ORDER BY e.embedding <=> CAST(:embedding AS vector)) AS rank
    FROM embeddings e
    JOIN chunks c ON c.id = e.chunk_id
    JOIN documents d ON d.id = c.document_id
    WHERE e.tenant_id = :tenant_id
      AND e.model = :model
      AND d.deleted_at IS NULL
      AND d.status = 'ready'
    ORDER BY e.embedding <=> CAST(:embedding AS vector)
    LIMIT :candidates
),
text_hits AS (
    SELECT c.id,
           row_number() OVER (ORDER BY ts_rank_cd(c.tsv, query.tsq) DESC, c.id) AS rank
    FROM chunks c
    JOIN documents d ON d.id = c.document_id
    CROSS JOIN query
    WHERE c.tenant_id = :tenant_id
      AND c.tsv @@ query.tsq
      AND d.deleted_at IS NULL
      AND d.status = 'ready'
    ORDER BY ts_rank_cd(c.tsv, query.tsq) DESC, c.id
    LIMIT :candidates
),
fused AS (
    SELECT id,
           sum(1.0 / (:rrf_k + rank)) AS score,
           max(vector_rank) AS vector_rank,
           max(text_rank) AS text_rank
    FROM (
        SELECT id, rank, rank AS vector_rank, NULL::bigint AS text_rank FROM vector_hits
        UNION ALL
        SELECT id, rank, NULL::bigint AS vector_rank, rank AS text_rank FROM text_hits
    ) ranked
    GROUP BY id
)
SELECT c.id AS chunk_id, c.document_id, d.title, c.content,
       fused.score, fused.vector_rank, fused.text_rank
FROM fused
JOIN chunks c ON c.id = fused.id
JOIN documents d ON d.id = c.document_id
ORDER BY fused.score DESC, c.id
LIMIT :limit
"""
)


def vector_literal(vector: Sequence[float]) -> str:
    return "[" + ",".join(f"{value:.8f}" for value in vector) + "]"


class Embedder:
    """Embeds text with the ``embedding`` model route and checks the vector size."""

    def __init__(self, route: ModelRoute, dimensions: int) -> None:
        self._route = route
        self.dimensions = dimensions
        self.model = route.primary.model
        self.provider = route.primary.provider.name

    async def embed(self, texts: Sequence[str]) -> tuple[list[list[float]], Usage]:
        vectors: list[list[float]] = []
        usage = Usage()
        for start in range(0, len(texts), _BATCH):
            response = await self._route.embed(
                texts[start : start + _BATCH], dimensions=self.dimensions
            )
            for vector in response.vectors:
                if len(vector) != self.dimensions:
                    raise ConfigurationError(
                        f"embedding model {response.model!r} returned {len(vector)} dimensions "
                        f"but the database column has {self.dimensions}; set LLM_MODEL_EMBEDDING "
                        "to a model with a matching size (see docs/guides/extending.md)"
                    )
            vectors += response.vectors
            usage = usage + response.usage
        return vectors, usage


async def hybrid_search(
    session: AsyncSession,
    *,
    tenant_id: UUID,
    query: str,
    embedding: Sequence[float],
    model: str,
    limit: int = 5,
) -> list[RetrievedChunk]:
    # A larger candidate list keeps recall up when the tenant filter discards
    # neighbours found by the HNSW scan.
    await session.execute(text(f"SET LOCAL hnsw.ef_search = {max(_CANDIDATES * 2, 100)}"))
    rows = await session.execute(
        _HYBRID_SQL,
        {
            "query": query,
            "embedding": vector_literal(embedding),
            "tenant_id": tenant_id,
            "model": model,
            "candidates": _CANDIDATES,
            "rrf_k": RRF_K,
            "limit": limit,
        },
    )
    return [
        RetrievedChunk(
            chunk_id=row.chunk_id,
            document_id=row.document_id,
            title=row.title,
            content=row.content,
            score=float(row.score),
            vector_rank=row.vector_rank,
            text_rank=row.text_rank,
        )
        for row in rows
    ]


class PgRetriever:
    """Tenant scoped :class:`agentic_runtime.retrieval.Retriever` on Postgres."""

    def __init__(self, database: Database, tenant_id: UUID, embedder: Embedder) -> None:
        self._database = database
        self._tenant_id = tenant_id
        self._embedder = embedder

    async def search(self, query: str, *, limit: int = 5) -> list[RetrievedChunk]:
        vectors, _usage = await self._embedder.embed([query])
        async with self._database.unit_of_work(self._tenant_id) as uow:
            return await hybrid_search(
                uow.session,
                tenant_id=self._tenant_id,
                query=query,
                embedding=vectors[0],
                model=self._embedder.model,
                limit=limit,
            )
