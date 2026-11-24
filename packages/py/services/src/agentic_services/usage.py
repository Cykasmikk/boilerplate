"""Token and cost reporting per tenant, per user, per model and per day."""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from typing import Any

from agentic_core.errors import BadRequestError
from agentic_db.models import User
from agentic_db.uow import UnitOfWork
from agentic_schemas.api import UsageBucket, UsageSummary

MAX_RANGE_DAYS = 366


def _bucket(key: str, label: str, row: Any) -> UsageBucket:
    return UsageBucket(
        key=key,
        label=label,
        requests=int(row.requests),
        input_tokens=int(row.input_tokens),
        output_tokens=int(row.output_tokens),
        cost_usd=float(row.cost_usd),
    )


class UsageService:
    def __init__(self, uow: UnitOfWork) -> None:
        self._uow = uow

    async def summary(self, start: date | None, end: date | None) -> UsageSummary:
        """Usage between two dates (inclusive). Defaults to the last 30 days."""
        end = end or datetime.now(UTC).date()
        start = start or end - timedelta(days=29)
        if start > end:
            raise BadRequestError("'start' must not be after 'end'")
        if (end - start).days > MAX_RANGE_DAYS:
            raise BadRequestError(f"the date range is limited to {MAX_RANGE_DAYS} days")
        lower = datetime.combine(start, time.min, tzinfo=UTC)
        upper = datetime.combine(end + timedelta(days=1), time.min, tzinfo=UTC)
        usage = self._uow.usage_events

        totals = await usage.aggregate(lower, upper, "total")
        by_user = await usage.aggregate(lower, upper, "user_id")
        user_ids = [row.key for row in by_user if row.key is not None]
        users = (
            {user.id: user for user in await self._uow.users.list(User.id.in_(user_ids))}
            if user_ids
            else {}
        )
        empty = UsageBucket(
            key="total", label="Total", requests=0, input_tokens=0, output_tokens=0, cost_usd=0.0
        )
        return UsageSummary(
            start=start,
            end=end,
            totals=_bucket("total", "Total", totals[0]) if totals else empty,
            by_day=[
                _bucket(row.key.isoformat(), row.key.isoformat(), row)
                for row in await usage.aggregate(lower, upper, "day")
            ],
            by_model=[
                _bucket(str(row.key), str(row.key), row)
                for row in await usage.aggregate(lower, upper, "model")
            ],
            by_user=[
                _bucket(
                    str(row.key) if row.key else "service",
                    users[row.key].email if row.key in users else "API keys and system",
                    row,
                )
                for row in by_user
            ],
        )
