"""Python boundary tests: route decorators plus module HTTP calls. Synthetic only."""

from __future__ import annotations

from inquest.code_intel.python.boundary import extract_python_boundary

_FASTAPI = """from fastapi import FastAPI, APIRouter
app = FastAPI()
router = APIRouter(prefix="/v1")
@app.get("/items/{item_id}")
def read_item(item_id: int):
    return {}
@router.post("/orders")
def create_order():
    return {}
app.include_router(router)
"""


def test_fastapi_routes_compose_router_prefix() -> None:
    """App routes plus prefixed router routes land on the module server."""
    result = extract_python_boundary("shop/api.py", _FASTAPI)
    (server,) = result.servers
    assert server.owner == "shop.api"
    assert server.paths == ("/items/{item_id}", "/v1/orders")
    assert set(server.http_methods) == {"GET", "POST"}
    assert result.calls == ()


_FLASK = """from flask import Flask, Blueprint
app = Flask(__name__)
bp = Blueprint("orders", __name__, url_prefix="/orders")
@app.route("/health")
def health():
    return "ok"
@bp.route("/submit", methods=["GET", "POST"])
def submit():
    return "ok"
"""


def test_flask_routes_and_blueprint_prefix() -> None:
    """Flask methods lists land; Blueprint prefixes compose."""
    result = extract_python_boundary("shop/web.py", _FLASK)
    (server,) = result.servers
    assert server.paths == ("/health", "/orders/submit")
    assert set(server.http_methods) == {"GET", "POST"}


_AIOHTTP = """from aiohttp import web
routes = web.RouteTableDef()
@routes.get("/status")
async def status(request):
    return web.Response()
async def hello(request):
    return web.Response()
app = web.Application()
app.router.add_get("/hello", hello)
app.add_routes([web.post("/submit", hello)])
"""


def test_aiohttp_shapes_all_count() -> None:
    """RouteTableDef, add_get, add_routes, and web.* calls all register."""
    result = extract_python_boundary("shop/svc.py", _AIOHTTP)
    (server,) = result.servers
    assert server.paths == ("/hello", "/status", "/submit")
    assert set(server.http_methods) == {"GET", "POST"}


def test_mock_patch_is_not_a_route() -> None:
    """@mock.patch shares the decorator shape but is a test double."""
    text = """from unittest import mock
@mock.patch("shop.api.requests.get")
def test_x(mock_get):
    pass
"""
    result = extract_python_boundary("shop/test_x.py", text)
    assert result.servers == ()
    assert result.calls == ()


def test_module_http_calls_become_callsites() -> None:
    """httpx/requests literal calls record receiver, method, and URL."""
    text = """import httpx
import requests
def sync():
    httpx.post("https://api.example.com/submit", json={})
    requests.get("https://api.example.com/status")
    httpx.post("https://api.example.com/submit")
"""
    result = extract_python_boundary("shop/client.py", text)
    assert result.servers == ()
    by_method = {(call.receiver, call.method): call for call in result.calls}
    assert by_method[("httpx", "post")].first_arg == "https://api.example.com/submit"
    assert by_method[("requests", "get")].first_arg == "https://api.example.com/status"
    assert {call.owner for call in result.calls} == {"shop.client#sync"}


def test_plain_module_yields_nothing() -> None:
    """No routes, no calls: empty result, never an error."""
    result = extract_python_boundary("shop/util.py", "def add(a, b):\n    return a + b\n")
    assert result.servers == ()
    assert result.calls == ()
