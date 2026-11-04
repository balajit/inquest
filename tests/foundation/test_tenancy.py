"""Unit tests for tenancy and quota."""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from inquest.foundation.context import scoped
from inquest.foundation.tenancy import (
    InMemoryQuotaEnforcer,
    PolicyDenied,
    QuotaConfig,
    QuotaDecision,
    QuotaEnforcerPort,
    QuotaExhausted,
    TenancyConfig,
    TenantMismatch,
    TenantMissing,
    check_attributes,
    ensure_tenant,
    has_role,
    quota_guarded,
    require_roles,
    require_tenant,
    tenant_scoped,
)
from tests.doubles.fake_quota import FakeQuotaEnforcer


@pytest.fixture(autouse=True)
def _clean() -> Iterator[None]:
    from inquest.foundation.context import clear_all

    clear_all()
    yield
    clear_all()


def test_require_tenant_prefers_explicit_matches_carrier() -> None:
    """Explicit wins; agreement passes; neither means missing."""
    with scoped(tenant="t-1"):
        assert require_tenant("t-1") == "t-1"
        assert require_tenant() == "t-1"
    assert require_tenant("t-9") == "t-9"
    with pytest.raises(TenantMissing):
        require_tenant()


def test_require_tenant_rejects_mismatch() -> None:
    """Disagreement fails before any I/O."""
    with scoped(tenant="t-1"):
        with pytest.raises(TenantMismatch):
            require_tenant("t-2")
    with pytest.raises(TenantMismatch):
        ensure_tenant("t-2", "t-1")
    assert ensure_tenant("t-1", "t-1") == "t-1"


@tenant_scoped
def _sync_not_declared() -> str:
    return "reached"


def test_tenant_scoped_gate_sync_and_async() -> None:
    """Missing tenants rejected; present tenants pass through untouched."""

    @tenant_scoped
    def _sync(tenant_id: str) -> str:
        return tenant_id

    @tenant_scoped
    async def _async(tenant_id: str | None = None) -> str | None:
        return tenant_id

    import asyncio

    assert _sync("t-1") == "t-1"
    with scoped(tenant="t-2"):
        assert _sync("t-2") == "t-2"
        assert asyncio.run(_async()) == "t-2"
        assert asyncio.run(_async(None)) == "t-2"
        with pytest.raises(TenantMismatch):
            _sync("t-3")
    with pytest.raises(TenantMissing):
        _sync_not_declared()


def test_tenant_scoped_injects_over_none() -> None:
    """Explicit or defaulted None receives the resolved tenant, not None."""

    @tenant_scoped
    def _sync_default(tenant_id: str | None = None) -> str | None:
        return tenant_id

    @tenant_scoped
    def _sync_explicit(tenant_id: str | None) -> str | None:
        return tenant_id

    @tenant_scoped
    def _sync_kwonly(*, tenant_id: str | None = None) -> str | None:
        return tenant_id

    with scoped(tenant="t-9"):
        assert _sync_default() == "t-9"
        assert _sync_default(None) == "t-9"
        assert _sync_explicit(None) == "t-9"
        assert _sync_kwonly() == "t-9"
        assert _sync_kwonly(tenant_id=None) == "t-9"


def test_quota_memory_allows_then_denies() -> None:
    """Sliding window consumes down to zero, then fails closed."""
    import asyncio

    async def _main() -> None:
        enforcer = InMemoryQuotaEnforcer()
        assert await enforcer.check_and_consume("t-1", "probe", 2, 60.0) == QuotaDecision(
            allowed=True, remaining=1, limit=2
        )
        assert (await enforcer.check_and_consume("t-1", "probe", 2, 60.0)).allowed
        denied = await enforcer.check_and_consume("t-1", "probe", 2, 60.0)
        assert denied == QuotaDecision(allowed=False, remaining=0, limit=2)
        other = await enforcer.check_and_consume("t-2", "probe", 2, 60.0)
        assert other.allowed

    asyncio.run(_main())


def test_quota_guard_consumes_and_raises() -> None:
    """Guarded calls consume; exhaustion names scope and limit, never tenant."""
    import asyncio

    async def _main() -> None:
        enforcer = InMemoryQuotaEnforcer()

        @quota_guarded(enforcer, scope="probe", limit=1, window_s=60.0)
        async def _probe(tenant_id: str) -> str:
            return f"ok:{tenant_id}"

        assert await _probe("t-1") == "ok:t-1"
        with pytest.raises(QuotaExhausted) as exc_info:
            await _probe("t-1")
        assert (exc_info.value.scope, exc_info.value.limit) == ("probe", 1)
        assert exc_info.value.tenant_id == "t-1"
        assert "t-1" not in str(exc_info.value)

    asyncio.run(_main())


def test_quota_guard_uses_scripted_fake() -> None:
    """Denies come from the fake; the guard maps them typed."""
    import asyncio

    async def _main() -> None:
        fake = FakeQuotaEnforcer(script=[False])

        @quota_guarded(fake, scope="probe", limit=5, window_s=60.0)
        async def _probe(tenant_id: str) -> str:
            return "unreached"

        with pytest.raises(QuotaExhausted):
            await _probe("t-7")
        assert fake.calls == [("t-7", "probe")]

    asyncio.run(_main())
    assert isinstance(FakeQuotaEnforcer(), QuotaEnforcerPort)


def test_policy_roles_and_attributes() -> None:
    """Role membership plus exact attribute matches; failures name the need."""
    granted = frozenset({"reader", "writer"})
    assert has_role(granted, "reader")
    assert not has_role(granted, "admin")
    assert require_roles(granted, "reader", "writer") == granted
    with pytest.raises(PolicyDenied) as exc_info:
        require_roles(granted, "admin")
    assert "role:admin" in str(exc_info.value)
    assert check_attributes({"env": "prod"}, {"env": "prod"})
    assert not check_attributes({"env": "prod"}, {"env": "dev"})


def test_configs_carry_prefixes() -> None:
    """Tenancy and quota configs frozen on their own prefixes."""
    assert TenancyConfig().strict_tenant is True
    assert QuotaConfig().default_limit == 100
