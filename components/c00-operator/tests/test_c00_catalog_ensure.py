"""C00 catalog ensure: mined kinds become stub rows, never overwrites."""

from __future__ import annotations

import asyncio

from inquest.operator.datasources import TenantDatasource, ensure_catalog_entries
from tests.doubles.operator_ports import FakeDatasourceCatalog


def _catalog(*rows: TenantDatasource) -> FakeDatasourceCatalog:
    catalog = FakeDatasourceCatalog()
    for row in rows:
        catalog.rows[(row.tenant_id, row.datasource_id)] = row
    return catalog


async def _ensure(catalog: FakeDatasourceCatalog, *kinds: str) -> tuple[list[str], list[str]]:
    return await ensure_catalog_entries(catalog, "t", tuple(kinds))


def test_ensures_supported_kinds_as_unverified_stubs() -> None:
    """Oracle and postgres kinds gain rows; verified stays False."""
    catalog = _catalog()
    ensured, skipped = asyncio.run(_ensure(catalog, "oracle", "postgresql"))
    assert ensured == ["oracle", "postgresql"]
    assert skipped == []
    stored = asyncio.run(catalog.get("t", "oracle"))
    assert stored is not None
    assert stored.dialect == "oracle"
    assert stored.verified is False
    assert stored.credential == ""
    assert stored.schemas == ()


def test_skips_unsupported_kinds() -> None:
    """Kinds without adapters never become catalog rows."""
    catalog = _catalog()
    ensured, skipped = asyncio.run(_ensure(catalog, "mongodb", "redis", "mysql"))
    assert ensured == []
    assert skipped == ["mongodb", "mysql", "redis"]
    assert asyncio.run(catalog.list_for_tenant("t")) == []


def test_never_overwrites_existing_rows() -> None:
    """Curated credentials and schemas survive later captures."""
    curated = TenantDatasource(
        tenant_id="t",
        datasource_id="oracle",
        dialect="oracle",
        credential="db-reader",
        schemas=("billing",),
        verified=True,
    )
    catalog = _catalog(curated)
    ensured, skipped = asyncio.run(_ensure(catalog, "oracle"))
    assert ensured == []
    assert skipped == []
    assert asyncio.run(catalog.get("t", "oracle")) == curated


def test_empty_kinds_ensure_nothing() -> None:
    """No mined kinds means no writes and no skips."""
    catalog = _catalog()
    assert asyncio.run(_ensure(catalog)) == ([], [])


def test_list_failure_skips_everything() -> None:
    """A catalog read fault fails closed to all-skipped, never raises."""

    class Broken:
        async def list_for_tenant(self, tenant_id: str) -> list[TenantDatasource]:
            raise RuntimeError("db down")

        async def put(self, entry: TenantDatasource) -> TenantDatasource:
            raise AssertionError("must not write on list failure")

    ensured, skipped = asyncio.run(ensure_catalog_entries(Broken(), "t", ("oracle",)))
    assert ensured == []
    assert skipped == ["oracle"]


def test_ensure_named_creates_verbatim_rows_with_scope() -> None:
    """Verbatim names become rows; the parsed database seeds approved schemas."""
    import asyncio

    from inquest.operator.datasources import ensure_named_entries

    catalog = _catalog()
    ensured, skipped = asyncio.run(
        ensure_named_entries(
            catalog,
            "t",
            (("acme.billing.DataSource", "oracle", "BILLING"), ("acme.cache", "redis", "")),
        )
    )
    assert ensured == ["acme.billing.DataSource"]
    assert skipped == ["acme.cache"]
    stored = asyncio.run(catalog.get("t", "acme.billing.DataSource"))
    assert stored is not None
    assert stored.dialect == "oracle"
    assert stored.schemas == ("BILLING",)
    assert stored.verified is False


def test_split_auth_extracts_login_only() -> None:
    """Userinfo splits off; tokens without @ have no separable login."""
    from inquest.operator.datasources import split_auth

    assert split_auth("postgresql+asyncpg://app:s3cret@db.internal:5432/billing") == "app:s3cret"
    assert split_auth("u:p") == "u:p"
    assert split_auth("gho_tokenwithoutat") is None
    assert split_auth("") is None


def test_resolve_dsn_prefers_row_endpoint() -> None:
    """Row host wins; the credential supplies only the login."""
    from inquest.operator.datasources import resolve_dsn

    entry = TenantDatasource(
        tenant_id="t",
        datasource_id="billing",
        dialect="oracle",
        credential="db-reader",
        host="db.internal",
        port="1521",
        database="BILLING",
    )
    dsn = resolve_dsn(entry, b"oracle+oracledb://app:s3cret@other-host:9999/OTHER")
    assert dsn == b"oracle+oracledb://app:s3cret@db.internal:1521/BILLING"


def test_resolve_dsn_falls_back_to_credential() -> None:
    """Legacy rows without endpoints use the credential DSN unchanged."""
    from inquest.operator.datasources import resolve_dsn

    entry = TenantDatasource(tenant_id="t", datasource_id="billing")
    raw = b"postgresql+asyncpg://app:s3cret@db.internal:5432/billing"
    assert resolve_dsn(entry, raw) == raw


def test_resolve_dsn_fails_closed_without_login() -> None:
    """Endpoint plus login-less credential cannot build a DSN."""
    from inquest.operator.datasources import resolve_dsn

    entry = TenantDatasource(
        tenant_id="t", datasource_id="billing", dialect="oracle", host="db.internal"
    )
    assert resolve_dsn(entry, b"gho_tokenwithoutat") is None


def test_resolve_dsn_keeps_tcps_tail_for_oracle() -> None:
    """Split oracle TCPS rows rebuild the tail the edit form speaks."""
    from inquest.operator.datasources import resolve_dsn

    entry = TenantDatasource(
        tenant_id="t",
        datasource_id="billing",
        dialect="oracle",
        credential="db-reader",
        host="db.internal",
        port="1575",
        database="SVC",
        tcps=True,
    )
    raw = b"oracle+oracledb://app:s3cret@other-host:1521/OTHER?protocol=tcps&ssl_server_dn_match=false"
    assert resolve_dsn(entry, raw) == (
        b"oracle+oracledb://app:s3cret@db.internal:1575/SVC?protocol=tcps&ssl_server_dn_match=false"
    )


def test_resolve_dsn_omits_tail_without_tcps() -> None:
    """Plain oracle rows and postgres rows never gain a query tail."""
    from inquest.operator.datasources import resolve_dsn

    plain = TenantDatasource(
        tenant_id="t",
        datasource_id="billing",
        dialect="oracle",
        host="db.internal",
        port="1521",
        database="SVC",
    )
    assert resolve_dsn(plain, b"oracle+oracledb://app:s3cret@other:1521/OTHER") == (
        b"oracle+oracledb://app:s3cret@db.internal:1521/SVC"
    )
    pg = TenantDatasource(
        tenant_id="t",
        datasource_id="billing",
        host="db.internal",
        port="5432",
        database="billing",
        tcps=True,
    )
    assert resolve_dsn(pg, b"postgresql+asyncpg://app:s3cret@other:5432/other") == (
        b"postgresql+asyncpg://app:s3cret@db.internal:5432/billing"
    )


def test_resolve_connection_prefers_row() -> None:
    """Display reads the row endpoint when set, else the credential DSN."""
    from inquest.operator.datasources import resolve_connection

    entry = TenantDatasource(
        tenant_id="t", datasource_id="b", host="db.internal", port="5432", database="b", tcps=True
    )
    assert resolve_connection(entry, b"postgresql+asyncpg://x@y:1/z") == (
        "db.internal",
        "5432",
        "b",
        True,
    )
    legacy = TenantDatasource(tenant_id="t", datasource_id="b")
    assert resolve_connection(legacy, b"postgresql+asyncpg://app:s@h:5433/d?x=1") == (
        "h",
        "5433",
        "d",
        False,
    )
    assert resolve_connection(legacy, None) is None
    assert resolve_connection(legacy, b"not-a-dsn") is None
