"""Knowledge base documents and usage reporting."""

from __future__ import annotations

from datetime import date
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response, UploadFile

from agentic_api.deps import Ctx, Documents, Page, Uow, require_permission
from agentic_api.errors import PROBLEM_RESPONSES
from agentic_api.routers.conversations import page_of
from agentic_core.errors import PayloadTooLargeError
from agentic_schemas import api
from agentic_schemas.common import Page as PageOf
from agentic_schemas.enums import DocumentStatus
from agentic_services.usage import UsageService

router = APIRouter(responses=PROBLEM_RESPONSES)

_READ_CHUNK = 256 * 1024


@router.get(
    "/documents",
    response_model=PageOf[api.DocumentOut],
    tags=["documents"],
    dependencies=[Depends(require_permission("documents:read"))],
)
async def list_documents(
    documents: Documents,
    page: Page,
    status: Annotated[DocumentStatus | None, Query(description="Filter by status")] = None,
) -> PageOf[api.DocumentOut]:
    return page_of(await documents.list_documents(page, status), api.DocumentOut)


@router.post(
    "/documents",
    response_model=api.DocumentOut,
    status_code=202,
    tags=["documents"],
    dependencies=[Depends(require_permission("documents:write"))],
)
async def upload_document(
    file: UploadFile, documents: Documents, ctx: Ctx, response: Response
) -> api.DocumentOut:
    """Upload a PDF, DOCX, Markdown, HTML or text file. Ingestion runs in the worker;
    poll the document until its status is `ready`."""
    limit = ctx.settings.max_upload_bytes
    data = bytearray()
    while chunk := await file.read(_READ_CHUNK):
        data += chunk
        if len(data) > limit:
            raise PayloadTooLargeError(f"files are limited to {limit // (1024 * 1024)} MB")
    document, created = await documents.upload(file.filename or "document", bytes(data))
    if not created:
        response.status_code = 200
    return api.DocumentOut.model_validate(document)


@router.get(
    "/documents/{document_id}",
    response_model=api.DocumentOut,
    tags=["documents"],
    dependencies=[Depends(require_permission("documents:read"))],
)
async def get_document(document_id: UUID, documents: Documents) -> api.DocumentOut:
    return api.DocumentOut.model_validate(await documents.get(document_id))


@router.delete(
    "/documents/{document_id}",
    status_code=204,
    tags=["documents"],
    dependencies=[Depends(require_permission("documents:write"))],
)
async def delete_document(document_id: UUID, documents: Documents) -> None:
    await documents.delete(document_id)


@router.post(
    "/documents/{document_id}/reingest",
    response_model=api.DocumentOut,
    status_code=202,
    tags=["documents"],
    dependencies=[Depends(require_permission("documents:write"))],
)
async def reingest_document(document_id: UUID, documents: Documents) -> api.DocumentOut:
    """Parse, chunk and embed the document again (for example after changing the embedding model)."""
    return api.DocumentOut.model_validate(await documents.reingest(document_id))


@router.post(
    "/documents/search",
    response_model=list[api.SearchHit],
    tags=["documents"],
    dependencies=[Depends(require_permission("documents:read"))],
)
async def search_documents(body: api.SearchRequest, documents: Documents) -> list[api.SearchHit]:
    """Hybrid search (vector + full text, fused with reciprocal rank fusion)."""
    return [
        api.SearchHit(
            chunk_id=hit.chunk_id,
            document_id=hit.document_id,
            document_title=hit.title,
            content=hit.content,
            score=hit.score,
            vector_rank=hit.vector_rank,
            text_rank=hit.text_rank,
        )
        for hit in await documents.search(body.query, body.limit)
    ]


@router.get(
    "/usage",
    response_model=api.UsageSummary,
    tags=["usage"],
    dependencies=[Depends(require_permission("usage:read"))],
)
async def get_usage(
    uow: Uow,
    start: Annotated[date | None, Query(description="First day (inclusive)")] = None,
    end: Annotated[date | None, Query(description="Last day (inclusive)")] = None,
) -> api.UsageSummary:
    """Tokens and estimated cost for the tenant: totals, per day, per model, per user."""
    return await UsageService(uow).summary(start, end)
