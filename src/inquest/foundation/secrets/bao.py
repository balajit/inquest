"""OpenBao KV backend. HTTP only, typed failures, never logs secrets.

The client owns no credentials: the token arrives per call from config and is
used only in the auth header. Absence (404) is a miss, never an error; every
other failure is a typed BaoError so callers fail closed.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import httpx
from pydantic import Field, SecretStr
from pydantic_settings import SettingsConfigDict

from inquest.foundation.config.config import InquestBaseSettings
from inquest.foundation.logging import get_logger
from inquest.foundation.telemetry import timed, traced

logger = get_logger(__name__)


class BaoConfig(InquestBaseSettings):
    """How to reach OpenBao. Empty addr or missing token means not configured."""

    model_config = SettingsConfigDict(env_prefix="INQUEST_BAO_", frozen=True, extra="forbid")

    addr: str = Field(default="", description="Bao base URL, e.g. http://127.0.0.1:5772.")
    token: SecretStr | None = Field(default=None, description="Token for KV reads and writes.")
    mount: str = Field(default="secret", description="KV v2 mount holding tenant secrets.")
    timeout_s: float = Field(default=5.0, gt=0, description="Per-request deadline.")

    @property
    def configured(self) -> bool:
        """True when an addr and a non-blank token are present. Touches no logs."""
        if not self.addr.strip():
            return False
        if self.token is None:
            return False
        return bool(self.token.get_secret_value().strip())


class BaoError(Exception):
    """Bao failed. Paths only, never values."""


class BaoNotConfigured(BaoError):
    """No addr or token. A boot or environment gap, not a miss."""


class BaoAuthFailed(BaoError):
    """Bao refused the token. Rotate the token, never retry the secret."""


class BaoUnavailable(BaoError):
    """Bao unreachable, timed out, or answered unexpectedly. Never a miss."""


def _kv_data_url(config: BaoConfig, path: str) -> str:
    """Data endpoint for one KV v2 path."""
    return f"{config.addr.rstrip('/')}/v1/{config.mount.strip('/')}/data/{path}"


def _kv_metadata_url(config: BaoConfig, path: str) -> str:
    """Metadata endpoint: deleting it destroys every version of the path."""
    return f"{config.addr.rstrip('/')}/v1/{config.mount.strip('/')}/metadata/{path}"


class BaoKvClient:
    """Async KV v2 client over a caller-owned httpx client. No I/O at build."""

    def __init__(self, client: httpx.AsyncClient, config: BaoConfig) -> None:
        self._client = client
        self._config = config

    @property
    def config(self) -> BaoConfig:
        """The wiring this client was built with. Introspection only."""
        return self._config

    def _require_configured(self) -> BaoConfig:
        """Fail closed before any I/O when addr or token is missing."""
        if not self._config.configured:
            raise BaoNotConfigured("bao addr/token missing")
        return self._config

    def _auth_headers(self, config: BaoConfig) -> dict[str, str]:
        """Vault-compatible token header. Material stays out of logs."""
        token = config.token
        assert token is not None
        return {"X-Vault-Token": token.get_secret_value()}

    @traced("secrets.bao.put")
    @timed("secrets.bao.put")
    async def put_secret(self, path: str, data: Mapping[str, str]) -> None:
        """Write one KV version. Overwrites are idempotent by path."""
        config = self._require_configured()
        logger.debug("bao kv write requested path=%s fields=%d", path, len(data))
        try:
            response = await self._client.put(
                _kv_data_url(config, path),
                headers=self._auth_headers(config),
                json={"data": dict(data)},
                timeout=httpx.Timeout(self._config.timeout_s),
            )
            response.raise_for_status()
        except httpx.TimeoutException as exc:
            logger.warning("bao kv write timed out path=%s", path, exc_info=True)
            raise BaoUnavailable(f"bao write timed out: {path}") from exc
        except httpx.ConnectError as exc:
            logger.warning("bao kv write unreachable path=%s", path, exc_info=True)
            raise BaoUnavailable(f"bao unreachable: {path}") from exc
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            if status in (401, 403):
                logger.warning(
                    "bao kv write refused path=%s status=%d", path, status, exc_info=True
                )
                raise BaoAuthFailed(f"bao refused token: {path}") from exc
            logger.warning("bao kv write failed path=%s status=%d", path, status, exc_info=True)
            raise BaoUnavailable(f"bao write failed status={status}: {path}") from exc
        except httpx.HTTPError as exc:
            logger.warning("bao kv write failed path=%s", path, exc_info=True)
            raise BaoUnavailable(f"bao write failed: {path}") from exc
        logger.info("bao kv write completed path=%s", path)

    @traced("secrets.bao.get")
    @timed("secrets.bao.get")
    async def get_secret(self, path: str) -> dict[str, str] | None:
        """Read the latest KV version. None when the path was never written."""
        config = self._require_configured()
        logger.debug("bao kv read requested path=%s", path)
        try:
            response = await self._client.get(
                _kv_data_url(config, path),
                headers=self._auth_headers(config),
                timeout=httpx.Timeout(self._config.timeout_s),
            )
            if response.status_code == 404:
                return None
            response.raise_for_status()
        except httpx.TimeoutException as exc:
            logger.warning("bao kv read timed out path=%s", path, exc_info=True)
            raise BaoUnavailable(f"bao read timed out: {path}") from exc
        except httpx.ConnectError as exc:
            logger.warning("bao kv read unreachable path=%s", path, exc_info=True)
            raise BaoUnavailable(f"bao unreachable: {path}") from exc
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            if status in (401, 403):
                logger.warning("bao kv read refused path=%s status=%d", path, status, exc_info=True)
                raise BaoAuthFailed(f"bao refused token: {path}") from exc
            logger.warning("bao kv read failed path=%s status=%d", path, status, exc_info=True)
            raise BaoUnavailable(f"bao read failed status={status}: {path}") from exc
        except httpx.HTTPError as exc:
            logger.warning("bao kv read failed path=%s", path, exc_info=True)
            raise BaoUnavailable(f"bao read failed: {path}") from exc
        payload: Any = response.json()
        data = payload.get("data", {}).get("data") if isinstance(payload, dict) else None
        if not isinstance(data, dict) or not all(
            isinstance(key, str) and isinstance(value, str) for key, value in data.items()
        ):
            logger.warning("bao kv read unexpected shape path=%s", path)
            raise BaoUnavailable(f"bao unexpected response shape: {path}")
        logger.info("bao kv read completed path=%s fields=%d", path, len(data))
        return dict(data)

    @traced("secrets.bao.delete")
    @timed("secrets.bao.delete")
    async def delete_secret(self, path: str) -> None:
        """Destroy every version of one path. Absence is success (idempotent)."""
        config = self._require_configured()
        logger.debug("bao kv delete requested path=%s", path)
        try:
            response = await self._client.delete(
                _kv_metadata_url(config, path),
                headers=self._auth_headers(config),
                timeout=httpx.Timeout(self._config.timeout_s),
            )
            if response.status_code == 404:
                logger.info("bao kv delete completed path=%s absent=true", path)
                return
            response.raise_for_status()
        except httpx.TimeoutException as exc:
            logger.warning("bao kv delete timed out path=%s", path, exc_info=True)
            raise BaoUnavailable(f"bao delete timed out: {path}") from exc
        except httpx.ConnectError as exc:
            logger.warning("bao kv delete unreachable path=%s", path, exc_info=True)
            raise BaoUnavailable(f"bao unreachable: {path}") from exc
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            if status in (401, 403):
                logger.warning(
                    "bao kv delete refused path=%s status=%d", path, status, exc_info=True
                )
                raise BaoAuthFailed(f"bao refused token: {path}") from exc
            logger.warning("bao kv delete failed path=%s status=%d", path, status, exc_info=True)
            raise BaoUnavailable(f"bao delete failed status={status}: {path}") from exc
        except httpx.HTTPError as exc:
            logger.warning("bao kv delete failed path=%s", path, exc_info=True)
            raise BaoUnavailable(f"bao delete failed: {path}") from exc
        logger.info("bao kv delete completed path=%s", path)


__all__ = [
    "BaoAuthFailed",
    "BaoConfig",
    "BaoError",
    "BaoKvClient",
    "BaoNotConfigured",
    "BaoUnavailable",
]
