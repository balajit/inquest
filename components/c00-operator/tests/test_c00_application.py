"""C00 application tests: validation findings, union helper, stored round-trip."""

from __future__ import annotations

import asyncio

from inquest.foundation.persistence import DatabaseName, EnginePool
from inquest.foundation.persistence.core.base import MetadataBase
from inquest.operator.applications import (
    ApplicationProfile,
    union_services,
    validate_application,
    validate_repo_datasources,
)
from inquest.operator.model import Tenant
from inquest.operator.persistence.stores import DbApplicationStore, DbTenantStore
from inquest.registry.assembly import onboard_repository
from inquest.registry.model import RepositoryDetails


class _Repos:
    """Scripted resolver. Known roots answer services; unknown answers None."""

    def __init__(self, rows: dict[str, tuple[str, ...]]) -> None:
        self._rows = rows

    async def repo_services(self, repo_root: str) -> tuple[str, ...] | None:
        return self._rows.get(repo_root)


def _profile(**overrides: object) -> ApplicationProfile:
    fields: dict[str, object] = {
        "tenant_id": "acme-shop",
        "name": "checkout",
        "repos": ("shop/checkout",),
        "services": ("checkout-handler",),
        "owner_team": "checkout",
        "contact": "checkout-team",
    }
    fields.update(overrides)
    return ApplicationProfile(**fields)  # type: ignore[arg-type]


def test_validate_accepts_covered_union() -> None:
    """Asserted services inside the repo union pass clean."""

    async def scenario() -> None:
        findings = await validate_application(
            _profile(), _Repos({"shop/checkout": ("checkout-handler",)})
        )
        assert findings == ()

    asyncio.run(scenario())


def test_validate_matches_services_case_insensitively() -> None:
    """offers-service is served by OffersService: spelling never invents."""
    repos = _Repos({"shop/checkout": ("OffersService",)})

    async def scenario() -> None:
        findings = await validate_application(_profile(services=("offers-service",)), repos)
        assert [finding.code for finding in findings] == []

    asyncio.run(scenario())


def test_validate_derives_services_from_repos() -> None:
    """Mined repo services satisfy the profile: nothing to restate."""
    repos = _Repos({"shop/checkout": ("OffersService",)})

    async def scenario() -> None:
        findings = await validate_application(_profile(services=()), repos)
        assert [finding.code for finding in findings] == []

    asyncio.run(scenario())


def test_validate_still_fails_when_nothing_known() -> None:
    """No asserted services and no mined union is still an error."""
    repos = _Repos({"shop/checkout": ()})

    async def scenario() -> None:
        findings = await validate_application(_profile(services=()), repos)
        assert [finding.code for finding in findings] == ["no-services"]

    asyncio.run(scenario())


def test_validate_fails_invention() -> None:
    """Unknown repos and unserved services are errors, never warnings."""
    repos = _Repos({"shop/checkout": ("checkout-handler",)})

    async def scenario() -> list[str]:
        unknown = await validate_application(_profile(repos=("shop/ghost",)), repos)
        invented = await validate_application(_profile(services=("ghost-service",)), repos)
        return [finding.code for finding in (*unknown, *invented)]

    assert asyncio.run(scenario()) == [
        "unknown-repo",
        "invented-service",
        "invented-service",
    ]


def test_validate_warns_on_missing_owner() -> None:
    """Missing owner details warn: reviewable, never blocking at this layer."""

    async def scenario() -> None:
        findings = await validate_application(
            _profile(owner_team="", contact=""),
            _Repos({"shop/checkout": ("checkout-handler",)}),
        )
        assert [finding.code for finding in findings] == ["no-owner"]
        assert all(finding.severity == "warning" for finding in findings)

    asyncio.run(scenario())


def test_union_services_sorts_and_dedups() -> None:
    """Union helper is deterministic for review display."""
    assert union_services((("a", ("x", "y")), ("b", ("y", "z")))) == ("x", "y", "z")


def _pool() -> EnginePool:
    return EnginePool(
        metadata_dsn="sqlite+aiosqlite:///:memory:",
        investigations_dsn="sqlite+aiosqlite:///:memory:",
    )


def test_application_round_trips() -> None:
    """Applications persist per tenant; natural keys upsert."""

    async def scenario() -> None:
        pool = _pool()
        try:
            async with pool.engine(DatabaseName.METADATA).begin() as conn:
                await conn.run_sync(MetadataBase.metadata.create_all)
            await DbTenantStore(pool).create(Tenant(tenant_id="acme-shop", operator_id="op-1"))
            store = DbApplicationStore(pool)
            await store.put(_profile())
            fetched = await store.get("acme-shop", "checkout")
            assert fetched is not None and fetched.services == ("checkout-handler",)
            assert fetched.systems == ()
            assert (await store.get("acme-shop", "missing")) is None
            assert [row.name for row in await store.list_for_tenant("acme-shop")] == ["checkout"]
            await store.put(_profile(services=("checkout-handler", "checkout-api")))
            assert (await store.get("acme-shop", "checkout")).services == (  # type: ignore[union-attr]
                "checkout-handler",
                "checkout-api",
            )
        finally:
            await pool.dispose()

    asyncio.run(scenario())


def _binding(
    datasource_id: str = "billing",
    schemas: str = "public,private",
    verified: str = "true",
) -> dict[str, str]:
    return {
        "datasource_id": datasource_id,
        "dialect": "postgresql",
        "credential": "db-token",
        "schemas": schemas,
        "tables": "",
        "verified": verified,
    }


def _repo_row(
    root: str = "shop/checkout",
    schemas: dict[str, list[str]] | None = None,
    ignored: tuple[str, ...] = (),
    datasources: tuple[str, ...] = ("billing",),
) -> RepositoryDetails:
    return onboard_repository(
        "acme-shop",
        root,
        root.split("/")[-1],
        ("checkout-handler",),
        datasources,
        "",
        datasource_schemas=schemas or {},
        ignored_findings=ignored,
    )


def test_validate_repo_datasources_accepts_bound() -> None:
    """Claims inside an approved binding scope pass clean."""
    findings = validate_repo_datasources(
        [_binding()], {"shop/checkout": _repo_row(schemas={"billing": ["public"]})}
    )
    assert findings == ()


def test_validate_repo_datasources_rejects_unbound_and_scope() -> None:
    """Unknown datasources and out-of-scope schemas are errors."""
    findings = validate_repo_datasources(
        [_binding()],
        {
            "shop/a": _repo_row("shop/a", {"ghost-db": ["public"]}),
            "shop/b": _repo_row("shop/b", {"billing": ["secret"]}),
        },
    )
    assert [(finding.code, finding.severity) for finding in findings] == [
        ("unbound-datasource", "error"),
        ("schema-not-approved", "error"),
    ]


def test_validate_repo_datasources_honors_ignore_and_empty_scope() -> None:
    """Explicit ignores skip; empty approved scope restricts nothing."""
    findings = validate_repo_datasources(
        [_binding(schemas="")],
        {
            "shop/a": _repo_row(
                "shop/a", {"ghost-db": ["public"]}, ignored=("unbound-datasource",)
            ),
            "shop/b": _repo_row("shop/b", {"billing": ["anything"]}),
        },
    )
    assert findings == ()


def test_validate_repo_datasources_skips_bad_bindings() -> None:
    """Unparseable bindings fail at binding validation, never here."""
    findings = validate_repo_datasources(
        [{"datasource_id": ""}], {"shop/a": _repo_row("shop/a", {"db": ["public"]})}
    )
    assert [finding.code for finding in findings] == [
        "unbound-datasource",
        "unbound-datasource",
    ]


def test_validate_repo_datasources_checks_association_without_schemas() -> None:
    """Schemas stay optional: a bound association with no claims passes clean."""
    findings = validate_repo_datasources([_binding()], {"shop/a": _repo_row("shop/a")})
    assert findings == ()


def test_validate_repo_datasources_rejects_unbound_association() -> None:
    """An associated-but-unknown datasource fails even with no schema claims."""
    findings = validate_repo_datasources(
        [_binding()], {"shop/a": _repo_row("shop/a", datasources=("ghost-db",))}
    )
    assert [(finding.code, finding.severity) for finding in findings] == [
        ("unbound-datasource", "error")
    ]


def test_validate_repo_datasources_accepts_multiple_datasources() -> None:
    """One repo may associate to several bound datasources, schemas optional."""
    findings = validate_repo_datasources(
        [_binding(), _binding(datasource_id="ledger")],
        {"shop/a": _repo_row("shop/a", datasources=("billing", "ledger"))},
    )
    assert findings == ()
