"""Local credentials and signed session tokens. Pure functions, no I/O.

Passwords are scrypt hashes from the standard library — no new dependency.
Session, pre-auth, and signup-claim tickets are HMAC-SHA256 tokens over a
JSON payload; validation is a pure check plus expiry, so any edge route can
enforce it without a session table. Hashes never leave the repository layer;
this module only ever sees hex strings passed in by callers.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
from datetime import UTC, datetime, timedelta
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

PASSWORD_MIN_LENGTH = 12
_MAX_PASSWORD_LENGTH = 512
_SCRYPT_N = 2**14
_SCRYPT_R = 8
_SCRYPT_P = 1
_SCRYPT_DKLEN = 64
_SALT_BYTES = 16

MAX_FAILED_ATTEMPTS = 5
LOCKOUT_SECONDS = 900

AuthDoor = Literal["local", "sso"]

SessionScope = Literal["operator", "tenant"]


class LocalCredential(BaseModel):
    """One identity's local-door state. Hash included; never logged, never API-shaped."""

    model_config = ConfigDict(frozen=True)

    salt_hex: str = Field(default="", description="Hex scrypt salt. Empty means no local door.")
    hash_hex: str = Field(default="", description="Hex scrypt hash. Empty means no local door.")
    failed_attempts: int = Field(default=0, ge=0, description="Consecutive local failures.")
    locked_until: datetime | None = Field(
        default=None, description="UTC lockout expiry; None means not locked."
    )
    local_disabled: bool = Field(default=False, description="Admin cutover to SSO-only.")


class SessionClaims(BaseModel):
    """Validated session ticket. Operator scope carries no tenant; tenant scope pins one."""

    model_config = ConfigDict(frozen=True)

    user_id: str = Field(min_length=1, description="Acting user, or the operator id for root.")
    tenant_id: str | None = Field(
        default=None, description="Session tenant; None at operator scope."
    )
    scope: SessionScope = Field(default="tenant", description="Control vs data plane.")
    door: AuthDoor = Field(description="Which door minted this session.")
    is_root: bool = Field(default=False, description="Operator root: structural membership.")
    issued_at: datetime = Field(description="UTC mint time.")
    expires_at: datetime = Field(description="UTC expiry.")


class PreAuthClaims(BaseModel):
    """Validated pre-auth ticket. Tenant-less by construction."""

    model_config = ConfigDict(frozen=True)

    user_id: str = Field(min_length=1, description="Authenticated user.")
    door: AuthDoor = Field(description="Which door authenticated them.")
    issued_at: datetime = Field(description="UTC mint time.")
    expires_at: datetime = Field(description="UTC expiry.")


class SignupClaims(BaseModel):
    """Verified IdP claims for SSO signup. Binds subject to the org-details submit."""

    model_config = ConfigDict(frozen=True)

    issuer: str = Field(min_length=1, description="Verified token issuer.")
    subject: str = Field(min_length=1, description="Verified stable subject (oid).")
    display_name: str = Field(default="", description="Provider display name, if any.")
    issued_at: datetime = Field(description="UTC mint time.")
    expires_at: datetime = Field(description="UTC expiry.")


def _utcnow() -> datetime:
    """UTC now with tzinfo. Naive datetimes never enter tokens."""
    return datetime.now(UTC)


def hash_password(password: str) -> tuple[str, str]:
    """Hash one password. Returns (salt_hex, hash_hex); rejects short input."""
    if not PASSWORD_MIN_LENGTH <= len(password) <= _MAX_PASSWORD_LENGTH:
        raise ValueError(f"password must be {PASSWORD_MIN_LENGTH}-{_MAX_PASSWORD_LENGTH} chars")
    salt = os.urandom(_SALT_BYTES)
    digest = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=_SCRYPT_N,
        r=_SCRYPT_R,
        p=_SCRYPT_P,
        dklen=_SCRYPT_DKLEN,
    )
    return salt.hex(), digest.hex()


def verify_password(password: str, credential: LocalCredential) -> bool:
    """Constant-time check. Empty or malformed stored hashes fail closed."""
    if not credential.salt_hex or not credential.hash_hex:
        return False
    try:
        salt = bytes.fromhex(credential.salt_hex)
        expected = bytes.fromhex(credential.hash_hex)
    except ValueError:
        return False
    candidate = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=_SCRYPT_N,
        r=_SCRYPT_R,
        p=_SCRYPT_P,
        dklen=len(expected),
    )
    return hmac.compare_digest(candidate, expected)


def locked_out(credential: LocalCredential, now: datetime | None = None) -> bool:
    """True while the lockout stamp is in the future. Naive stamps count as locked."""
    if credential.locked_until is None:
        return False
    moment = now or _utcnow()
    if credential.locked_until.tzinfo is None:
        return True
    return credential.locked_until > moment


def next_attempt_state(
    failed: bool, credential: LocalCredential, now: datetime | None = None
) -> tuple[int, datetime | None]:
    """Next (attempts, locked_until) after one local attempt. Success resets."""
    moment = now or _utcnow()
    if not failed:
        return 0, None
    attempts = credential.failed_attempts + 1
    if attempts >= MAX_FAILED_ATTEMPTS:
        return attempts, moment + timedelta(seconds=LOCKOUT_SECONDS)
    return attempts, credential.locked_until


def _b64encode(raw: bytes) -> str:
    """URL-safe base64 without padding. Padding restored on decode."""
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64decode(text: str) -> bytes:
    """Decode unpadded URL-safe base64. Raises on malformed input."""
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _sign(payload: dict[str, object], secret: bytes) -> str:
    """Sign one payload dict. The kind field separates token families."""
    body = _b64encode(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode())
    sig = hmac.new(secret, body.encode("ascii"), hashlib.sha256).digest()
    return f"{body}.{_b64encode(sig)}"


def _verify(token: str, secret: bytes, kind: str, now: datetime) -> dict[str, object] | None:
    """Validate signature, kind, and expiry. None on any failure, never a raise."""
    try:
        body, _, sig = token.partition(".")
        if not body or not sig:
            return None
        expected = hmac.new(secret, body.encode("ascii"), hashlib.sha256).digest()
        if not hmac.compare_digest(_b64decode(sig), expected):
            return None
        payload = json.loads(_b64decode(body))
    except (ValueError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict) or payload.get("kind") != kind:
        return None
    try:
        expires_at = datetime.fromisoformat(str(payload["expires_at"]))
    except (ValueError, KeyError):
        return None
    if expires_at.tzinfo is None or expires_at <= now:
        return None
    return payload


def mint_session(
    user_id: str,
    tenant_id: str | None,
    door: AuthDoor,
    secret: bytes,
    ttl_s: int,
    is_root: bool = False,
    scope: SessionScope = "tenant",
    now: datetime | None = None,
) -> str:
    """Mint one session ticket. Tenant is pinned at mint; switching re-mints."""
    if scope == "operator" and tenant_id is not None:
        raise ValueError("operator scope carries no tenant")
    if scope == "tenant" and not tenant_id:
        raise ValueError("tenant scope requires a tenant")
    moment = now or _utcnow()
    return _sign(
        {
            "kind": "session",
            "user_id": user_id,
            "tenant_id": tenant_id,
            "scope": scope,
            "door": door,
            "is_root": is_root,
            "issued_at": moment.isoformat(),
            "expires_at": (moment + timedelta(seconds=ttl_s)).isoformat(),
        },
        secret,
    )


def validate_session(
    token: str, secret: bytes, now: datetime | None = None
) -> SessionClaims | None:
    """Validate one session ticket. None when forged, wrong-kind, or expired."""
    payload = _verify(token, secret, "session", now or _utcnow())
    if payload is None:
        return None
    try:
        scope = str(payload.get("scope", "tenant"))
        tenant_raw = payload.get("tenant_id")
        if scope == "operator" and tenant_raw is not None:
            return None
        if scope != "operator" and not tenant_raw:
            return None
        return SessionClaims(
            user_id=str(payload["user_id"]),
            tenant_id=str(tenant_raw) if tenant_raw is not None else None,
            scope=scope,  # type: ignore[arg-type]
            door=payload["door"],  # type: ignore[arg-type]
            is_root=bool(payload.get("is_root", False)),
            issued_at=datetime.fromisoformat(str(payload["issued_at"])),
            expires_at=datetime.fromisoformat(str(payload["expires_at"])),
        )
    except (ValueError, KeyError):
        return None


def mint_preauth(
    user_id: str, door: AuthDoor, secret: bytes, ttl_s: int, now: datetime | None = None
) -> str:
    """Mint one tenant-less pre-auth ticket for the first-login tenant choice."""
    moment = now or _utcnow()
    return _sign(
        {
            "kind": "preauth",
            "user_id": user_id,
            "door": door,
            "issued_at": moment.isoformat(),
            "expires_at": (moment + timedelta(seconds=ttl_s)).isoformat(),
        },
        secret,
    )


def validate_preauth(
    token: str, secret: bytes, now: datetime | None = None
) -> PreAuthClaims | None:
    """Validate one pre-auth ticket. None on any failure."""
    payload = _verify(token, secret, "preauth", now or _utcnow())
    if payload is None:
        return None
    try:
        return PreAuthClaims(
            user_id=str(payload["user_id"]),
            door=payload["door"],  # type: ignore[arg-type]
            issued_at=datetime.fromisoformat(str(payload["issued_at"])),
            expires_at=datetime.fromisoformat(str(payload["expires_at"])),
        )
    except (ValueError, KeyError):
        return None


def mint_signup_claims(
    issuer: str,
    subject: str,
    secret: bytes,
    ttl_s: int,
    display_name: str = "",
    now: datetime | None = None,
) -> str:
    """Mint verified-claims ticket binding an IdP subject to the signup submit."""
    moment = now or _utcnow()
    return _sign(
        {
            "kind": "signup",
            "issuer": issuer,
            "subject": subject,
            "display_name": display_name,
            "issued_at": moment.isoformat(),
            "expires_at": (moment + timedelta(seconds=ttl_s)).isoformat(),
        },
        secret,
    )


def validate_signup_claims(
    token: str, secret: bytes, now: datetime | None = None
) -> SignupClaims | None:
    """Validate one signup-claims ticket. None on any failure."""
    payload = _verify(token, secret, "signup", now or _utcnow())
    if payload is None:
        return None
    try:
        return SignupClaims(
            issuer=str(payload["issuer"]),
            subject=str(payload["subject"]),
            display_name=str(payload.get("display_name", "")),
            issued_at=datetime.fromisoformat(str(payload["issued_at"])),
            expires_at=datetime.fromisoformat(str(payload["expires_at"])),
        )
    except (ValueError, KeyError):
        return None


__all__ = [
    "AuthDoor",
    "LOCKOUT_SECONDS",
    "MAX_FAILED_ATTEMPTS",
    "PASSWORD_MIN_LENGTH",
    "LocalCredential",
    "PreAuthClaims",
    "SessionClaims",
    "SignupClaims",
    "hash_password",
    "locked_out",
    "mint_preauth",
    "mint_session",
    "mint_signup_claims",
    "next_attempt_state",
    "validate_preauth",
    "validate_session",
    "validate_signup_claims",
    "verify_password",
]
