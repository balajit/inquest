"""C06 log search tests: builders, ceilings, ports, adapter, ledger."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from inquest.foundation.decoration.interface import BudgetEntry
from inquest.foundation.resiliency import (
    AuthFailedError,
    FailureKind,
    ResiliencyError,
)
from inquest.runtime import (
    ElasticLogSearchService,
    LogHit,
    LogSearchError,
    LogSearchPort,
    LogSearchRequest,
    RuntimeConfig,
    build_elastic_log_search_service,
    build_runtime_services,
    build_search_body,
    normalize_query,
    parse_search_payload,
    resolve_window,
    scope_index,
)
from inquest.runtime.logs import InMemoryLogSearchService
from tests.doubles import ScriptedLogSearch, assert_log_search_port_contract
from tests.doubles.fake_ledger import InMemoryLedger


def _hit(
    hit_id: str = "1",
    tenant: str = "t",
    index: str = "app",
    message: str = "checkout failed",
    when: datetime | None = None,
) -> LogHit:
    return LogHit(
        id=hit_id,
        index=index,
        timestamp=when or datetime(2026, 1, 1, tzinfo=UTC),
        message=message,
        tenant_id=tenant,
        fields={},
    )


def test_normalize_collapses_and_caps() -> None:
    """Whitespace collapses; long queries cap; empty stays empty."""
    assert normalize_query("  checkout   failed\nretry ") == "checkout failed retry"
    assert normalize_query("") == ""
    assert normalize_query("   ") == ""
    assert len(normalize_query("x" * 600)) == 500


def test_scope_index_namespaces_and_lowercases() -> None:
    """Tenant plus base form the concrete index."""
    assert scope_index("T-1", "App", "logs-") == "logs-t-1-app"
    with pytest.raises(LogSearchError):
        scope_index(" ", "app", "logs-")
    with pytest.raises(LogSearchError):
        scope_index("t", "has space!", "logs-")


def test_resolve_window_applies_ceilings() -> None:
    """Limits cap size; windows cap pages; overflow marks truncation."""
    assert resolve_window(10, 0, 200, 1000) == (10, 0, False)
    assert resolve_window(500, 0, 200, 1000) == (200, 0, True)
    assert resolve_window(50, 990, 200, 1000) == (10, 990, True)
    assert resolve_window(50, 1000, 200, 1000) == (0, 1000, True)


def test_request_rejects_naive_and_inverted_bounds() -> None:
    """Naive datetimes and inverted windows fail fast at the schema."""
    naive = datetime(2026, 1, 1)
    with pytest.raises(ValidationError, match="timezone"):
        LogSearchRequest(tenant_id="t", index="app", start=naive)
    with pytest.raises(ValidationError, match="precede"):
        LogSearchRequest(
            tenant_id="t",
            index="app",
            start=datetime(2026, 2, 1, tzinfo=UTC),
            end=datetime(2026, 1, 1, tzinfo=UTC),
        )
    with pytest.raises(ValidationError):
        LogSearchRequest(tenant_id="t", index="HAS SPACE")


def test_build_body_scopes_tenant_and_uses_match() -> None:
    """Body filters tenant, sorts newest first, and never builds query strings."""
    config = RuntimeConfig()
    request = LogSearchRequest(tenant_id="t-1", index="app", query="checkout (failed)")
    indices, body = build_search_body(request, config)
    assert indices == ["logs-t-1-app"]
    query = body["query"]
    assert isinstance(query, dict)
    text = str(query)
    assert "t-1" in text and "checkout (failed)" in text
    assert "query_string" not in text and "simple_query_string" not in text
    must = query["bool"]["must"] if isinstance(query["bool"], dict) else []
    assert must == [{"match": {"message": "checkout (failed)"}}]


def test_build_body_empty_query_matches_all_with_time_bounds() -> None:
    """Empty queries omit must; bounds land as range filters."""
    config = RuntimeConfig()
    request = LogSearchRequest(
        tenant_id="t",
        index="app",
        start=datetime(2026, 1, 1, tzinfo=UTC),
        end=datetime(2026, 2, 1, tzinfo=UTC),
    )
    _, body = build_search_body(request, config)
    query = body["query"]
    assert isinstance(query, dict) and "must" not in str(query["bool"])
    assert "range" in str(query)


def test_build_body_applies_ceilings() -> None:
    """Oversized pages shrink to config ceilings."""
    config = RuntimeConfig(max_limit=10, max_window=15)
    request = LogSearchRequest(tenant_id="t", index="app", limit=100, offset=10)
    _, body = build_search_body(request, config)
    assert body["size"] == 5
    assert body["from"] == 10


def test_parse_happy_paths_and_extras() -> None:
    """Dict and int totals parse; scalar extras kept, nested dropped."""
    payload = {
        "hits": {
            "total": {"value": 2},
            "hits": [
                {
                    "_id": "a",
                    "_index": "logs-t-app",
                    "_source": {
                        "message": "ok",
                        "@timestamp": "2026-01-01T00:00:00Z",
                        "tenant_id": "t",
                        "level": "info",
                        "count": 3,
                        "nested": {"a": 1},
                    },
                }
            ],
        }
    }
    result = parse_search_payload(payload, "t")
    assert result.total == 2
    assert result.hits[0].fields == {"level": "info", "count": 3}
    assert result.hits[0].timestamp is not None
    int_total = {"hits": {"total": 1, "hits": []}}
    assert parse_search_payload(int_total, "t").total == 1


def test_parse_malformed_fails_closed() -> None:
    """Missing hits nodes raise instead of guessing."""
    with pytest.raises(LogSearchError):
        parse_search_payload({"nope": {}}, "t")
    with pytest.raises(LogSearchError):
        parse_search_payload({"hits": {"total": 0}}, "t")
    with pytest.raises(LogSearchError):
        parse_search_payload({"hits": {"total": 0, "hits": [{}]}}, "t")


def test_memory_service_filters_and_pages() -> None:
    """Tenant, text, time, order, and ceilings behave deterministically."""
    config = RuntimeConfig()
    service = InMemoryLogSearchService(
        config,
        hits=[
            _hit("1", message="checkout failed"),
            _hit("2", message="checkout ok"),
            _hit("3", tenant="other", message="checkout failed"),
        ],
    )
    found = asyncio.run(service.search(LogSearchRequest(tenant_id="t", index="app")))
    assert [hit.id for hit in found.hits] == ["1", "2"]
    assert found.total == 2
    filtered = asyncio.run(
        service.search(LogSearchRequest(tenant_id="t", index="app", query="failed"))
    )
    assert [hit.id for hit in filtered.hits] == ["1"]
    paged = asyncio.run(
        service.search(LogSearchRequest(tenant_id="t", index="app", limit=1, offset=1))
    )
    assert [hit.id for hit in paged.hits] == ["2"]


def test_memory_service_truncates_at_ceiling() -> None:
    """Ceilings cut pages and mark the limitation."""
    config = RuntimeConfig(max_limit=1, max_window=1)
    service = InMemoryLogSearchService(
        config,
        hits=[_hit("1"), _hit("2", message="second")],
    )
    result = asyncio.run(service.search(LogSearchRequest(tenant_id="t", index="app")))
    assert result.total == 2
    assert len(result.hits) == 1
    assert result.truncated is True
    assert result.limitation_code == "truncated"
    assert result.rows == 1


def test_contracts_hold_for_service_and_fake() -> None:
    """Shared port contract passes for the service and the fake."""
    assert_log_search_port_contract(lambda: InMemoryLogSearchService())
    assert_log_search_port_contract(lambda: ScriptedLogSearch())
    assert isinstance(ScriptedLogSearch(), LogSearchPort)
    (service,) = build_runtime_services()
    assert isinstance(service, LogSearchPort)


class _StubStatus(Exception):
    def __init__(self, status: int) -> None:
        super().__init__(f"stub {status}")
        self.status_code = status


def test_adapter_happy_path_uses_caller() -> None:
    """Adapter builds scoped calls and parses payloads."""
    seen: dict[str, object] = {}

    async def _caller(indices: list[str], body: dict[str, object]) -> dict[str, object]:
        seen["indices"] = indices
        seen["body"] = body
        return {
            "hits": {
                "total": 1,
                "hits": [
                    {
                        "_id": "a",
                        "_index": indices[0],
                        "_source": {"message": "boom", "@timestamp": "2026-01-01T00:00:00Z"},
                    }
                ],
            }
        }

    service = ElasticLogSearchService(RuntimeConfig(), _caller)
    result = asyncio.run(service.search(LogSearchRequest(tenant_id="t", index="app")))
    assert seen["indices"] == ["logs-t-app"]
    assert result.total == 1
    assert result.hits[0].tenant_id == "t"


def test_adapter_missing_index_yields_empty() -> None:
    """404 from the cluster is absence, not failure."""

    async def _missing(indices: list[str], body: dict[str, object]) -> dict[str, object]:
        raise _StubStatus(404)

    service = ElasticLogSearchService(RuntimeConfig(), _missing)
    result = asyncio.run(service.search(LogSearchRequest(tenant_id="t", index="app")))
    assert result.hits == [] and result.total == 0


def test_adapter_maps_typed_errors() -> None:
    """Auth blocks, throttles retry, bad requests fail closed."""

    async def _refused(indices: list[str], body: dict[str, object]) -> dict[str, object]:
        raise _StubStatus(401)

    async def _throttled(indices: list[str], body: dict[str, object]) -> dict[str, object]:
        raise _StubStatus(429)

    async def _bad(indices: list[str], body: dict[str, object]) -> dict[str, object]:
        raise _StubStatus(400)

    async def _down(indices: list[str], body: dict[str, object]) -> dict[str, object]:
        raise ConnectionError("down")

    with pytest.raises(AuthFailedError):
        asyncio.run(
            ElasticLogSearchService(RuntimeConfig(), _refused).search(
                LogSearchRequest(tenant_id="t", index="app")
            )
        )
    try:
        asyncio.run(
            ElasticLogSearchService(RuntimeConfig(), _throttled).search(
                LogSearchRequest(tenant_id="t", index="app")
            )
        )
    except ResiliencyError as throttled:
        assert throttled.kind == FailureKind.RATE_LIMITED
    else:
        raise AssertionError("throttled search must raise")
    with pytest.raises(LogSearchError):
        asyncio.run(
            ElasticLogSearchService(RuntimeConfig(), _bad).search(
                LogSearchRequest(tenant_id="t", index="app")
            )
        )
    try:
        asyncio.run(
            ElasticLogSearchService(RuntimeConfig(), _down).search(
                LogSearchRequest(tenant_id="t", index="app")
            )
        )
    except ResiliencyError as down:
        assert down.kind == FailureKind.UNAVAILABLE
    else:
        raise AssertionError("down search must raise")


def test_ledger_accounting_through_builder() -> None:
    """Budgeted wrapper records rows without changing the page."""
    ledger = InMemoryLedger()

    async def _caller(indices: list[str], body: dict[str, object]) -> dict[str, object]:
        return {"hits": {"total": 1, "hits": []}}

    service = build_elastic_log_search_service(
        RuntimeConfig(),
        _caller,
        ledger,
    )
    assert isinstance(service, LogSearchPort)
    result = asyncio.run(service.search(LogSearchRequest(tenant_id="t", index="app")))
    assert result.total == 1
    assert len(ledger.entries) == 1
    entry: BudgetEntry = ledger.entries[0]
    assert entry.operation == "runtime.logs.search"
    assert entry.ok is True
    assert entry.rows == 0
