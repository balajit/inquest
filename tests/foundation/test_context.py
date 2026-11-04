"""Unit tests for context."""

from __future__ import annotations

import asyncio
import copy
from collections.abc import Iterator

import pytest

from inquest.foundation.context import (
    ContextCarriers,
    clear_all,
    correlation_id,
    get_carriers,
    investigation_id,
    scoped,
    tenant_id,
)


@pytest.fixture(autouse=True)
def _clean() -> Iterator[None]:
    """Isolate carriers between tests."""
    clear_all()
    yield
    clear_all()


def test_defaults_are_none() -> None:
    """No scope set means all carriers empty."""
    assert tenant_id() is None
    assert investigation_id() is None
    assert correlation_id() is None


def test_scoped_sets_and_restores() -> None:
    """Scope applies inside the block and restores after."""
    with scoped(tenant="t-1", investigation="i-1", correlation="c-1"):
        assert get_carriers() == ContextCarriers(
            tenant_id="t-1", investigation_id="i-1", correlation_id="c-1"
        )
    assert get_carriers() == ContextCarriers()


def test_nested_scopes_compose() -> None:
    """Inner scope overwrites only what it names."""
    with scoped(tenant="t-1", correlation="c-1"):
        with scoped(investigation="i-2"):
            carriers = get_carriers()
            assert (carriers.tenant_id, carriers.investigation_id, carriers.correlation_id) == (
                "t-1",
                "i-2",
                "c-1",
            )
        assert investigation_id() is None
        assert tenant_id() == "t-1"


def test_carriers_are_immutable() -> None:
    """Snapshots cannot be mutated in place."""
    carriers = ContextCarriers(tenant_id="t-1")
    with pytest.raises(AttributeError):
        carriers.tenant_id = "t-2"  # type: ignore[misc]
    assert copy.copy(carriers).tenant_id == "t-1"


def test_asyncio_task_inherits_scope() -> None:
    """Asyncio tasks see the scope set before creation."""

    async def _run() -> None:
        async def _child() -> ContextCarriers:
            return get_carriers()

        with scoped(tenant="t-async", correlation="c-async"):
            assert await asyncio.create_task(_child()) == ContextCarriers(
                tenant_id="t-async", correlation_id="c-async"
            )

    asyncio.run(_run())
