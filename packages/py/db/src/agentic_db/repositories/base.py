"""Generic repositories.

:class:`TenantRepository` is where tenant isolation is enforced: every read is
filtered by ``tenant_id`` and every write is stamped with it, so application
code cannot reach another tenant's rows even with a valid primary key.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, ClassVar
from uuid import UUID

from sqlalchemy import ColumnExpressionArgument, Select, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from agentic_core.clock import utcnow
from agentic_core.errors import BadRequestError, NotFoundError
from agentic_db.base import Entity, TenantEntity
from agentic_schemas.common import PageParams, decode_cursor, encode_cursor


@dataclass(frozen=True, slots=True)
class PageResult[M]:
    items: list[M]
    next_cursor: str | None


class Repository[M: Entity]:
    model: ClassVar[type[Any]]

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    @property
    def _model(self) -> type[M]:
        return self.model

    def _select(self) -> Select[M]:
        stmt = select(self._model)
        if hasattr(self._model, "deleted_at"):
            stmt = stmt.where(self._model.deleted_at.is_(None))  # type: ignore[attr-defined]
        return stmt

    async def get(self, entity_id: UUID) -> M | None:
        result = await self.session.scalars(self._select().where(self._model.id == entity_id))
        return result.one_or_none()

    async def require(self, entity_id: UUID) -> M:
        entity = await self.get(entity_id)
        if entity is None:
            raise NotFoundError(f"{self._model.__name__} {entity_id} was not found")
        return entity

    async def one_or_none(self, *where: ColumnExpressionArgument[bool]) -> M | None:
        result = await self.session.scalars(self._select().where(*where).limit(1))
        return result.one_or_none()

    async def list(
        self,
        *where: ColumnExpressionArgument[bool],
        order_by: Sequence[ColumnExpressionArgument[Any]] | None = None,
        limit: int | None = None,
    ) -> list[M]:
        stmt = self._select().where(*where).order_by(*(order_by or [self._model.id]))
        if limit is not None:
            stmt = stmt.limit(limit)
        return list(await self.session.scalars(stmt))

    async def count(self, *where: ColumnExpressionArgument[bool]) -> int:
        stmt = select(func.count()).select_from(self._select().where(*where).subquery())
        return int(await self.session.scalar(stmt) or 0)

    async def paginate(
        self, params: PageParams, *where: ColumnExpressionArgument[bool]
    ) -> PageResult[M]:
        """Keyset pagination on the UUIDv7 primary key (creation order)."""
        descending = params.order == "desc"
        stmt = self._select().where(*where)
        if params.cursor:
            try:
                last_id = UUID(str(decode_cursor(params.cursor)["id"]))
            except (ValueError, KeyError) as exc:
                raise BadRequestError("invalid pagination cursor") from exc
            stmt = stmt.where(self._model.id < last_id if descending else self._model.id > last_id)
        ordering = self._model.id.desc() if descending else self._model.id.asc()
        rows = list(await self.session.scalars(stmt.order_by(ordering).limit(params.limit + 1)))
        items = rows[: params.limit]
        has_more = len(rows) > params.limit
        cursor = encode_cursor({"id": str(items[-1].id)}) if has_more and items else None
        return PageResult(items=items, next_cursor=cursor)

    async def add(self, entity: M) -> M:
        self.session.add(entity)
        await self.session.flush()
        return entity

    async def delete(self, entity: M) -> None:
        """Soft delete when the model supports it, otherwise remove the row."""
        if hasattr(entity, "deleted_at"):
            entity.deleted_at = utcnow()
        else:
            await self.session.delete(entity)
        await self.session.flush()


class TenantRepository[M: TenantEntity](Repository[M]):
    def __init__(self, session: AsyncSession, tenant_id: UUID) -> None:
        super().__init__(session)
        self.tenant_id = tenant_id

    def _select(self) -> Select[M]:
        return super()._select().where(self._model.tenant_id == self.tenant_id)

    async def add(self, entity: M) -> M:
        entity.tenant_id = self.tenant_id
        return await super().add(entity)
