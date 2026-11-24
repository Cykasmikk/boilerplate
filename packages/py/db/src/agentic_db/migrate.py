"""Programmatic Alembic access (release job, readiness probe, tests).

The CLI (``alembic -c packages/py/db/alembic.ini ...``) and this module point at
the same script directory, which ships inside the package so containers do not
need the repository checkout.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import text
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.ext.asyncio import AsyncEngine

MIGRATIONS_PATH = Path(__file__).parent / "migrations"


def alembic_config() -> Config:
    config = Config()
    config.set_main_option("script_location", str(MIGRATIONS_PATH))
    return config


def head_revision() -> str:
    head = ScriptDirectory.from_config(alembic_config()).get_current_head()
    if head is None:
        raise RuntimeError("no Alembic revisions found")
    return head


async def current_revision(engine: AsyncEngine) -> str | None:
    async with engine.connect() as connection:
        try:
            revision = await connection.scalar(text("select version_num from alembic_version"))
            return str(revision) if revision is not None else None
        except ProgrammingError:
            return None


async def is_at_head(engine: AsyncEngine) -> bool:
    return await current_revision(engine) == head_revision()


async def upgrade(revision: str = "head") -> None:
    """Run migrations. ``env.py`` owns its event loop, so this runs in a thread."""
    await asyncio.to_thread(command.upgrade, alembic_config(), revision)


async def downgrade(revision: str) -> None:
    await asyncio.to_thread(command.downgrade, alembic_config(), revision)
