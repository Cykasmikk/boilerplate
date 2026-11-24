"""Audit trail for administrative and security relevant actions."""

from __future__ import annotations

from typing import Any

import structlog

from agentic_db.models import AuditLog
from agentic_db.uow import UnitOfWork
from agentic_services.auth.principal import Principal


async def record_audit(
    uow: UnitOfWork,
    principal: Principal,
    action: str,
    *,
    target_type: str,
    target_id: str | None = None,
    detail: dict[str, Any] | None = None,
) -> AuditLog:
    """Append an audit row in the caller's transaction.

    Writing in the same transaction means an action and its audit record commit
    or roll back together. Never put secrets in ``detail``.
    """
    request_id = structlog.contextvars.get_contextvars().get("request_id")
    return await uow.audit_logs.add(
        AuditLog(
            actor_id=principal.user_id,
            actor_label=principal.label,
            action=action,
            target_type=target_type,
            target_id=target_id,
            detail=detail or {},
            request_id=str(request_id) if request_id else None,
        )
    )
