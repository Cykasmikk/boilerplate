"""Knowledge base documents: upload, list, delete, search, ingestion jobs."""

from __future__ import annotations

import re
from uuid import UUID

from agentic_core.errors import NotFoundError, PayloadTooLargeError, UnprocessableError
from agentic_core.security import sha256_hex
from agentic_db.models import Document
from agentic_db.repositories.base import PageResult
from agentic_db.uow import UnitOfWork
from agentic_jobs.queue import INGEST_DOCUMENT
from agentic_rag.ingest import ingest_document
from agentic_rag.parsing import CONTENT_TYPES, detect_kind
from agentic_rag.retrieval import Embedder, hybrid_search
from agentic_runtime.retrieval import RetrievedChunk
from agentic_schemas.common import PageParams
from agentic_schemas.enums import DocumentStatus
from agentic_services.audit import record_audit
from agentic_services.auth.principal import Principal
from agentic_services.context import AppContext

_UNSAFE_FILENAME = re.compile(r"[^\w.\- ()]+")


def sanitize_filename(name: str) -> str:
    """Keep the base name only and drop anything that is not plainly printable."""
    base = name.replace("\\", "/").rsplit("/", 1)[-1]
    cleaned = _UNSAFE_FILENAME.sub("_", base).strip(" .")
    return cleaned[:255] or "document"


def embedder_for(ctx: AppContext) -> Embedder:
    return Embedder(ctx.models.route("embedding"), ctx.settings.embedding_dimensions)


async def enqueue_ingestion(ctx: AppContext, tenant_id: UUID, document_id: UUID) -> None:
    await ctx.jobs.enqueue(
        INGEST_DOCUMENT, {"tenant_id": str(tenant_id), "document_id": str(document_id)}
    )


async def run_ingestion(ctx: AppContext, tenant_id: UUID, document_id: UUID) -> int:
    """Job body: ingest one document. Called by the worker (and the seed script)."""
    return await ingest_document(
        ctx.database,
        tenant_id=tenant_id,
        document_id=document_id,
        embedder=embedder_for(ctx),
        cost_of=ctx.models.cost,
    )


class DocumentService:
    def __init__(self, ctx: AppContext, uow: UnitOfWork, principal: Principal) -> None:
        self._ctx = ctx
        self._uow = uow
        self._principal = principal

    async def upload(self, filename: str, data: bytes) -> tuple[Document, bool]:
        """Store a document and queue ingestion. Returns ``(document, created)``.

        Uploading identical bytes twice returns the existing document.
        """
        limit = self._ctx.settings.max_upload_bytes
        if len(data) > limit:
            raise PayloadTooLargeError(f"files are limited to {limit // (1024 * 1024)} MB")
        if not data:
            raise UnprocessableError("the file is empty")
        safe_name = sanitize_filename(filename)
        kind = detect_kind(safe_name, data)  # raises for unsupported content
        digest = sha256_hex(data)
        existing = await self._uow.documents.get_by_sha256(digest)
        if existing is not None:
            return existing, False

        document = await self._uow.documents.add(
            Document(
                filename=safe_name,
                title=safe_name,
                content_type=CONTENT_TYPES[kind],
                size_bytes=len(data),
                sha256=digest,
                status=DocumentStatus.PENDING,
                uploaded_by=self._principal.user_id,
                content=data,
            )
        )
        await record_audit(
            self._uow,
            self._principal,
            "document.uploaded",
            target_type="document",
            target_id=str(document.id),
            detail={"filename": safe_name, "size_bytes": len(data), "sha256": digest},
        )
        ctx, tenant_id, document_id = self._ctx, self._principal.tenant_id, document.id
        self._uow.on_commit(lambda: enqueue_ingestion(ctx, tenant_id, document_id))
        return document, True

    async def list_documents(
        self, params: PageParams, status: DocumentStatus | None
    ) -> PageResult[Document]:
        filters = [Document.status == status] if status else []
        return await self._uow.documents.paginate(params, *filters)

    async def get(self, document_id: UUID) -> Document:
        return await self._uow.documents.require(document_id)

    async def delete(self, document_id: UUID) -> None:
        document = await self._uow.documents.get(document_id)
        if document is None:
            raise NotFoundError(f"document {document_id} was not found")
        # Chunks and embeddings go now; the document row is soft deleted for audit.
        await self._uow.chunks.delete_for_document(document.id)
        await self._uow.documents.delete(document)
        await record_audit(
            self._uow,
            self._principal,
            "document.deleted",
            target_type="document",
            target_id=str(document_id),
            detail={"filename": document.filename},
        )

    async def reingest(self, document_id: UUID) -> Document:
        document = await self._uow.documents.require(document_id)
        document.status = DocumentStatus.PENDING
        document.error = None
        ctx, tenant_id = self._ctx, self._principal.tenant_id
        self._uow.on_commit(lambda: enqueue_ingestion(ctx, tenant_id, document_id))
        await self._uow.flush()
        await self._uow.session.refresh(document)
        return document

    async def search(self, query: str, limit: int) -> list[RetrievedChunk]:
        embedder = embedder_for(self._ctx)
        vectors, _usage = await embedder.embed([query])
        return await hybrid_search(
            self._uow.session,
            tenant_id=self._principal.tenant_id,
            query=query,
            embedding=vectors[0],
            model=embedder.model,
            limit=limit,
        )


class KnowledgeBaseNotes:
    """``NoteSink`` for the Research Assistant: notes become Markdown documents."""

    def __init__(self, ctx: AppContext, tenant_id: UUID, user_id: UUID | None) -> None:
        self._ctx = ctx
        self._tenant_id = tenant_id
        self._user_id = user_id

    async def save(self, title: str, content: str) -> str:
        data = f"# {title}\n\n{content}\n".encode()
        filename = sanitize_filename(f"note-{title}.md")
        ctx, tenant_id = self._ctx, self._tenant_id
        async with ctx.database.unit_of_work(tenant_id) as uow:
            digest = sha256_hex(data)
            existing = await uow.documents.get_by_sha256(digest)
            if existing is not None:
                return str(existing.id)
            document = await uow.documents.add(
                Document(
                    filename=filename,
                    title=title[:255],
                    content_type=CONTENT_TYPES["markdown"],
                    size_bytes=len(data),
                    sha256=digest,
                    status=DocumentStatus.PENDING,
                    uploaded_by=self._user_id,
                    content=data,
                )
            )
            document_id = document.id
            uow.on_commit(lambda: enqueue_ingestion(ctx, tenant_id, document_id))
        return str(document_id)
