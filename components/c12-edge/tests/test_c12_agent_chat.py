"""C12 agent test route: open shortcut driving the routing judge."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from operator_harness import _captured, _client, _operator

from inquest.edge.app import create_app
from inquest.edge.config import EdgeConfig
from tests.doubles import ScriptedLlmCompletion


def _agent_client() -> TestClient:
    """App with operator fakes; no session cookie is set on purpose."""
    return TestClient(_client(_operator()).app)


def test_agent_route_is_open_and_uses_the_judge() -> None:
    """No cookie, seeded row, scripted model: hints come back with strategy."""
    client = _agent_client()
    _captured(client, "acme/shop")
    client.app.state.llm_client = ScriptedLlmCompletion(text="nothing here matches")
    response = client.post(
        "/v1/agent/route", json={"tenant_id": "Apple-billing", "query": "where is checkout?"}
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["tenant_id"] == "Apple-billing"
    assert body["strategy"] == "llm"
    assert body["model"] == "scripted"
    assert body["inventory_digest"] != ""


def test_agent_route_without_rows_routes_blind() -> None:
    """Empty inventory degrades to deterministic, never an error."""
    client = _agent_client()
    client.app.state.llm_client = ScriptedLlmCompletion()
    response = client.post(
        "/v1/agent/route", json={"tenant_id": "Apple-billing", "query": "anything"}
    )
    assert response.status_code == 200, response.text
    assert response.json()["strategy"] == "deterministic"


def test_agent_route_without_llm_fails_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No double and no env config: typed miss, never a traceback."""
    for var in (
        "INQUEST_LLM_DEFAULT_MODEL",
        "INQUEST_LLM_DEFAULT_PROVIDER",
        "INQUEST_LLM_OPENAI_MESSAGING_API_KEY",
        "INQUEST_LLM_ROUTING_PROVIDER",
        "INQUEST_LLM_ROUTING_MODEL",
    ):
        monkeypatch.delenv(var, raising=False)
    client = _agent_client()
    response = client.post(
        "/v1/agent/route", json={"tenant_id": "Apple-billing", "query": "anything"}
    )
    assert response.status_code == 500, response.text
    assert response.json()["kind"] == "not_configured"


def test_agent_route_is_not_mounted_for_production() -> None:
    """Production configuration omits the unauthenticated scratch surface."""
    base = _client(_operator()).app
    production = create_app(
        base.state.services,
        base.state.operator_services,
        base.state.bff_services,
        edge_config=EdgeConfig(deployment="production"),
    )
    response = TestClient(production, raise_server_exceptions=False).post(
        "/v1/agent/route", json={"tenant_id": "Apple-billing", "query": "anything"}
    )
    assert response.status_code == 404
