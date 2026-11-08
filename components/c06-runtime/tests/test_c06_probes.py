"""C06 probe tests: SELECT 1 and info ping mapping, runners, builders."""

from __future__ import annotations

import asyncio

import pytest
from pydantic import SecretStr

from inquest.foundation.secrets.core.refs import SecretRef
from inquest.profiles.model import ProfilePort, SubjectRef, TenantProfile
from inquest.profiles.probes import ProbeDefinition, ProbePort, ProbeStatus
from inquest.runtime import (
    DatabaseDialect,
    DatasourceRef,
    run_database_probe,
    run_search_probe,
)
from inquest.runtime.probes import (
    DatabaseProbeRunner,
    SearchProbeRunner,
    build_database_probe_runner,
    build_search_probe_runner,
)
from tests.doubles import PresetProfiles


def _definition(**overrides: object) -> ProbeDefinition:
    fields: dict[str, object] = {
        "name": "shop-db",
        "datasource_id": "shop",
        "system": "catalog",
    }
    fields.update(overrides)
    return ProbeDefinition(**fields)  # type: ignore[arg-type]


def _pg_source() -> DatasourceRef:
    return DatasourceRef(
        datasource_id="shop",
        dialect=DatabaseDialect.POSTGRESQL,
        dsn=SecretStr("postgresql+asyncpg://u:p@localhost/db"),
    )


def _oracle_source() -> DatasourceRef:
    return DatasourceRef(
        datasource_id="shop",
        dialect=DatabaseDialect.ORACLE,
        dsn=SecretStr("oracle+oracledb://u:p@localhost/db"),
    )


def _profiles() -> ProfilePort:
    return PresetProfiles(
        TenantProfile(
            tenant_id="t",
            name="checkout",
            subjects=(SubjectRef(datasource_id="shop", system="catalog"),),
            revision="rev-1",
        )
    )


def _secret(ref: SecretRef) -> SecretStr | None:
    if ref.key == "datasource/shop":
        return SecretStr("postgresql+asyncpg://u:p@localhost/db")
    return None


class _OkSearch:
    async def info(self) -> dict[str, object]:
        return {"ok": True}


class _SlowSearch:
    async def info(self) -> dict[str, object]:
        await asyncio.sleep(0.5)
        return {}


class _StubStatus(Exception):
    def __init__(self, status: int) -> None:
        super().__init__(f"stub {status}")
        self.status_code = status


def test_database_probe_pass_measures_latency(monkeypatch: pytest.MonkeyPatch) -> None:
    """A answering database returns PASS with a measured budget."""

    async def _ok(source: DatasourceRef, timeout_s: float) -> None:
        _ = (source, timeout_s)

    monkeypatch.setattr("inquest.runtime.probes.run_select_one", _ok)
    result = asyncio.run(run_database_probe("shop-db", _pg_source(), 5.0))
    assert result.status is ProbeStatus.PASS
    assert result.probe == "shop-db"
    assert result.latency_ms is not None and result.latency_ms >= 0
    assert result.detail == "ok"


def test_database_probe_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    """An over-budget SELECT maps to TIMEOUT, never an error."""

    async def _slow(source: DatasourceRef, timeout_s: float) -> None:
        _ = (source, timeout_s)
        await asyncio.sleep(0.5)

    monkeypatch.setattr("inquest.runtime.probes.run_select_one", _slow)
    result = asyncio.run(run_database_probe("shop-db", _pg_source(), 0.01))
    assert result.status is ProbeStatus.TIMEOUT
    assert result.detail == "timeout"


def test_database_probe_auth_is_fail(monkeypatch: pytest.MonkeyPatch) -> None:
    """Credential refusal is definitively unhealthy, not unknown."""

    async def _denied(source: DatasourceRef, timeout_s: float) -> None:
        _ = (source, timeout_s)
        raise PermissionError("bad password")

    monkeypatch.setattr("inquest.runtime.probes.run_select_one", _denied)
    result = asyncio.run(run_database_probe("shop-db", _pg_source(), 5.0))
    assert result.status is ProbeStatus.FAIL
    assert result.detail == "auth_failed"


def test_database_probe_unavailable_is_fail(monkeypatch: pytest.MonkeyPatch) -> None:
    """Refused connections are unhealthy with the kind attached."""

    async def _down(source: DatasourceRef, timeout_s: float) -> None:
        _ = (source, timeout_s)
        raise ConnectionError("refused")

    monkeypatch.setattr("inquest.runtime.probes.run_select_one", _down)
    result = asyncio.run(run_database_probe("shop-db", _pg_source(), 5.0))
    assert result.status is ProbeStatus.FAIL
    assert result.detail == "unavailable"


def test_database_probe_oracle_path(monkeypatch: pytest.MonkeyPatch) -> None:
    """Oracle dialects ride the sync bridge behind the db seam, unseen by probes."""
    called: list[str] = []

    def _oracle(dsn: str) -> None:
        called.append(dsn)

    monkeypatch.setattr("inquest.runtime.db.select_one_sync", _oracle)
    result = asyncio.run(run_database_probe("shop-db", _oracle_source(), 5.0))
    assert result.status is ProbeStatus.PASS
    assert called == ["oracle+oracledb://u:p@localhost/db"]


def test_search_probe_pass() -> None:
    """An answering cluster returns PASS with latency."""
    result = asyncio.run(run_search_probe("logs", _OkSearch(), 5.0))  # type: ignore[arg-type]
    assert result.status is ProbeStatus.PASS
    assert result.detail == "ok"
    assert result.latency_ms is not None and result.latency_ms >= 0


def test_search_probe_timeout() -> None:
    """A slow info ping maps to TIMEOUT."""
    result = asyncio.run(run_search_probe("logs", _SlowSearch(), 0.01))  # type: ignore[arg-type]
    assert result.status is ProbeStatus.TIMEOUT


def test_search_probe_auth_is_fail() -> None:
    """A 401 from the cluster is unhealthy, not unknown."""

    class _Denied:
        async def info(self) -> dict[str, object]:
            raise _StubStatus(401)

    result = asyncio.run(run_search_probe("logs", _Denied(), 5.0))  # type: ignore[arg-type]
    assert result.status is ProbeStatus.FAIL
    assert result.detail == "auth_failed"


def test_search_probe_never_raises() -> None:
    """Unexpected backend shapes return a status instead of raising."""

    class _Boom:
        async def info(self) -> dict[str, object]:
            raise RuntimeError("boom")

    result = asyncio.run(run_search_probe("logs", _Boom(), 5.0))  # type: ignore[arg-type]
    assert result.status is ProbeStatus.FAIL


def test_database_runner_resolves_and_passes(monkeypatch: pytest.MonkeyPatch) -> None:
    """The runner resolves the ref through profiles plus secrets, then probes."""

    async def _ok(source: DatasourceRef, timeout_s: float) -> None:
        _ = (source, timeout_s)

    monkeypatch.setattr("inquest.runtime.probes.run_select_one", _ok)
    runner = DatabaseProbeRunner(_profiles(), _secret, "t", "checkout")
    assert isinstance(runner, ProbePort)
    result = runner.run(_definition())
    assert result.status is ProbeStatus.PASS
    assert result.probe == "shop-db"


def test_database_runner_unknown_on_missing_profile() -> None:
    """No profile in scope cannot attempt; UNKNOWN names the configuration gap."""
    runner = DatabaseProbeRunner(PresetProfiles(), _secret, "t", "checkout")
    result = runner.run(_definition())
    assert result.status is ProbeStatus.UNKNOWN
    assert result.detail == "unconfigured"


def test_database_runner_unknown_on_missing_secret() -> None:
    """A missing DSN secret cannot attempt; UNKNOWN, never a traceback."""

    def _missing(ref: SecretRef) -> SecretStr | None:
        _ = ref
        return None

    runner = DatabaseProbeRunner(_profiles(), _missing, "t", "checkout")
    result = runner.run(_definition())
    assert result.status is ProbeStatus.UNKNOWN


def test_search_runner_passes() -> None:
    """The search runner pings the cluster and reports the outcome."""
    runner = SearchProbeRunner(_OkSearch())  # type: ignore[arg-type]
    assert isinstance(runner, ProbePort)
    result = runner.run(_definition(name="logs", datasource_id="logs", system="cluster"))
    assert result.status is ProbeStatus.PASS


def test_builders_return_ports() -> None:
    """Builders wire dependencies into port implementations."""
    db_runner = build_database_probe_runner(_profiles(), _secret, "t", "checkout")
    search_runner = build_search_probe_runner(_OkSearch())  # type: ignore[arg-type]
    assert isinstance(db_runner, ProbePort)
    assert isinstance(search_runner, ProbePort)


def test_oracle_tcps_args_builds_descriptor() -> None:
    """TCPS DSNs translate to a real descriptor with coerced driver flags."""
    from inquest.runtime.oracle.engine import oracle_tcps_connect_args

    args = oracle_tcps_connect_args(
        "oracle+oracledb://u:p%40ss@db.internal:1575/svc?protocol=tcps&ssl_server_dn_match=false"
    )
    assert args is not None
    assert args["dsn"] == "tcps://db.internal:1575/svc"
    assert args["user"] == "u"
    assert args["password"] == "p@ss"
    assert args["ssl_server_dn_match"] is False


def test_oracle_tcps_args_defaults() -> None:
    """Port, service fallback, and DN-match default behave; plain DSNs pass."""
    from inquest.runtime.oracle.engine import oracle_tcps_connect_args

    assert oracle_tcps_connect_args("oracle+oracledb://u:p@db.internal:1521/svc") is None
    args = oracle_tcps_connect_args(
        "oracle+oracledb://u:p@db.internal/?service_name=svc&protocol=TCPS"
    )
    assert args is not None
    assert args["dsn"] == "tcps://db.internal:1521/svc"
    assert "ssl_server_dn_match" not in args
    truthy = oracle_tcps_connect_args(
        "oracle+oracledb://u:p@db.internal/svc?protocol=tcps&ssl_server_dn_match=yes"
    )
    assert truthy is not None
    assert truthy["ssl_server_dn_match"] is True


def test_create_oracle_engine_plain_passthrough() -> None:
    """Non-TCPS DSNs reach create_engine byte-identical."""
    from inquest.runtime.oracle.engine import create_oracle_engine

    engine = create_oracle_engine("oracle+oracledb://u:p@db.internal:1521/svc")
    assert str(engine.url) == "oracle+oracledb://u:***@db.internal:1521/svc"


def test_create_oracle_engine_tcps_rebuilds_url() -> None:
    """TCPS DSNs become a bare URL with the descriptor in connect args."""
    from inquest.runtime.oracle.engine import create_oracle_engine

    engine = create_oracle_engine("oracle+oracledb://u:p@db.internal:1575/svc?protocol=tcps")
    assert str(engine.url) == "oracle+oracledb://"


def test_dsn_connection_metadata_returns_host_port_database() -> None:
    """Stored DSNs reduce to non-secret metadata; userinfo never surfaces."""
    from inquest.runtime.db import dsn_connection_metadata

    assert dsn_connection_metadata(
        "oracle+oracledb://u:p%40ss@db.internal:1575/svc?protocol=tcps"
    ) == ("db.internal", "1575", "svc", True)
    assert dsn_connection_metadata("postgresql+asyncpg://u:p@db.internal:5432/billing") == (
        "db.internal",
        "5432",
        "billing",
        False,
    )
    assert dsn_connection_metadata("oracle+oracledb://u:p@db.internal/svc") == (
        "db.internal",
        "1521",
        "svc",
        False,
    )


def test_dsn_connection_metadata_rejects_unusable_shapes() -> None:
    """Missing host, database, or known scheme refuses instead of guessing."""
    from inquest.runtime.db import dsn_connection_metadata

    assert dsn_connection_metadata("oracle+oracledb://u:p@/svc") is None
    assert dsn_connection_metadata("oracle+oracledb://u:p@db.internal:1521/") is None
    assert dsn_connection_metadata("mysql://u:p@db.internal:3306/shop") is None
    assert dsn_connection_metadata("not a dsn") is None
