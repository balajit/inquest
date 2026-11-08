"""Grant unit tests: schema, fail-closed checks, and the service port."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from inquest.profiles import (
    Grant,
    GrantPort,
    GrantReason,
    GrantService,
    GrantVerdict,
    build_profile_services,
    check_grants,
)
from tests.doubles import AllowAllGrants, DenyAllGrants


def _at(year: int) -> datetime:
    return datetime(year, 6, 1, tzinfo=UTC)


def _check(
    grants: list[Grant],
    tenant: str = "tenant-1",
    capability: str = "code.read",
    datasource: str = "shop",
    resource: str = "product",
    requested_rows: int | None = None,
    at: datetime | None = None,
) -> GrantVerdict:
    """Check with shop defaults; override per case."""
    return check_grants(
        grants, tenant, capability, datasource, resource, requested_rows, at or _at(2026)
    )


def _grant(**overrides: object) -> Grant:
    fields: dict[str, object] = {
        "tenant_id": "tenant-1",
        "capability": "code.read",
        "datasource_id": "shop",
        "resource": "product",
    }
    fields.update(overrides)
    return Grant(**fields)  # type: ignore[arg-type]


def test_schema_requires_identity() -> None:
    """Tenant, capability, and datasource are mandatory."""
    with pytest.raises(ValidationError):
        Grant(capability="code.read", datasource_id="shop")  # type: ignore[call-arg]


def test_naive_datetimes_rejected() -> None:
    """Validity bounds without timezone info fail fast."""
    with pytest.raises(ValidationError):
        Grant(
            tenant_id="t",
            capability="code.read",
            datasource_id="shop",
            valid_from=datetime(2026, 1, 1),
        )


def test_exact_match_allows() -> None:
    """A matching grant permits with ALLOWED."""
    verdict = _check([_grant()])
    assert verdict.allow is True
    assert verdict.reason is GrantReason.ALLOWED


def test_wildcard_resource_covers_all() -> None:
    """Resource * matches any table; other tenants and capabilities miss."""
    grants = [_grant(resource="*")]
    assert _check(grants, resource="orders").allow is True
    assert _check(grants, tenant="tenant-2", resource="orders").reason is GrantReason.NO_MATCH
    assert _check(grants, capability="code.write", resource="orders").reason is GrantReason.NO_MATCH
    assert _check(grants, datasource="other", resource="orders").reason is GrantReason.NO_MATCH


def test_scope_matching_folds_case() -> None:
    """Datasource and resource match case-insensitively, like catalog matching."""
    grants = [_grant(datasource_id="SHOP", resource="Billing.Orders")]
    assert _check(grants, datasource="shop", resource="billing.orders").allow is True
    assert _check(grants, datasource="shop", resource="BILLING.ORDERS").allow is True
    assert _check(grants, datasource="shop", resource="billing.customers").reason is (
        GrantReason.NO_MATCH
    )


def test_validity_window_bounds() -> None:
    """Window is half-open: inclusive start, exclusive end."""
    grants = [
        _grant(
            valid_from=datetime(2026, 1, 1, tzinfo=UTC),
            valid_until=datetime(2027, 1, 1, tzinfo=UTC),
        )
    ]
    assert _check(grants, at=_at(2025)).reason is GrantReason.EXPIRED
    assert _check(grants, at=datetime(2026, 1, 1, tzinfo=UTC)).allow is True
    assert _check(grants, at=datetime(2027, 1, 1, tzinfo=UTC)).reason is GrantReason.EXPIRED


def test_row_limits_enforced() -> None:
    """Requests above max_rows refuse; unmeasured requests pass through."""
    grants = [_grant(limits={"max_rows": 100})]
    assert _check(grants, requested_rows=99).allow is True
    over = _check(grants, requested_rows=101)
    assert over.allow is False
    assert over.reason is GrantReason.OVER_LIMIT
    assert _check([_grant()], requested_rows=10**9).allow is True


def test_first_permitting_grant_wins() -> None:
    """Overlapping grants union permissively; sharpest refusal otherwise."""
    grants = [
        _grant(resource="other"),
        _grant(valid_until=datetime(2020, 1, 1, tzinfo=UTC)),
        _grant(),
    ]
    assert _check(grants).allow is True
    expired_only = [
        _grant(valid_until=datetime(2020, 1, 1, tzinfo=UTC)),
        _grant(limits={"max_rows": 1}),
    ]
    verdict = _check(expired_only, requested_rows=5)
    assert verdict.allow is False
    assert verdict.reason is GrantReason.EXPIRED


def test_service_implements_port() -> None:
    """The builder exposes grants; issue/check round-trips."""
    _, grants, _, _ = build_profile_services()
    assert isinstance(grants, GrantPort)
    assert isinstance(grants, GrantService)
    grants.issue(_grant())
    assert grants.check("tenant-1", "code.read", "shop", "product", at=_at(2026)).allow is True
    assert grants.check("tenant-1", "code.read", "shop", "missing", at=_at(2026)).allow is False


def test_allow_all_fake_permits_and_records() -> None:
    """Consumer tests get a permitting port with request history."""
    fake = AllowAllGrants()
    from inquest.profiles import GrantPort as _Port

    assert isinstance(fake, _Port)
    verdict = fake.check("t", "db.read", "shop", "orders")
    assert verdict.allow is True
    assert verdict.reason is GrantReason.ALLOWED
    assert fake.checked == [("t", "db.read", "shop", "orders")]


def test_deny_all_fake_refuses() -> None:
    """Consumer tests get a refusing fake with typed NO_MATCH."""
    fake = DenyAllGrants()
    verdict = fake.check("t", "db.read", "shop", "orders")
    assert verdict.allow is False
    assert verdict.reason is GrantReason.NO_MATCH
    assert fake.checked == [("t", "db.read", "shop", "orders")]
    assert fake.issue(_grant(tenant_id="t")) is not None
