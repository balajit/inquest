"""Tenant datasource catalog. Shared definitions, like tokens.

One row names a reachable store: dialect, credential reference, approved
scope, verified flag. Profiles bind by datasource_id; repos claim schemas
per datasource. Secrets stay in the credential store, never here.
"""

from __future__ import annotations

from typing import Literal, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field

from inquest.foundation.logging import get_logger
from inquest.foundation.telemetry import timed, traced
from inquest.runtime.db import dsn_connection_metadata

logger = get_logger(__name__)

SUPPORTED_MINED_DIALECTS: tuple[str, ...] = ("postgresql", "oracle")
"""Mined kinds the catalog can speak. Others stay claims until adapters exist."""


@runtime_checkable
class DatasourceCatalogPort(Protocol):
    """The catalog surface ensure needs. Duck-typed at the boundary."""

    async def list_for_tenant(self, tenant_id: str) -> list[TenantDatasource]: ...
    async def put(self, entry: TenantDatasource) -> TenantDatasource: ...


class TenantDatasource(BaseModel):
    """One shared datasource definition. Names only, never secrets.

    Endpoint (host/port/database) and auth (credential reference) are
    separate concerns: one user grant can serve many databases, and one
    database keeps its address when the grant rotates. Empty host means
    legacy: the connection is parsed out of the credential DSN instead.
    """

    model_config = ConfigDict(frozen=True)

    tenant_id: str = Field(min_length=1, description="Owning tenant, always enforced.")
    datasource_id: str = Field(min_length=1, description="Shared name repos claim.")
    dialect: Literal["postgresql", "oracle"] = Field(
        default="postgresql", description="Catalog adapter that reflects this source."
    )
    credential: str = Field(default="", description="Credential-store name, not the secret.")
    host: str = Field(default="", description="Database host; empty defers to the credential DSN.")
    port: str = Field(default="", description="Database port; empty defers to the credential DSN.")
    database: str = Field(default="", description="Database or service name; empty defers.")
    tcps: bool = Field(default=False, description="True when the endpoint requires TLS.")
    schemas: tuple[str, ...] = Field(default=(), description="Approved schemas.")
    tables: tuple[str, ...] = Field(default=(), description="Approved tables.")
    verified: bool = Field(default=False, description="True after a passing probe.")
    stats_polling_disabled: bool = Field(
        default=False, description="True opts out of the hourly stats poller."
    )


_DSN_SCHEMES: dict[str, str] = {"postgresql": "postgresql+asyncpg", "oracle": "oracle+oracledb"}
"""Driver schemes for built DSNs. Closed to the catalog dialects."""


def split_auth(plaintext: str) -> str | None:
    """Login part of a stored secret. None when it carries no userinfo.

    Accepts full DSNs (scheme://user:pass@host/...), bare user:pass
    values, and rejects tokens or bare hosts that name no login.
    """
    text = (plaintext or "").strip()
    had_scheme = "://" in text
    if had_scheme:
        _, _, text = text.partition("://")
    authority = text.split("/", 1)[0]
    login, separator, _ = authority.rpartition("@")
    if separator:
        return login.strip() or None
    if not had_scheme and ":" in authority:
        return authority.strip() or None
    return None


def resolve_dsn(entry: TenantDatasource, plaintext: bytes) -> bytes | None:
    """Connection DSN for one definition. None when it cannot be built.

    An explicit row endpoint wins: the DSN is built from the row's
    host/port/database with the credential supplying only the login, so
    one user grant serves many databases. An oracle row with tcps keeps
    the TCPS tail the edit form speaks, or the live connect drops to
    plain TCP. Without a row host, the credential's own DSN is used
    unchanged (legacy rows).
    """
    secret = plaintext.decode("utf-8", errors="replace").strip()
    if not entry.host.strip():
        return plaintext
    login = split_auth(secret)
    if login is None:
        logger.warning(
            "catalog dsn has endpoint but no login tenant_id=%s datasource_id=%s",
            entry.tenant_id,
            entry.datasource_id,
        )
        return None
    scheme = _DSN_SCHEMES.get(entry.dialect)
    if scheme is None:
        return None
    host = entry.host.strip()
    port = entry.port.strip()
    database = entry.database.strip()
    target = f"{host}:{port}" if port else host
    path = f"/{database}" if database else ""
    tail = (
        "?protocol=tcps&ssl_server_dn_match=false"
        if entry.dialect == "oracle" and entry.tcps
        else ""
    )
    return f"{scheme}://{login}@{target}{path}{tail}".encode()


def resolve_connection(
    entry: TenantDatasource, plaintext: bytes | None
) -> tuple[str, str, str, bool] | None:
    """Display connection for one definition. Row endpoint wins when set.

    Falls back to parsing the credential DSN for legacy rows; unknown
    shapes read as None so the caller can refuse with a named error.
    """
    if entry.host.strip():
        return (
            entry.host.strip(),
            entry.port.strip(),
            entry.database.strip(),
            entry.tcps,
        )
    if plaintext is None:
        return None
    return dsn_connection_metadata(plaintext.decode("utf-8", errors="replace"))


@traced("operator.datasource.ensure")
@timed("operator.datasource.ensure")
async def ensure_catalog_entries(
    catalog: DatasourceCatalogPort,
    tenant_id: str,
    kinds: tuple[str, ...],
) -> tuple[list[str], list[str]]:
    """Ensure one catalog row per mined kind. Existing rows are never touched.

    Unsupported kinds (no catalog adapter yet) skip explicitly so the
    caller can record them; unverified stubs with empty scope invite the
    admin to complete them. Returns (ensured, skipped_unsupported).
    """
    logger.debug("catalog ensure requested tenant_id=%s kinds=%d", tenant_id, len(kinds))
    try:
        existing = {row.datasource_id for row in await catalog.list_for_tenant(tenant_id)}
    except Exception:
        logger.warning("catalog ensure list failed tenant_id=%s", tenant_id, exc_info=True)
        return [], sorted({kind for kind in kinds if kind})
    ensured: list[str] = []
    skipped: list[str] = []
    for kind in sorted(set(kinds)):
        if kind not in SUPPORTED_MINED_DIALECTS:
            skipped.append(kind)
            continue
        if kind in existing:
            continue
        try:
            dialect: Literal["postgresql", "oracle"] = (
                "postgresql" if kind == "postgresql" else "oracle"
            )
            await catalog.put(
                TenantDatasource(
                    tenant_id=tenant_id,
                    datasource_id=kind,
                    dialect=dialect,
                )
            )
            ensured.append(kind)
            existing.add(kind)
        except Exception:
            logger.warning(
                "catalog ensure put failed tenant_id=%s datasource_id=%s",
                tenant_id,
                kind,
                exc_info=True,
            )
            skipped.append(kind)
    logger.info(
        "catalog ensure finished tenant_id=%s ensured=%d skipped=%d",
        tenant_id,
        len(ensured),
        len(skipped),
    )
    return ensured, skipped


@traced("operator.datasource.ensure_named")
@timed("operator.datasource.ensure_named")
async def ensure_named_entries(
    catalog: DatasourceCatalogPort,
    tenant_id: str,
    names: tuple[tuple[str, str, str], ...],
) -> tuple[list[str], list[str]]:
    """Ensure one catalog row per verbatim discovered name. Never overwrites.

    Each entry is (name, dialect, database); unsupported dialects skip
    explicitly. The parsed database seeds the approved schemas so the admin
    sees scope, not just identity. Returns (ensured, skipped_unsupported).
    """
    logger.debug("catalog named ensure requested tenant_id=%s names=%d", tenant_id, len(names))
    try:
        existing = {row.datasource_id for row in await catalog.list_for_tenant(tenant_id)}
    except Exception:
        logger.warning("catalog ensure list failed tenant_id=%s", tenant_id, exc_info=True)
        return [], sorted({name for name, _, _ in names if name})
    ensured: list[str] = []
    skipped: list[str] = []
    for name, dialect, database in sorted({tuple(entry) for entry in names}):
        if not name or dialect not in SUPPORTED_MINED_DIALECTS:
            if name:
                skipped.append(name)
            continue
        if name in existing:
            continue
        try:
            kind: Literal["postgresql", "oracle"] = (
                "postgresql" if dialect == "postgresql" else "oracle"
            )
            await catalog.put(
                TenantDatasource(
                    tenant_id=tenant_id,
                    datasource_id=name,
                    dialect=kind,
                    schemas=(database,) if database else (),
                )
            )
            ensured.append(name)
            existing.add(name)
        except Exception:
            logger.warning(
                "catalog ensure put failed tenant_id=%s datasource_id=%s",
                tenant_id,
                name,
                exc_info=True,
            )
            skipped.append(name)
    logger.info(
        "catalog named ensure finished tenant_id=%s ensured=%d skipped=%d",
        tenant_id,
        len(ensured),
        len(skipped),
    )
    return ensured, skipped


__all__ = [
    "DatasourceCatalogPort",
    "SUPPORTED_MINED_DIALECTS",
    "TenantDatasource",
    "ensure_catalog_entries",
    "ensure_named_entries",
    "resolve_connection",
    "resolve_dsn",
    "split_auth",
]
