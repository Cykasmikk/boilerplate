"""OpenAPI document: customisation and export.

The document is the contract the TypeScript client is generated from.
``python -m agentic_api.openapi <path>`` writes it without starting a server
or touching any infrastructure (``just gen-client``).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from fastapi import FastAPI
from fastapi.openapi.utils import get_openapi
from pydantic import TypeAdapter

from agentic_schemas.events import RunEvent

_REF = "#/components/schemas/{model}"


def install_openapi(app: FastAPI) -> None:
    """Add the run event union to the schema so SSE clients get typed events."""

    def build() -> dict[str, Any]:
        if app.openapi_schema is not None:
            return app.openapi_schema
        schema = get_openapi(
            title=app.title,
            version=app.version,
            description=app.description,
            routes=app.routes,
        )
        components = schema.setdefault("components", {}).setdefault("schemas", {})
        events = TypeAdapter(RunEvent).json_schema(ref_template=_REF)
        components.update(events.pop("$defs", {}))
        components["RunEvent"] = {
            **events,
            "title": "RunEvent",
            "description": "One event of a run, discriminated by `type`.",
        }
        schema["components"]["securitySchemes"] = {
            "bearer": {"type": "http", "scheme": "bearer", "bearerFormat": "JWT"},
            "apiKey": {"type": "apiKey", "in": "header", "name": "X-API-Key"},
            "session": {"type": "apiKey", "in": "cookie", "name": "session"},
        }
        schema["security"] = [{"bearer": []}, {"apiKey": []}, {"session": []}]
        app.openapi_schema = schema
        return schema

    app.openapi = build  # type: ignore[method-assign]


def export(path: Path) -> None:
    from agentic_api.main import create_app
    from agentic_core.settings import Settings

    # Only the route table and models matter here, so placeholder infrastructure
    # URLs are enough; nothing connects because the lifespan never runs.
    settings = Settings(
        environment="test",
        database_url="postgresql+asyncpg://unused/unused",
        redis_url="redis://unused",
        _env_file=None,
    )
    app = create_app(settings)
    document = app.openapi()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(document, indent=2, sort_keys=True) + "\n", encoding="utf-8")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("usage: python -m agentic_api.openapi <output path>")
    export(Path(sys.argv[1]))
