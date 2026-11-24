"""Documents, chunks and embeddings for retrieval augmented generation."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from pgvector.sqlalchemy import Vector
from sqlalchemy import Computed, ForeignKey, Index, LargeBinary, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import TSVECTOR
from sqlalchemy.orm import Mapped, deferred, mapped_column

from agentic_db.base import (
    CreatedAtMixin,
    SoftDeleteMixin,
    TenantEntity,
    TimestampMixin,
)
from agentic_schemas.enums import DocumentStatus

#: Size of the pgvector column. Must equal ``EMBEDDING_DIMENSIONS`` (checked at
#: startup). Changing it requires a migration; see docs/guides/extending.md.
EMBEDDING_DIMENSIONS = 1024


class Document(TimestampMixin, SoftDeleteMixin, TenantEntity):
    __tablename__ = "documents"
    __table_args__ = (Index("ix_documents_tenant_sha256", "tenant_id", "sha256"),)

    filename: Mapped[str] = mapped_column(String(255))
    title: Mapped[str] = mapped_column(String(255))
    content_type: Mapped[str] = mapped_column(String(100))
    size_bytes: Mapped[int]
    sha256: Mapped[str] = mapped_column(String(64))
    status: Mapped[DocumentStatus] = mapped_column(default=DocumentStatus.PENDING)
    error: Mapped[str | None] = mapped_column(Text, default=None)
    chunk_count: Mapped[int] = mapped_column(default=0)
    uploaded_by: Mapped[UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), default=None
    )
    #: Original bytes. Deferred so listing documents never loads file content.
    content: Mapped[bytes] = deferred(mapped_column(LargeBinary))


class Chunk(CreatedAtMixin, TenantEntity):
    __tablename__ = "chunks"
    __table_args__ = (
        UniqueConstraint("document_id", "index"),
        Index("ix_chunks_tsv", "tsv", postgresql_using="gin"),
    )

    document_id: Mapped[UUID] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"))
    index: Mapped[int]
    content: Mapped[str] = mapped_column(Text)
    token_count: Mapped[int] = mapped_column(default=0)
    meta: Mapped[dict[str, Any]] = mapped_column(default=dict)
    #: Generated full text search vector, kept in sync by Postgres.
    tsv: Mapped[Any] = mapped_column(
        TSVECTOR, Computed("to_tsvector('english', content)", persisted=True)
    )


class Embedding(CreatedAtMixin, TenantEntity):
    __tablename__ = "embeddings"
    __table_args__ = (
        UniqueConstraint("chunk_id", "model"),
        Index(
            "ix_embeddings_hnsw",
            "embedding",
            postgresql_using="hnsw",
            postgresql_with={"m": 16, "ef_construction": 64},
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
    )

    chunk_id: Mapped[UUID] = mapped_column(ForeignKey("chunks.id", ondelete="CASCADE"))
    model: Mapped[str] = mapped_column(String(200))
    embedding: Mapped[list[float]] = mapped_column(Vector(EMBEDDING_DIMENSIONS))
