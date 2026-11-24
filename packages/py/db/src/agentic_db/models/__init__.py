"""All ORM models. Importing this package registers every table on ``Base.metadata``."""

from agentic_db.models.agentic import (
    DEFAULT_THREAD_TITLE,
    Agent,
    Approval,
    Message,
    PromptVersion,
    Run,
    RunStep,
    Thread,
    ToolCall,
    UsageEvent,
)
from agentic_db.models.identity import (
    ApiKey,
    AuditLog,
    Permission,
    Role,
    Tenant,
    User,
    role_permissions,
    user_roles,
)
from agentic_db.models.rag import EMBEDDING_DIMENSIONS, Chunk, Document, Embedding

__all__ = [
    "DEFAULT_THREAD_TITLE",
    "EMBEDDING_DIMENSIONS",
    "Agent",
    "ApiKey",
    "Approval",
    "AuditLog",
    "Chunk",
    "Document",
    "Embedding",
    "Message",
    "Permission",
    "PromptVersion",
    "Role",
    "Run",
    "RunStep",
    "Tenant",
    "Thread",
    "ToolCall",
    "UsageEvent",
    "User",
    "role_permissions",
    "user_roles",
]

#: Tables that carry ``tenant_id`` and are covered by row level security.
TENANT_TABLES: tuple[str, ...] = (
    "users",
    "roles",
    "api_keys",
    "audit_logs",
    "agents",
    "prompt_versions",
    "threads",
    "runs",
    "messages",
    "run_steps",
    "tool_calls",
    "approvals",
    "usage_events",
    "documents",
    "chunks",
    "embeddings",
)
