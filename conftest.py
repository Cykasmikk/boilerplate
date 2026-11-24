"""Root pytest configuration: shared fixtures and automatic test markers."""

from __future__ import annotations

import pytest

pytest_plugins = ["agentic_testing.fixtures"]

# Fixtures that need Docker (or TEST_DATABASE_URL / TEST_REDIS_URL).
_INTEGRATION_FIXTURES = {"postgres_url", "redis_url", "engine", "connection", "database", "ctx"}


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """Mark tests that use infrastructure fixtures, so ``-m "not integration"``
    runs the pure unit tests without Docker."""
    for item in items:
        fixtures = set(getattr(item, "fixturenames", ()))
        if fixtures & _INTEGRATION_FIXTURES:
            item.add_marker(pytest.mark.integration)
