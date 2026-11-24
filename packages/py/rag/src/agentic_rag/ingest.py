"""Document ingestion: parse, chunk, embed, store. Runs in the worker."""

from __future__ import annotations

from collections.abc import Callable
from decimal import Decimal
from uuid import UUID

from agentic_core.errors import AppError
from agentic_core.logging import get_logger
from agentic_db.models import Chunk, Embedding, UsageEvent
from agentic_db.uow import Database
from agentic_rag.chunking import chunker_for
from agentic_rag.parsing import detect_kind, parse_document
from agentic_rag.retrieval import Embedder
from agentic_runtime.llm.types import Usage
from agentic_schemas.enums import DocumentStatus, UsageKind

log = get_logger(__name__)


async def ingest_document(
    database: Database,
    *,
    tenant_id: UUID,
    document_id: UUID,
    embedder: Embedder,
    cost_of: Callable[[str, Usage], float] | None = None,
) -> int:
    """Ingest one document. Idempotent: re running replaces its chunks.

    Returns the number of chunks. On failure the document is marked ``failed``
    with a message that is safe to show to the user, and the error is re raised
    for the job runner to log.
    """
    async with database.unit_of_work(tenant_id) as uow:
        document = await uow.documents.get(document_id)
        if document is None:
            log.warning("ingest_document_missing", document_id=str(document_id))
            return 0
        document.status = DocumentStatus.PROCESSING
        document.error = None
        filename, uploaded_by = document.filename, document.uploaded_by
        data = await uow.documents.read_content(document_id) or b""

    try:
        parsed = parse_document(detect_kind(filename, data), data)
        chunks = chunker_for(parsed.kind).split(parsed.text)
        vectors, usage = await embedder.embed([chunk.content for chunk in chunks])
    except Exception as exc:
        message = (
            exc.detail if isinstance(exc, AppError) else "The document could not be processed."
        )
        async with database.unit_of_work(tenant_id) as uow:
            failed = await uow.documents.get(document_id)
            if failed is not None:
                failed.status = DocumentStatus.FAILED
                failed.error = message
        raise

    async with database.unit_of_work(tenant_id) as uow:
        document = await uow.documents.require(document_id)
        await uow.chunks.delete_for_document(document_id)
        for chunk, vector in zip(chunks, vectors, strict=True):
            row = await uow.chunks.add(
                Chunk(
                    document_id=document_id,
                    index=chunk.index,
                    content=chunk.content,
                    token_count=chunk.token_count,
                    meta=chunk.metadata,
                )
            )
            await uow.embeddings.add(
                Embedding(chunk_id=row.id, model=embedder.model, embedding=vector)
            )
        cost = cost_of(embedder.model, usage) if cost_of else 0.0
        document.status = DocumentStatus.READY
        document.chunk_count = len(chunks)
        if parsed.title and document.title == document.filename:
            document.title = parsed.title[:255]
        await uow.usage_events.add(
            UsageEvent(
                user_id=uploaded_by,
                kind=UsageKind.EMBEDDING,
                provider=embedder.provider,
                model=embedder.model,
                input_tokens=usage.input_tokens,
                output_tokens=0,
                cost_usd=Decimal(str(round(cost, 8))),
            )
        )
    log.info("document_ingested", document_id=str(document_id), chunks=len(chunks))
    return len(chunks)
