"""Read-only GitHub access. GET only; writes are unrepresentable here.

The client verifies tokens (credential probe), lists visible orgs, and
enumerates repos per org with pagination caps. Every call carries an
explicit timeout; failures are typed misses, never hangs. Tokens arrive
per call as SecretStr and are never stored or logged.
"""

from __future__ import annotations

import httpx
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from inquest.foundation.logging import get_logger
from inquest.foundation.telemetry import timed, traced

logger = get_logger(__name__)

_DEFAULT_API = "https://api.github.com"
_DEFAULT_TIMEOUT_S = 30.0
_DEFAULT_PAGE_SIZE = 100
_DEFAULT_MAX_PAGES = 10
"""Enumeration bound: at most 1000 repos per org, truncated with a count."""


class GitHubIdentity(BaseModel):
    """What a token proves. No secret material, only its shape."""

    model_config = ConfigDict(frozen=True)

    login: str = Field(description="Authenticated username.")
    scopes: tuple[str, ...] = Field(default=(), description="OAuth scopes observed.")
    rate_limit_remaining: int = Field(default=-1, ge=-1, description="Remaining calls.")


class GitHubOrg(BaseModel):
    """One visible org. Names only; membership details stay server-side."""

    model_config = ConfigDict(frozen=True)

    login: str = Field(description="Org login.")


class GitHubRepo(BaseModel):
    """One visible repo. Identity plus default branch, never contents."""

    model_config = ConfigDict(frozen=True)

    full_name: str = Field(description="org/repo.")
    remote_id: str = Field(default="", description="Provider repo id, transfer-stable.")
    default_branch: str = Field(default="", description="Default branch name.")
    private: bool = Field(default=False, description="Visibility flag.")


class GitHubError(ValueError):
    """Typed GitHub failure. Carries status class, never bodies or tokens."""


class GitHubClient:
    """Read-only GitHub API client. Token per call, never retained."""

    def __init__(
        self,
        client: httpx.AsyncClient | None = None,
        api_base: str = _DEFAULT_API,
        timeout_s: float = _DEFAULT_TIMEOUT_S,
    ) -> None:
        self._client = client or httpx.AsyncClient()
        self._api_base = api_base.rstrip("/")
        self._timeout_s = timeout_s

    def _headers(self, token: SecretStr) -> dict[str, str]:
        """Authorization header built per call, never persisted.

        An empty token sends no Authorization header, so public resources
        stay reachable without a credential. Anything else authenticates.
        """
        headers = {
            "accept": "application/vnd.github+json",
            "x-github-api-version": "2022-11-28",
        }
        if token.get_secret_value():
            headers["authorization"] = f"Bearer {token.get_secret_value()}"
        return headers

    @traced("operator.github.verify")
    @timed("operator.github.verify")
    async def verify_token(self, token: SecretStr) -> GitHubIdentity:
        """Prove the token: who it is, which scopes it carries. GET only."""
        try:
            response = await self._client.get(
                f"{self._api_base}/user",
                headers=self._headers(token),
                timeout=self._timeout_s,
            )
            rate_response = await self._client.get(
                f"{self._api_base}/rate_limit",
                headers=self._headers(token),
                timeout=self._timeout_s,
            )
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            raise GitHubError("github unreachable") from exc
        if response.status_code == 401:
            raise GitHubError("github rejected the token")
        if response.status_code != 200:
            raise GitHubError(f"github refused verification: {response.status_code}")
        body = response.json()
        scopes = response.headers.get("x-oauth-scopes", "")
        remaining = -1
        if rate_response.status_code == 200:
            try:
                remaining = int(
                    rate_response.json().get("resources", {}).get("core", {}).get("remaining", -1)
                )
            except (ValueError, TypeError, AttributeError):
                remaining = -1
        logger.debug("github token verified login-set=%s", bool(body.get("login")))
        return GitHubIdentity(
            login=str(body.get("login", "")),
            scopes=tuple(part.strip() for part in scopes.split(",") if part.strip()),
            rate_limit_remaining=remaining,
        )

    async def _paged(self, token: SecretStr, path: str) -> tuple[list[dict[str, object]], bool]:
        """One paginated listing. Returns rows plus a truncation flag."""
        rows: list[dict[str, object]] = []
        url: str | None = f"{self._api_base}{path}?per_page={_DEFAULT_PAGE_SIZE}"
        truncated = False
        for _ in range(_DEFAULT_MAX_PAGES):
            if url is None:
                break
            try:
                response = await self._client.get(
                    url, headers=self._headers(token), timeout=self._timeout_s
                )
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                raise GitHubError("github unreachable") from exc
            if response.status_code == 401:
                raise GitHubError("github rejected the token")
            if response.status_code != 200:
                raise GitHubError(f"github listing failed: {response.status_code}")
            payload = response.json()
            if isinstance(payload, list):
                rows.extend(item for item in payload if isinstance(item, dict))
            url = self._next_link(response.headers.get("link", ""))
            if url is not None and len(rows) >= _DEFAULT_PAGE_SIZE * _DEFAULT_MAX_PAGES:
                truncated = True
                break
        else:
            truncated = url is not None
        return rows, truncated

    @staticmethod
    def _next_link(link_header: str) -> str | None:
        """Follow rel=next pagination links. Anything else stops the walk."""
        for part in link_header.split(","):
            segments = [segment.strip() for segment in part.split(";")]
            if len(segments) == 2 and segments[1] == 'rel="next"':
                url = segments[0].strip()
                if url.startswith("<") and url.endswith(">"):
                    return url[1:-1]
        return None

    @traced("operator.github.orgs")
    @timed("operator.github.orgs")
    async def list_orgs(self, token: SecretStr) -> tuple[tuple[GitHubOrg, ...], bool]:
        """Orgs the token can see. Names only, capped and counted."""
        rows, truncated = await self._paged(token, "/user/orgs")
        orgs = tuple(
            GitHubOrg(login=str(item.get("login", ""))) for item in rows if item.get("login")
        )
        logger.debug("github orgs listed count=%d truncated=%s", len(orgs), truncated)
        return orgs, truncated

    @traced("operator.github.repos")
    @timed("operator.github.repos")
    async def list_repos(self, token: SecretStr, org: str) -> tuple[tuple[GitHubRepo, ...], bool]:
        """Repos under one org. Identity plus branch, never contents."""
        rows, truncated = await self._paged(token, f"/orgs/{org}/repos")
        repos = tuple(
            GitHubRepo(
                full_name=str(item.get("full_name", "")),
                remote_id=str(item.get("id", "")),
                default_branch=str(item.get("default_branch", "")),
                private=bool(item.get("private", False)),
            )
            for item in rows
            if item.get("full_name")
        )
        logger.debug(
            "github repos listed org-set=%s count=%d truncated=%s",
            bool(org),
            len(repos),
            truncated,
        )
        return repos, truncated


__all__ = ["GitHubClient", "GitHubError", "GitHubIdentity", "GitHubOrg", "GitHubRepo"]
