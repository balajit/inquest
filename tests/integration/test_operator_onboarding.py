"""Integration: full operator onboarding over HTTP against scratch PG databases.

Certifies the wired path end to end: signup bootstrap → signin branches →
tenant → users + grants → credentials → datasource define → verify (live
probe) → sweep submit + poll → app + repo capture (real git checkout) →
scan → PATCH associate + schemas → validate → key-tables (estate fallback),
plus the failure paths of the split sweep contract and the association rule.

Backends: scratch metadata/investigations/datasource databases on dev PG
(created and dropped; the module skips when CREATEDB is denied). Shared
staging state is never touched: probes and reflection run against the
scratch datasource database only. GitHub is a double; the clone double
materializes a REAL git checkout so scan/key-tables read real trees (real
network clone is already certified by test_org_capture_run).
"""

from __future__ import annotations

import asyncio
import secrets
import subprocess
import tempfile
import time
import uuid
from collections.abc import Iterator
from pathlib import Path
from urllib.parse import quote

import httpx
import pytest

PG_HOST = "127.0.0.1"
PG_PORT = 5552
PG_ADMIN_DB = "postgres"

ROOT_PASSWORD = "correct-horse-99-battery"
ADMIN_PASSWORD = "correct-horse-98-battery"
MEMBER_PASSWORD = "correct-horse-97-battery"


def _pg_env() -> tuple[str, str]:
    """Dev PG credentials. Env first, then the operator-local env file the
    server itself reads via INV_ENV_FILE, then the conftest hardcode."""
    import os

    user = os.environ.get("INQUEST_DEV_PG_USER", "")
    password = os.environ.get("INQUEST_DEV_PG_PASSWORD", "")
    if not user or not password:
        try:
            text = Path.home().joinpath("bin", "inv.env.local").read_text()
        except OSError:
            text = ""
        for line in text.splitlines():
            key, _, value = line.strip().partition("=")
            if key == "INQUEST_DEV_PG_USER" and not user:
                user = value.strip()
            elif key == "INQUEST_DEV_PG_PASSWORD" and not password:
                password = value.strip()
    return (user or "iap", password or "iap")


def _dsn(db: str) -> str:
    user, password = _pg_env()
    return f"postgresql+asyncpg://{user}:{quote(password, safe='')}@{PG_HOST}:{PG_PORT}/{db}"


@pytest.fixture(scope="module")
def scratch() -> Iterator[dict[str, str]]:
    """Scratch PG databases plus scratch tables. Everything dropped afterwards."""
    import pytest as _pytest

    suffix = uuid.uuid4().hex[:8]
    meta_db, inv_db, ds_db = (
        f"inquest_it_meta_{suffix}",
        f"inquest_it_inv_{suffix}",
        f"inquest_it_ds_{suffix}",
    )
    try:
        import asyncpg
    except ImportError:
        _pytest.skip("asyncpg is unavailable")

    async def _setup() -> None:
        user, password = _pg_env()
        try:
            conn = await asyncpg.connect(
                host=PG_HOST, port=PG_PORT, database=PG_ADMIN_DB, user=user, password=password
            )
        except Exception as exc:
            _pytest.skip(f"dev PG is unreachable: {exc}")
        try:
            for db in (meta_db, inv_db, ds_db):
                await conn.execute(f"CREATE DATABASE {db}")
        except Exception as exc:
            await conn.close()
            _pytest.skip(f"CREATEDB is denied on dev PG: {exc}")
        await conn.close()
        ds = await asyncpg.connect(
            host=PG_HOST, port=PG_PORT, database=ds_db, user=user, password=password
        )
        try:
            await ds.execute(
                "CREATE TABLE inquest_it_customers (id integer PRIMARY KEY, name text)"
            )
            await ds.execute(
                "CREATE TABLE inquest_it_orders "
                "(id integer PRIMARY KEY, customer_id integer, total integer)"
            )
            await ds.execute("INSERT INTO inquest_it_customers VALUES (1, 'acme')")
            await ds.execute("INSERT INTO inquest_it_orders VALUES (1, 1, 28000)")
        finally:
            await ds.close()

    asyncio.run(_setup())
    yield {"meta": meta_db, "inv": inv_db, "ds": ds_db}

    async def _teardown() -> None:
        user, password = _pg_env()
        import asyncpg as _asyncpg

        conn = await _asyncpg.connect(
            host=PG_HOST, port=PG_PORT, database=PG_ADMIN_DB, user=user, password=password
        )
        try:
            for db in (meta_db, inv_db, ds_db):
                await conn.execute(f"DROP DATABASE IF EXISTS {db} WITH (FORCE)")
        finally:
            await conn.close()

    asyncio.run(_teardown())


class _HealingClone:
    """Clone double that materializes a real git checkout at dest on clone."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    def clone(self, remote_url: str, dest, branch, token, timeout_s: float):  # noqa: ANN001, ANN202
        from pathlib import Path as _Path

        from inquest.runtime.git_clone import CloneResult

        self.calls.append(remote_url)
        root = _Path(dest)
        root.mkdir(parents=True, exist_ok=True)
        (root / "app.py").write_text("import os\n\nprint(os.getcwd())\n")
        (root / "application.properties").write_text(
            "spring.datasource.url=jdbc:postgresql://db:5432/shop\n"
        )
        (root / "pom.xml").write_text("<project><artifactId>shop</artifactId></project>")
        subprocess.run(["git", "init"], cwd=root, check=True, capture_output=True)
        subprocess.run(["git", "add", "."], cwd=root, check=True, capture_output=True)
        subprocess.run(
            ["git", "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-m", "seed"],
            cwd=root,
            check=True,
            capture_output=True,
        )
        resolved = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=root, check=True, capture_output=True, text=True
        ).stdout.strip()
        return CloneResult(dest=root, revision_sha=resolved, branch=branch or "main")


@pytest.fixture(scope="module")
def live(scratch: dict[str, str]) -> Iterator[dict[str, object]]:
    """Real edge app on scratch PG, served over HTTP. Lives for the module."""
    import os

    from aiolimiter import AsyncLimiter
    from fastapi import FastAPI

    from inquest.code_intel.search import CodeSearchService
    from inquest.edge.app import create_app
    from inquest.edge.deps import EdgeServices
    from inquest.edge.operator_deps import BffServices, OperatorServices
    from inquest.evidence.gateway import InMemoryEvidenceGateway
    from inquest.foundation.persistence import DatabaseName, EnginePool
    from inquest.foundation.persistence.core.base import InvestigationsBase, MetadataBase
    from inquest.operator.persistence.stores import DbOperatorSecretStore, DbSignupStore
    from inquest.operator.services import build_operator_services
    from inquest.operator.sso import JwksCache
    from inquest.profiles.grants import GrantService
    from inquest.registry.persistence.stores import DbRepositoryRegistryStore
    from inquest.routing.signals import DbDatasourceSignalsReader
    from inquest.runtime.logs import InMemoryLogSearchService
    from inquest.runtime.persistence.stores import (
        DbCatalogStore,
        DbDatasourceErasure,
        DbSignalsStore,
        DbTableStatsStore,
    )
    from inquest.runtime.services import build_db_database_catalog_service
    from tests.doubles import AllowAllGrants
    from tests.integration.conftest import SHOP_REPO, running_server

    os.environ["INQUEST_CLONE_BASE"] = tempfile.mkdtemp(prefix="inquest-it-clones-")

    # The app pool stays untouched here: create_async_engine binds its loop on
    # first checkout, which must happen in the server thread, not this one.
    # DDL runs through a throwaway pool that is disposed on this loop.
    ddl = EnginePool(metadata_dsn=_dsn(scratch["meta"]), investigations_dsn=_dsn(scratch["inv"]))

    async def _create() -> None:
        async with ddl.engine(DatabaseName.METADATA).begin() as conn:
            await conn.run_sync(MetadataBase.metadata.create_all)
        async with ddl.engine(DatabaseName.INVESTIGATIONS).begin() as conn:
            await conn.run_sync(InvestigationsBase.metadata.create_all)

    asyncio.run(_create())
    asyncio.run(ddl.dispose())

    pool = EnginePool(metadata_dsn=_dsn(scratch["meta"]), investigations_dsn=_dsn(scratch["inv"]))

    from inquest.operator.bao_credentials import BaoCredentialStore

    class _MemoryBao:
        """Dict-backed Bao KV double. Mirrors client semantics for the test."""

        def __init__(self) -> None:
            self.secrets: dict[str, dict[str, str]] = {}

        async def put_secret(self, path: str, data: dict[str, str]) -> None:
            self.secrets[path] = dict(data)

        async def get_secret(self, path: str) -> dict[str, str] | None:
            found = self.secrets.get(path)
            return dict(found) if found is not None else None

        async def delete_secret(self, path: str) -> None:
            self.secrets.pop(path, None)

    from inquest.profiles.grants import Grant

    grants = GrantService()
    grants.issue(
        Grant(
            tenant_id="IT-billing",
            capability="db.read",
            datasource_id="shopdb",
            resource="*",
        )
    )
    grants.issue(
        Grant(
            tenant_id="IT-billing",
            capability="db.read",
            datasource_id="cold-db",
            resource="*",
        )
    )
    services = EdgeServices(
        code_search=CodeSearchService(),
        log_search=InMemoryLogSearchService(),
        catalog=build_db_database_catalog_service(pool, grants),
        evidence=InMemoryEvidenceGateway(AllowAllGrants()),
        checkout_root=SHOP_REPO,
        signals=DbSignalsStore(pool),
        erasure=DbDatasourceErasure(pool),
        datasource_signals=DbDatasourceSignalsReader(DbSignalsStore(pool), DbCatalogStore(pool)),
    )
    (
        tenant_store,
        user_store,
        membership_store,
        operator_store,
        _record_store,
        _application_store,
        _candidate_store,
        _credential_store,
        _datasource_store,
        _change_store,
    ) = build_operator_services(pool)
    from inquest.operator.persistence.stores import DbCloneRunStore, DbSweepRunStore

    credential_store = BaoCredentialStore(_credential_store, _MemoryBao())  # type: ignore[arg-type]
    operator_services = OperatorServices(
        operators=operator_store,
        tenants=tenant_store,
        users=user_store,
        memberships=membership_store,
        applications=_application_store,
        candidates=_candidate_store,
        datasources=_datasource_store,
        credentials=credential_store,
        registry=DbRepositoryRegistryStore(pool),
        operator_secrets=DbOperatorSecretStore(pool),
        sweep_runs=DbSweepRunStore(pool),
        clone_runs=DbCloneRunStore(pool),
    )
    bff_services = BffServices(
        operators=operator_store,
        tenants=tenant_store,
        users=user_store,
        memberships=membership_store,
        signup=DbSignupStore(pool),
        session_secret=secrets.token_bytes(32),
        session_ttl_s=3600,
        ticket_ttl_s=600,
        operator_secrets=DbOperatorSecretStore(pool),
        jwks=JwksCache(),
        limiter=AsyncLimiter(60, 60),
    )

    app: FastAPI = create_app(services, operator_services, bff_services)
    app.state.clone_port = _HealingClone()

    from inquest.operator.poller import PollerDeps

    app.state.poller_deps = PollerDeps(
        tenants=tenant_store,
        datasources=_datasource_store,
        credentials=credential_store,
        snapshots=DbCatalogStore(pool),
        stats=DbTableStatsStore(pool),
        signals=DbSignalsStore(pool),
        verifier=_datasource_store,
        retention_days=90,
    )

    with running_server(app) as base:
        yield {
            "base": base,
            "pool": pool,
            "tenant_prefix": "IT-",
            "operator_id": "it-op",
        }

    try:
        asyncio.run(pool.dispose())
    except RuntimeError:
        pass


@pytest.fixture(scope="module")
def ctx(live: dict[str, object]) -> dict[str, object]:
    """Shared flow state. Tests run in file order and fill this in."""
    return {"base": live["base"], "tenant": "", "ledger_tenant": ""}


def _root(base: object) -> httpx.Client:
    return httpx.Client(base_url=str(base), timeout=30.0)


def test_signup_bootstraps_operator_and_session(ctx: dict[str, object]) -> None:
    """Empty state bootstraps the operator and signs the root straight in."""
    client = _root(ctx["base"])
    try:
        status = client.get("/bff/status").json()
        assert status["operator_exists"] is False
        created = client.post(
            "/bff/signup",
            json={
                "operator": {"id": "it-op", "tenant_prefix": "IT-", "display_name": "IT"},
                "password": ROOT_PASSWORD,
            },
        )
        assert created.status_code == 201, created.text
        assert created.json()["scope"] == "operator"
        assert created.json()["is_root"] is True
        second = client.post(
            "/bff/signup",
            json={
                "operator": {"id": "it-op", "tenant_prefix": "IT-"},
                "password": ROOT_PASSWORD,
            },
        )
        assert second.status_code == 409
        assert second.json()["kind"] == "already_bootstrapped"
        ctx["root"] = client
    except Exception:
        client.close()
        raise


def test_signin_branches(ctx: dict[str, object]) -> None:
    """Wrong password 401s; root signin mints operator scope."""
    assert ctx["root"] is not None
    probe = _root(ctx["base"])
    bad = probe.post("/bff/signin", json={"user_id": "it-op", "password": "wrong-password-1"})
    assert bad.status_code == 401
    assert bad.json()["kind"] == "invalid_credentials"
    good = probe.post("/bff/signin", json={"user_id": "it-op", "password": ROOT_PASSWORD})
    assert good.status_code == 200, good.text
    assert good.json()["scope"] == "operator"
    probe.close()


def test_protected_without_session_is_401(ctx: dict[str, object]) -> None:
    """No cookie, no entry — the middleware fails closed."""
    anon = _root(ctx["base"])
    denied = anon.get("/v1/operator/it-op/tenants/IT-billing")
    assert denied.status_code == 401
    anon.close()


def test_create_tenant_replays(ctx: dict[str, object]) -> None:
    """Tenant ids compose from the operator prefix; replays return the row."""
    root = ctx["root"]
    assert isinstance(root, httpx.Client)
    created = root.post(
        "/v1/operator/it-op/tenants",
        json={"entered": "billing", "display_name": "Billing"},
    )
    assert created.status_code == 201, created.text
    tenant_id = created.json()["tenant_id"]
    assert tenant_id == "IT-billing"
    ctx["tenant"] = tenant_id
    replay = root.post(
        "/v1/operator/it-op/tenants",
        json={"entered": "billing", "display_name": "Billing"},
    )
    assert replay.status_code == 201
    assert replay.json()["tenant_id"] == tenant_id


def _password_client(
    ctx: dict[str, object], user_id: str, password: str, admin: str
) -> httpx.Client:
    """Create a user with a grant, set its password, sign it in."""
    root = ctx["root"]
    assert isinstance(root, httpx.Client)
    tenant = str(ctx["tenant"])
    created = root.post(
        "/v1/operator/it-op/users",
        json={
            "user_id": user_id,
            "tenant_id": tenant,
            "granted_by": "it-op",
            "reason": "onboarding test",
            "is_admin": admin,
        },
    )
    assert created.status_code == 201, created.text
    keyed = root.post(f"/v1/operator/it-op/users/{user_id}/credential", json={"password": password})
    assert keyed.status_code == 200, keyed.text
    client = _root(ctx["base"])
    signed = client.post("/bff/signin", json={"user_id": user_id, "password": password})
    assert signed.status_code == 200, signed.text
    return client


def test_admin_signin_and_member_barrier(ctx: dict[str, object]) -> None:
    """Admin gets a tenant session; members cannot run the clone act."""
    admin = _password_client(ctx, "ada", ADMIN_PASSWORD, "admin")
    assert admin is not None
    body = admin.get("/bff/session").json()
    assert body["tenant_id"] == ctx["tenant"]
    assert body["is_admin"] is True
    ctx["admin"] = admin
    member = _password_client(ctx, "bob", MEMBER_PASSWORD, "member")
    ctx["member"] = member
    refused = member.post(
        f"/v1/operator/it-op/tenants/{ctx['tenant']}/repos/capture",
        json={"remote": "acme/shop", "services": ["api"], "datasources": ["shopdb"]},
    )
    assert refused.status_code == 403


def test_chooser_and_switch(ctx: dict[str, object]) -> None:
    """Two memberships yield the chooser; switching mints the tenant session."""
    root = ctx["root"]
    assert isinstance(root, httpx.Client)
    second = root.post(
        "/v1/operator/it-op/tenants", json={"entered": "ledger", "display_name": "Ledger"}
    )
    assert second.status_code == 201, second.text
    ctx["ledger_tenant"] = second.json()["tenant_id"]
    granted = root.post(
        "/v1/operator/it-op/memberships",
        json={
            "tenant_id": ctx["ledger_tenant"],
            "user_id": "ada",
            "is_admin": "admin",
            "is_default": False,
            "granted_by": "it-op",
            "reason": "onboarding test",
        },
    )
    assert granted.status_code == 201, granted.text
    chooser = _root(ctx["base"])
    picked = chooser.post("/bff/signin", json={"user_id": "ada", "password": ADMIN_PASSWORD})
    assert picked.status_code == 200, picked.text
    assert picked.json().get("select_tenant") is True
    assert len(picked.json()["tenants"]) == 2
    ctx["chooser"] = chooser


def test_session_switch_and_signout(ctx: dict[str, object]) -> None:
    """The chooser ticket exchanges for a tenant session; signout kills it."""
    chooser = ctx["chooser"]
    assert isinstance(chooser, httpx.Client)
    assert chooser is not None
    switched = chooser.post("/bff/session/tenant", json={"tenant_id": ctx["ledger_tenant"]})
    assert switched.status_code == 200, switched.text
    assert switched.json()["tenant_id"] == ctx["ledger_tenant"]
    out = chooser.post("/bff/signout")
    assert out.status_code == 200
    dead = chooser.get("/bff/session")
    assert dead.status_code == 401


def test_credential_and_datasource_define(ctx: dict[str, object], scratch: dict[str, str]) -> None:
    """A db credential probes SELECT 1 live; the datasource definition stores the pointer."""
    root = ctx["root"]
    assert isinstance(root, httpx.Client)
    tenant = str(ctx["tenant"])
    dsn = _dsn(str(scratch["ds"]))
    stored = root.post(
        f"/v1/operator/it-op/tenants/{tenant}/credentials",
        json={"name": "pg-direct", "token": dsn, "provider": "db"},
    )
    assert stored.status_code == 201, stored.text
    assert stored.json()["provider"] == "db"
    bad = root.post(
        f"/v1/operator/it-op/tenants/{tenant}/credentials",
        json={
            "name": "pg-dead",
            "token": dsn.replace(f":{PG_PORT}/", ":59999/"),
            "provider": "db",
        },
    )
    assert bad.status_code in (400, 502)
    defined = root.post(
        f"/v1/operator/it-op/tenants/{tenant}/datasources",
        json={
            "datasource_id": "shopdb",
            "dialect": "postgresql",
            "credential": "pg-direct",
            "schemas": ["public"],
            "tables": [],
        },
    )
    assert defined.status_code == 201, defined.text
    ctx["dsn"] = dsn


def test_verify_proves_live_connection(ctx: dict[str, object]) -> None:
    """Verify flips the flag on a passing probe; unknown ids 404."""
    root = ctx["root"]
    assert isinstance(root, httpx.Client)
    tenant = str(ctx["tenant"])
    ghost = root.post(
        f"/v1/operator/it-op/tenants/{tenant}/datasources/verify",
        json={"datasource_id": "ghost-db"},
    )
    assert ghost.status_code == 404
    proved = root.post(
        f"/v1/operator/it-op/tenants/{tenant}/datasources/verify",
        json={"datasource_id": "shopdb"},
    )
    assert proved.status_code == 200, proved.text
    assert proved.json()["verified"] is True
    assert proved.json()["sweep_state"]["state"] == "idle"


def test_sweep_contract(ctx: dict[str, object]) -> None:
    """Unverified sweep refuses; the submit returns the run key at once."""
    root = ctx["root"]
    assert isinstance(root, httpx.Client)
    tenant = str(ctx["tenant"])
    cold = root.post(
        f"/v1/operator/it-op/tenants/{tenant}/datasources",
        json={"datasource_id": "cold-db", "dialect": "postgresql"},
    )
    assert cold.status_code == 201, cold.text
    refused = root.post(f"/v1/operator/it-op/tenants/{tenant}/datasources/cold-db/sweep")
    assert refused.status_code == 400
    ghost = root.post(f"/v1/operator/it-op/tenants/{tenant}/datasources/ghost-db/sweep")
    assert ghost.status_code == 404
    submitted = root.post(f"/v1/operator/it-op/tenants/{tenant}/datasources/shopdb/sweep")
    assert submitted.status_code == 202, submitted.text
    run_id = submitted.json()["run_id"]
    assert run_id != ""
    ctx["run_id"] = run_id
    again = root.post(f"/v1/operator/it-op/tenants/{tenant}/datasources/shopdb/sweep")
    assert again.status_code == 202
    assert again.json()["run_id"] == run_id


def _poll_sweep(ctx: dict[str, object], timeout_s: float = 600.0) -> dict[str, object]:
    root = ctx["root"]
    assert isinstance(root, httpx.Client)
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        status = root.get(
            f"/v1/operator/it-op/tenants/{ctx['tenant']}/datasources/sweeps/{ctx['run_id']}"
        )
        assert status.status_code == 200, status.text
        body = status.json()
        if body["state"] in ("done", "failed"):
            return body  # type: ignore[no-any-return]
        time.sleep(2.0)
    raise AssertionError("sweep never reached a terminal state")


def test_sweep_poll_reaches_done(ctx: dict[str, object]) -> None:
    """The submitted run reflects the scratch tables and completes."""
    final = _poll_sweep(ctx)
    assert final["state"] == "done", final
    assert final["complete"] is True


def test_app_capture_scan_validate(ctx: dict[str, object]) -> None:
    """Onboard the app, capture the repo, scan it, wire the association."""
    root = ctx["root"]
    assert isinstance(root, httpx.Client)
    tenant = str(ctx["tenant"])
    app = root.post(f"/v1/operator/it-op/tenants/{tenant}/applications", json={"name": "shop"})
    assert app.status_code == 201, app.text
    captured = root.post(
        f"/v1/operator/it-op/tenants/{tenant}/repos/capture",
        json={"remote": "acme/shop", "services": ["api"], "datasources": ["shopdb"]},
    )
    assert captured.status_code == 201, captured.text
    assert len(captured.json()["source_revision"]) == 40
    scanned = root.post(
        f"/v1/operator/it-op/tenants/{tenant}/repos/scan", json={"remote": "acme/shop"}
    )
    assert scanned.status_code == 200, scanned.text
    ghost = root.post(
        f"/v1/operator/it-op/tenants/{tenant}/repos/scan", json={"remote": "acme/ghost"}
    )
    assert ghost.status_code == 404
    attached = root.patch(
        f"/v1/operator/it-op/tenants/{tenant}/applications/shop",
        json={"repos": ["acme/shop"]},
    )
    assert attached.status_code == 200, attached.text
    patched = root.patch(
        f"/v1/operator/it-op/tenants/{tenant}/repos/acme/shop",
        json={"datasource_schemas": {"shopdb": ["public"]}},
    )
    assert patched.status_code == 200, patched.text
    validated = root.post(f"/v1/operator/it-op/tenants/{tenant}/applications/shop/validate")
    assert validated.status_code == 200, validated.text
    codes = [finding["code"] for finding in validated.json()]
    assert "unbound-datasource" not in codes
    ctx["associated"] = True


def test_key_tables_estate_fallback(ctx: dict[str, object]) -> None:
    """Static-empty repo ranks the swept snapshot tables with an estate reason."""
    root = ctx["root"]
    assert isinstance(root, httpx.Client)
    tenant = str(ctx["tenant"])
    report = root.post(
        f"/v1/operator/it-op/tenants/{tenant}/repos/acme/shop/key-tables",
        json={"datasource_id": "shopdb", "limit": 100},
    )
    assert report.status_code == 200, report.text
    tables = {entry["table_name"]: entry for entry in report.json()["tables"]}
    assert "inquest_it_customers" in tables, sorted(tables)
    assert "inquest_it_orders" in tables, sorted(tables)
    assert "estate" in tables["inquest_it_customers"]["reasons"]
    member = ctx["member"]
    assert isinstance(member, httpx.Client)
    viewed = member.post(
        f"/v1/operator/it-op/tenants/{tenant}/repos/acme/shop/key-tables",
        json={"datasource_id": "shopdb", "limit": 100},
    )
    assert viewed.status_code == 200, viewed.text


def test_unbound_association_flags(ctx: dict[str, object]) -> None:
    """Claiming an unknown datasource fails validate until trimmed."""
    root = ctx["root"]
    assert isinstance(root, httpx.Client)
    tenant = str(ctx["tenant"])
    patched = root.patch(
        f"/v1/operator/it-op/tenants/{tenant}/repos/acme/shop",
        json={"datasource_schemas": {"ghost-db": ["s1"]}},
    )
    assert patched.status_code == 200, patched.text
    validated = root.post(f"/v1/operator/it-op/tenants/{tenant}/applications/shop/validate")
    assert validated.status_code == 200, validated.text
    assert "unbound-datasource" in [finding["code"] for finding in validated.json()]
    restored = root.patch(
        f"/v1/operator/it-op/tenants/{tenant}/repos/acme/shop",
        json={"datasource_schemas": {"shopdb": ["public"]}},
    )
    assert restored.status_code == 200, restored.text


def test_sample_now(ctx: dict[str, object]) -> None:
    """Sample-now folds live counts into the swept snapshot."""
    root = ctx["root"]
    assert isinstance(root, httpx.Client)
    tenant = str(ctx["tenant"])
    sampled = root.post(f"/v1/operator/it-op/tenants/{tenant}/datasources/shopdb/sample")
    assert sampled.status_code == 200, sampled.text
    assert sampled.json()["decision"] == "sampled"
    assert sampled.json()["samples"] > 0


def test_session_survives_restart_shape(ctx: dict[str, object]) -> None:
    """A signed session validates; signout kills it."""
    admin = ctx["admin"]
    assert isinstance(admin, httpx.Client)
    who = admin.get("/bff/session")
    assert who.status_code == 200
    out = admin.post("/bff/signout")
    assert out.status_code == 200
    dead = admin.get("/bff/session")
    assert dead.status_code == 401
