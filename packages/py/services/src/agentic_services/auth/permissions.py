"""The permission catalogue and the built in roles.

Permissions are ``resource:action`` strings checked by
``require_permission("...")`` in the API and by tools. This module is the
single place they are declared; the release job syncs it to the database.
To add one, add a line here and use it (docs/guides/extending.md).
"""

from __future__ import annotations

PERMISSIONS: dict[str, str] = {
    "agents:read": "List agents and their tools",
    "threads:read": "Read your conversations",
    "threads:write": "Create, rename and delete your conversations",
    "runs:read": "Read runs and their traces",
    "runs:create": "Start and cancel agent runs",
    "approvals:read": "See tool calls waiting for approval",
    "approvals:decide": "Approve or reject tool calls",
    "documents:read": "Read and search knowledge base documents",
    "documents:write": "Upload and delete knowledge base documents",
    "usage:read": "View token and cost usage for the tenant",
    "prompts:read": "Read prompt templates and versions",
    "prompts:write": "Create and activate prompt versions",
    "admin:users": "Manage users and their roles",
    "admin:roles": "Manage roles and their permissions",
    "admin:api_keys": "Create and revoke API keys",
    "admin:audit": "Read the audit log",
}

_MEMBER = (
    "agents:read",
    "threads:read",
    "threads:write",
    "runs:read",
    "runs:create",
    "approvals:read",
    "approvals:decide",
    "documents:read",
    "documents:write",
    "usage:read",
    "prompts:read",
)
_VIEWER = ("agents:read", "threads:read", "runs:read", "documents:read", "prompts:read")

#: name -> (description, permissions). System roles are recreated on every
#: release and cannot be edited or deleted through the API.
SYSTEM_ROLES: dict[str, tuple[str, tuple[str, ...]]] = {
    "admin": ("Full access to the tenant", tuple(PERMISSIONS)),
    "member": ("Use agents, documents and approvals", _MEMBER),
    "viewer": ("Read only access", _VIEWER),
}
