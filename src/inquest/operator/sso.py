"""External single sign-on. OIDC code flow against any issuer, Entra by default.

The BFF owns the redirects; this module builds the provider URLs, exchanges
the code, and validates the ID token against the provider JWKS. HTTP goes
through a caller-supplied client so tests inject a fake transport instead of
a network. Secrets cross as SecretStr and never reach logs.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import os
import time
from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode

import httpx
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from inquest.foundation.logging import get_logger
from inquest.foundation.telemetry import timed, traced
from inquest.operator.model import SsoKind

logger = get_logger(__name__)

_CLOCK_SKEW_S = 60

_GOOGLE_ISSUER = "https://accounts.google.com"


def check_sso_config(kind: SsoKind | None, issuer: str, client_id: str, tenant_hint: str) -> None:
    """Validate one operator SSO configuration. Raises ValueError, never stores."""
    if kind is None:
        if issuer or client_id or tenant_hint:
            raise ValueError("sso fields require a kind")
        return
    if not client_id.strip():
        raise ValueError("sso client id is required")
    if kind is SsoKind.GOOGLE:
        if issuer and issuer != _GOOGLE_ISSUER:
            raise ValueError(f"google issuer is fixed to {_GOOGLE_ISSUER}")
    elif kind is SsoKind.ENTRA:
        if not issuer.startswith("https://login.microsoftonline.com/"):
            raise ValueError("entra issuer must be a login.microsoftonline.com URL")
    else:
        if not issuer.startswith("https://"):
            raise ValueError("generic issuer must be an https URL")


class SsoConfig(BaseModel):
    """Out-of-the-box Microsoft Entra ID; any OIDC issuer by configuration."""

    model_config = ConfigDict(frozen=True)

    issuer: str = Field(
        default="https://login.microsoftonline.com/common/v2.0",
        description="OIDC issuer; override per estate.",
    )
    client_id: str = Field(default="", description="Application (client) id.")
    tenant_hint: str = Field(default="", description="Entra tenant id or 'common'.")

    @property
    def enabled(self) -> bool:
        """SSO is offered only when a client id is configured."""
        return bool(self.client_id)


class IdClaims(BaseModel):
    """Validated ID token claims. Subject is stable; email never identifies."""

    model_config = ConfigDict(frozen=True)

    issuer: str = Field(min_length=1, description="Verified token issuer.")
    subject: str = Field(min_length=1, description="Verified stable subject (oid).")
    display_name: str = Field(default="", description="Provider display name, if any.")


class SsoError(ValueError):
    """Provider exchange or validation failure. Details stay out of messages."""


class JwksCache:
    """Tiny TTL cache for provider signing keys. Keyed by issuer, never shared."""

    def __init__(self, ttl_s: int = 3600) -> None:
        self._ttl_s = ttl_s
        self._keys: dict[str, dict[str, dict[str, object]]] = {}
        self._fetched_at: dict[str, float] = {}

    def fresh(self, issuer: str) -> bool:
        """True while this issuer's cached set is still usable."""
        return (
            issuer in self._keys
            and time.monotonic() - self._fetched_at.get(issuer, 0.0) < self._ttl_s
        )

    def store(self, issuer: str, keys: dict[str, dict[str, object]]) -> None:
        """Replace one issuer's set and restart its TTL."""
        self._keys[issuer] = keys
        self._fetched_at[issuer] = time.monotonic()

    def get(self, issuer: str, kid: str) -> dict[str, object] | None:
        """One key by issuer and id, or None when absent or stale."""
        if not self.fresh(issuer):
            return None
        return self._keys[issuer].get(kid)

    def cached(self, issuer: str) -> dict[str, dict[str, object]]:
        """The cached set for one issuer, empty when stale or absent."""
        if not self.fresh(issuer):
            return {}
        return dict(self._keys[issuer])


def login_url(
    config: SsoConfig, redirect_uri: str, state: str, nonce: str, scope: str = "openid"
) -> str:
    """Provider authorization URL. State binds mode plus nonce; validated on return."""
    params = {
        "client_id": config.client_id,
        "response_type": "code",
        "redirect_uri": redirect_uri,
        "response_mode": "query",
        "scope": scope,
        "state": state,
        "nonce": nonce,
    }
    return f"{config.issuer.rstrip('/')}/oauth2/v2.0/authorize?{urlencode(params)}"


@traced("operator.sso.exchange")
@timed("operator.sso.exchange")
async def exchange_code(
    config: SsoConfig,
    code: str,
    redirect_uri: str,
    client: httpx.AsyncClient,
    client_secret: SecretStr | None = None,
) -> dict[str, object]:
    """Exchange the authorization code for tokens. Raises SsoError on refusal."""
    body = {
        "client_id": config.client_id,
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": redirect_uri,
    }
    if client_secret is not None and client_secret.get_secret_value():
        body["client_secret"] = client_secret.get_secret_value()
    try:
        response = await client.post(
            f"{config.issuer.rstrip('/')}/oauth2/v2.0/token", data=body, timeout=30.0
        )
    except httpx.HTTPError as exc:
        logger.warning("sso token exchange failed kind=transport", exc_info=True)
        raise SsoError("token exchange failed") from exc
    if response.status_code != 200:
        logger.warning("sso token exchange refused status=%d", response.status_code)
        raise SsoError("token exchange refused")
    payload = response.json()
    if not isinstance(payload, dict) or not payload.get("id_token"):
        raise SsoError("token exchange returned no id token")
    return payload


@traced("operator.sso.jwks")
@timed("operator.sso.jwks")
async def fetch_jwks(
    config: SsoConfig, client: httpx.AsyncClient, cache: JwksCache | None = None
) -> dict[str, dict[str, object]]:
    """Provider signing keys by kid, cached per issuer. Raises SsoError when unreachable."""
    issuer = config.issuer.rstrip("/")
    if cache is not None and cache.fresh(issuer):
        return cache.cached(issuer)
    try:
        discovery = await client.get(f"{issuer}/.well-known/openid-configuration", timeout=30.0)
    except httpx.HTTPError as exc:
        logger.warning("sso discovery failed kind=transport", exc_info=True)
        raise SsoError("discovery failed") from exc
    if discovery.status_code != 200:
        raise SsoError("discovery refused")
    jwks_uri = discovery.json().get("jwks_uri")
    if not isinstance(jwks_uri, str) or not jwks_uri.startswith("https://"):
        raise SsoError("discovery without jwks uri")
    try:
        response = await client.get(jwks_uri, timeout=30.0)
    except httpx.HTTPError as exc:
        logger.warning("sso jwks fetch failed kind=transport", exc_info=True)
        raise SsoError("jwks fetch failed") from exc
    if response.status_code != 200:
        raise SsoError("jwks fetch refused")
    keys = {
        str(item.get("kid")): item
        for item in response.json().get("keys", [])
        if isinstance(item, dict) and item.get("kid")
    }
    if cache is not None:
        cache.store(issuer, keys)
    return keys


def _b64decode(text: str) -> bytes:
    """Decode unpadded URL-safe base64. Raises SsoError on malformed input."""
    try:
        return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except (ValueError, binascii.Error) as exc:
        raise SsoError("malformed token") from exc


def _rsa_verify(signing_input: bytes, signature: bytes, jwk: dict[str, object]) -> None:
    """Verify an RS256 signature. Raises SsoError instead of leaking key errors."""
    try:
        numbers = rsa.RSAPublicNumbers(
            e=int.from_bytes(_b64decode(str(jwk["e"])), "big"),
            n=int.from_bytes(_b64decode(str(jwk["n"])), "big"),
        )
        key = numbers.public_key()
        if not isinstance(key, rsa.RSAPublicKey):
            raise SsoError("unsupported key type")
        key.verify(signature, signing_input, padding.PKCS1v15(), hashes.SHA256())
    except (KeyError, ValueError, InvalidSignature) as exc:
        raise SsoError("bad id token signature") from exc


def validate_id_token(
    config: SsoConfig,
    id_token: str,
    keys: dict[str, dict[str, object]],
    nonce: str = "",
) -> IdClaims:
    """Validate issuer, audience, expiry, nonce, and RS256 signature.

    Subject prefers the stable ``oid`` claim and falls back to ``sub``;
    email is never identity. Raises SsoError on any failure.
    """
    try:
        header_b64, payload_b64, sig_b64 = id_token.split(".")
        header = json.loads(_b64decode(header_b64))
        claims = json.loads(_b64decode(payload_b64))
        signature = _b64decode(sig_b64)
    except (ValueError, json.JSONDecodeError) as exc:
        raise SsoError("malformed id token") from exc
    if header.get("alg") != "RS256" or not header.get("kid"):
        raise SsoError("unsupported id token algorithm")
    jwk = keys.get(str(header["kid"]))
    if jwk is None:
        raise SsoError("unknown signing key")
    _rsa_verify(f"{header_b64}.{payload_b64}".encode("ascii"), signature, jwk)
    if claims.get("iss") != config.issuer:
        raise SsoError("wrong id token issuer")
    audience = claims.get("aud")
    audiences = [audience] if isinstance(audience, str) else list(audience or [])
    if config.client_id not in audiences:
        raise SsoError("wrong id token audience")
    now = int(time.time())
    try:
        if int(claims.get("exp", 0)) + _CLOCK_SKEW_S < now:
            raise SsoError("expired id token")
        if int(claims.get("nbf", 0)) - _CLOCK_SKEW_S > now:
            raise SsoError("premature id token")
    except (ValueError, TypeError) as exc:
        raise SsoError("bad id token timestamps") from exc
    if nonce and claims.get("nonce") != nonce:
        raise SsoError("wrong id token nonce")
    subject = str(claims.get("oid") or claims.get("sub") or "")
    if not subject:
        raise SsoError("id token carries no subject")
    name = claims.get("name")
    return IdClaims(
        issuer=str(claims["iss"]),
        subject=subject,
        display_name=str(name) if isinstance(name, str) else "",
    )


def jwks_thumbprint(data: bytes) -> str:
    """Short digest for logs. Key material never reaches log lines."""
    return hashlib.sha256(data).hexdigest()[:16]


class OAuthState(BaseModel):
    """Signed round-trip state. Binds mode plus nonce without server storage."""

    model_config = ConfigDict(frozen=True)

    nonce: str = Field(min_length=1, description="One-use random bound to the ID token.")
    mode: str = Field(description="signin, signup, or link.")
    operator_id: str = Field(min_length=1, description="Operator the flow resolves.")
    issued_at: str = Field(description="UTC mint time, ISO format.")
    expires_at: str = Field(description="UTC expiry, ISO format.")


def _state_mac(body: str, secret: bytes) -> str:
    """HMAC-SHA256 over the state body, hex encoded."""
    return hmac.new(secret, b"oauth-state|" + body.encode("ascii"), hashlib.sha256).hexdigest()


def mint_oauth_state(
    mode: str, secret: bytes, operator_id: str, ttl_s: int = 600
) -> tuple[str, str]:
    """Mint (state, nonce) for the provider round trip. State is HMAC-signed."""
    moment = datetime.now(UTC)
    nonce = base64.urlsafe_b64encode(os.urandom(16)).decode("ascii").rstrip("=")
    payload = {
        "kind": "oauth",
        "nonce": nonce,
        "mode": mode,
        "operator_id": operator_id,
        "issued_at": moment.isoformat(),
        "expires_at": (moment + timedelta(seconds=ttl_s)).isoformat(),
    }
    body = (
        base64.urlsafe_b64encode(json.dumps(payload, separators=(",", ":")).encode())
        .decode("ascii")
        .rstrip("=")
    )
    return f"{body}.{_state_mac(body, secret)}", nonce


def validate_oauth_state(token: str, secret: bytes) -> OAuthState | None:
    """Validate round-trip state. None on forgery, expiry, or bad shape."""
    try:
        body, _, sig = token.partition(".")
        if not body or not sig:
            return None
        if not hmac.compare_digest(sig, _state_mac(body, secret)):
            return None
        payload = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
    except (ValueError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict) or payload.get("kind") != "oauth":
        return None
    try:
        expires_at = datetime.fromisoformat(str(payload["expires_at"]))
        if expires_at.tzinfo is None or expires_at <= datetime.now(UTC):
            return None
        return OAuthState(
            nonce=str(payload["nonce"]),
            mode=str(payload["mode"]),
            operator_id=str(payload["operator_id"]),
            issued_at=str(payload.get("issued_at", "")),
            expires_at=str(payload["expires_at"]),
        )
    except (ValueError, KeyError):
        return None


__all__ = [
    "IdClaims",
    "JwksCache",
    "OAuthState",
    "SsoConfig",
    "SsoError",
    "exchange_code",
    "fetch_jwks",
    "jwks_thumbprint",
    "login_url",
    "mint_oauth_state",
    "validate_id_token",
    "validate_oauth_state",
]
