"""C00 identity tests: standing derivation, session gate, scope firewall."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from inquest.operator.model import (
    AccessReason,
    Membership,
    MembershipRole,
    OperatorAccessError,
    SessionContext,
    StandingStatus,
    check_row_tenant,
    derive_standing,
    resolve_session,
)


def _membership(**overrides: object) -> Membership:
    fields: dict[str, object] = {
        "tenant_id": "acme-billing",
        "user_id": "u-1",
        "granted_by": "root",
        "reason": "billing triage",
    }
    fields.update(overrides)
    return Membership(**fields)  # type: ignore[arg-type]


def test_reason_required_on_grant() -> None:
    """Grants without a reason fail validation, never store silently."""
    with pytest.raises(ValidationError):
        _membership(reason="")


def test_standing_counts_live_only() -> None:
    """Revoked rows audit history; only live rows grant standing."""
    revoked = _membership(
        tenant_id="acme-old",
        revoked_at=datetime(2026, 1, 1, tzinfo=UTC),
    )
    assert derive_standing("u-1", (revoked,)).status is StandingStatus.SUSPENDED
    assert derive_standing("u-1", (revoked, _membership())).status is StandingStatus.ACTIVE
    assert derive_standing("u-1", (_membership(),)).memberships == 1


def test_revoked_at_rejects_naive() -> None:
    """Naive revocation timestamps fail closed; revocations are always UTC."""
    with pytest.raises(ValidationError):
        _membership(revoked_at=datetime(2026, 1, 1))


def test_session_requires_membership() -> None:
    """No row for the tenant means no session; reason names the gap."""
    with pytest.raises(OperatorAccessError) as exc:
        resolve_session("acme-billing", "u-1", ())
    assert exc.value.reason is AccessReason.SUSPENDED
    with pytest.raises(OperatorAccessError) as exc:
        resolve_session("acme-billing", "u-1", (_membership(tenant_id="acme-other"),))
    assert exc.value.reason is AccessReason.NOT_A_MEMBER
    with pytest.raises(OperatorAccessError) as exc:
        resolve_session("", "u-1", (_membership(),))
    assert exc.value.reason is AccessReason.NO_SESSION


def test_session_resolves_default_flag() -> None:
    """The default tenant is reported, never assumed by callers."""
    session = resolve_session("acme-billing", "u-1", (_membership(is_default=True),))
    assert isinstance(session, SessionContext)
    assert session.is_default_tenant is True
    other = resolve_session(
        "acme-other",
        "u-1",
        (_membership(is_default=True), _membership(tenant_id="acme-other")),
    )
    assert other.is_default_tenant is False


def test_row_gate_rejects_smuggled_tenant() -> None:
    """Matching session but foreign row fails closed distinctly."""
    session = resolve_session("acme-billing", "u-1", (_membership(),))
    check_row_tenant(session, "acme-billing")
    with pytest.raises(OperatorAccessError) as exc:
        check_row_tenant(session, "acme-other")
    assert exc.value.reason is AccessReason.TENANT_MISMATCH


def test_admin_is_closed_vocabulary() -> None:
    """Roles outside member/admin fail at the model, never reach storage."""
    with pytest.raises(ValidationError):
        _membership(is_admin="owner")
    assert _membership(is_admin=MembershipRole.ADMIN).is_admin is MembershipRole.ADMIN
