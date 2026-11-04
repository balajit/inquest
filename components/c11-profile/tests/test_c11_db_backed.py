"""DB-backed port tests: contract suites plus persistence specifics, on sqlite.

These tests wire the actual database (SQLite in memory) behind the port
interfaces and run the shared contract assertions against them, proving the
DB-backed stores honor the same contracts as the in-memory services. Row
level isolation itself is covered by the live PostgreSQL test; here the
focus is parity plus persistence-specific behavior.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from inquest.foundation.persistence import DatabaseName, EnginePool, MetadataBase
from inquest.profiles import (
    AdvisoryInput,
    AdvisoryKind,
    DispatchIntent,
    DispatchTarget,
    Grant,
    ProfileStatus,
    ProfileTransitionError,
    SubjectRef,
    TenantProfile,
    build_db_profile_services,
    transition_profile,
)
from inquest.profiles.persistence.bridge import run_await, shutdown_bridge
from inquest.profiles.persistence.stores import (
    DbAdvisoryStore,
    DbDispatchStore,
    DbGrantStore,
    DbProfileStore,
)
from tests.doubles import (
    assert_advisory_port_contract,
    assert_dispatch_port_contract,
    assert_grant_port_contract,
    assert_profile_port_contract,
)

DbServices = tuple[DbProfileStore, DbGrantStore, DbDispatchStore, DbAdvisoryStore]


def _pool() -> EnginePool:
    pool = EnginePool(
        metadata_dsn="sqlite+aiosqlite:///:memory:",
        investigations_dsn="sqlite+aiosqlite:///:memory:",
    )

    async def _create() -> None:
        async with pool.engine(DatabaseName.METADATA).begin() as conn:
            await conn.run_sync(MetadataBase.metadata.create_all)

    run_await(_create())
    return pool


@pytest.fixture
def db() -> Iterator[DbServices]:
    """Fresh sqlite-backed services per test; pool disposed afterwards."""
    pool = _pool()
    yield build_db_profile_services(pool)
    run_await(pool.dispose())


def test_profile_contract_on_db(db: DbServices) -> None:
    """DB-backed profiles satisfy the shared storage contract."""
    profiles, _, _, _ = db
    assert_profile_port_contract(lambda: profiles)


def test_grant_contract_on_db(db: DbServices) -> None:
    """DB-backed grants answer checks with typed verdicts."""
    _, grants, _, _ = db
    assert_grant_port_contract(lambda: grants)


def _checkout_active() -> TenantProfile:
    return transition_profile(
        TenantProfile(
            tenant_id="t",
            name="checkout",
            subjects=(SubjectRef(datasource_id="shop", system="catalog"),),
            revision="rev-1",
        ),
        ProfileStatus.ACTIVE,
    )


def test_dispatch_contract_on_db(db: DbServices) -> None:
    """DB-backed dispatch echoes and replays idempotently."""
    profiles, grants, dispatch, _ = db
    profiles.put(_checkout_active())
    grants.issue(
        Grant(tenant_id="t", capability="probe.run", datasource_id="shop", resource="catalog")
    )
    intent = DispatchIntent(
        tenant_id="t",
        name="nightly",
        profile="checkout",
        action="probe.run",
        target=DispatchTarget(datasource_id="shop", system="catalog"),
        capability="probe.run",
        resource="catalog",
        dispatch_key="k-1",
    )
    assert_dispatch_port_contract(lambda: (dispatch, intent))


def test_advisory_contract_on_db(db: DbServices) -> None:
    """DB-backed advisories attach and list in order."""
    profiles, _, _, advisory = db
    profiles.put(
        TenantProfile(
            tenant_id="t",
            name="checkout",
            subjects=(SubjectRef(datasource_id="shop", system="catalog"),),
            revision="rev-1",
        )
    )
    assert_advisory_port_contract(lambda: (advisory, "t", "checkout"))


def test_lifecycle_enforced_through_db(db: DbServices) -> None:
    """Illegal transitions fail closed on the database-backed store too."""
    profiles, _, _, _ = db
    profiles.put(
        TenantProfile(
            tenant_id="t",
            name="checkout",
            subjects=(SubjectRef(datasource_id="shop", system="catalog"),),
            revision="rev-1",
        )
    )
    stored = profiles.get("t", "checkout")
    assert stored is not None
    profiles.put(transition_profile(stored, ProfileStatus.ACTIVE))
    found = profiles.get("t", "checkout")
    assert found is not None
    assert found.status is ProfileStatus.ACTIVE
    with pytest.raises(ProfileTransitionError):
        profiles.put(
            TenantProfile(
                tenant_id="t",
                name="checkout",
                subjects=(SubjectRef(datasource_id="shop", system="catalog"),),
                revision="rev-2",
                status=ProfileStatus.DRAFT,
            )
        )


def test_tenants_isolated_at_sql_level(db: DbServices) -> None:
    """Rows never cross tenants; queries, not just RLS, scope by tenant."""
    profiles, _, _, advisory = db
    for tenant in ("t-1", "t-2"):
        profiles.put(
            TenantProfile(
                tenant_id=tenant,
                name="checkout",
                subjects=(SubjectRef(datasource_id="shop", system="catalog"),),
                revision="rev-1",
            )
        )
    advisory.attach(
        AdvisoryInput(
            tenant_id="t-1", profile="checkout", kind=AdvisoryKind.NOTE, title="a", body="b"
        )
    )
    assert [p.tenant_id for p in profiles.list_for_tenant("t-1")] == ["t-1"]
    assert advisory.list_for("t-2", "checkout") == []


def teardown_module() -> None:
    """Stop the shared bridge loop after the module's tests."""
    shutdown_bridge()
