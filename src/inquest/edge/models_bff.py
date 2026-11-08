"""BFF HTTP bodies. Requests in, domain models out, never shared.

Passwords cross in request bodies only: they are hashed or verified inside
the route and never stored, logged, or returned. Responses never echo them.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class SignupOperatorPart(BaseModel):
    """Operator identity plus the prefix every tenant id will carry."""

    model_config = ConfigDict(frozen=True)

    id: str = Field(min_length=1, max_length=128)
    display_name: str = Field(default="", max_length=256)
    contact: str = Field(default="", max_length=256)
    tenant_prefix: str = Field(min_length=1, max_length=64)


class SignupBody(BaseModel):
    """Empty-state bootstrap. Operator plus root password; no tenant, no admin."""

    model_config = ConfigDict(frozen=True)

    operator: SignupOperatorPart = Field(description="Operator identity and prefix.")
    password: str = Field(min_length=12, max_length=512)


class SignupSsoBody(BaseModel):
    """SSO bootstrap submit. Attestation arrives via the signup-claims ticket."""

    model_config = ConfigDict(frozen=True)

    operator: SignupOperatorPart = Field(description="Operator identity and prefix.")


class SigninBody(BaseModel):
    """Local signin. Unknown user, wrong password, and missing credential share one error."""

    model_config = ConfigDict(frozen=True)

    user_id: str = Field(min_length=1, max_length=128)
    password: str = Field(min_length=1, max_length=512)


class SigninTenantBody(BaseModel):
    """Exchange a session (switch) or pre-auth ticket (first login) for a session."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str = Field(min_length=1, max_length=128)


class SetCredentialBody(BaseModel):
    """Admin/root password set. Never returns the value."""

    model_config = ConfigDict(frozen=True)

    password: str = Field(min_length=12, max_length=512)


class ChangeCredentialBody(BaseModel):
    """Self-service rotation. Current password proves presence."""

    model_config = ConfigDict(frozen=True)

    current_password: str = Field(min_length=1, max_length=512)
    new_password: str = Field(min_length=12, max_length=512)


class SetLocalDisabledBody(BaseModel):
    """SSO-only cutover switch. Admin/root act, recorded."""

    model_config = ConfigDict(frozen=True)

    disabled: bool = Field(description="True cuts local off; false restores it.")


class TenantChoice(BaseModel):
    """One tenant option for the first-login chooser."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str = Field(description="Opaque tenant id.")
    display_name: str = Field(default="", description="Human-readable name.")
    role: str = Field(description="member or admin, verbatim.")
    is_default: bool = Field(default=False, description="Default tenant marker.")


class SigninSelection(BaseModel):
    """Multi-membership signin answer. No session exists yet."""

    model_config = ConfigDict(frozen=True)

    select_tenant: bool = Field(default=True, description="Always true; marks the branch.")
    tenants: list[TenantChoice] = Field(description="Live memberships, tenant-major.")


class SessionPayload(BaseModel):
    """One resolved session. Tenant null at operator scope."""

    model_config = ConfigDict(frozen=True)

    user_id: str = Field(description="Acting user, or the operator id for root.")
    tenant_id: str | None = Field(
        default=None, description="Session tenant; null at operator scope."
    )
    scope: str = Field(default="tenant", description="operator scopes the control plane.")
    is_root: bool = Field(default=False, description="True for the operator root.")
    is_default_tenant: bool = Field(default=False)
    is_admin: bool = Field(default=False)
    display_name: str = Field(default="")


class SessionChoices(BaseModel):
    """Tenant choices for a valid pre-auth ticket. Powers the SSO chooser page."""

    model_config = ConfigDict(frozen=True)

    tenants: list[TenantChoice] = Field(description="Live memberships, tenant-major.")


class OperatorSummary(BaseModel):
    """One operator for the landing directory. Routing identifiers, never secrets."""

    model_config = ConfigDict(frozen=True)

    id: str = Field(description="Operator identity.")
    display_name: str = Field(default="", description="Human-readable name.")


class StatusPayload(BaseModel):
    """Landing discovery: signup vs signin, SSO button, operator directory."""

    model_config = ConfigDict(frozen=True)

    operator_exists: bool = Field(description="Any operator bootstrapped.")
    sso_enabled: bool = Field(description="Any operator SSO-complete.")
    local_enabled: bool = Field(default=True)
    operators: list[OperatorSummary] = Field(default_factory=list)


__all__ = [
    "ChangeCredentialBody",
    "OperatorSummary",
    "SessionChoices",
    "SessionPayload",
    "SetCredentialBody",
    "SetLocalDisabledBody",
    "SigninBody",
    "SigninSelection",
    "SigninTenantBody",
    "SignupBody",
    "SignupOperatorPart",
    "SignupSsoBody",
    "StatusPayload",
    "TenantChoice",
]
