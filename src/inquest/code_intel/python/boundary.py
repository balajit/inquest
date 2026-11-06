"""Python framework boundary extraction. Declared routes, never behavior.

Tree-sitter walk over one file: route decorators across the common shapes
(FastAPI/Starlette @app.get et al, Flask @app.route, aiohttp @routes.get),
router factories carrying path prefixes (APIRouter, Blueprint, or any call
with a literal prefix=/url_prefix=), and programmatic route registration
(aiohttp add_get/add_route/add_routes, web.get). Module-level HTTP calls
with literal URLs (httpx, requests) become call sites for the join.
Every record carries its declaration span; dynamic semantics stay out.
"""

from __future__ import annotations

from dataclasses import dataclass
from dataclasses import field as dc_field

from pydantic import BaseModel, ConfigDict, Field
from tree_sitter import Node

from inquest.code_intel.capabilities import CapabilityDescriptor
from inquest.code_intel.grammars import LanguageName, get_parser
from inquest.code_intel.java.boundary import ServerMapping

_ROUTE_METHODS = frozenset({"get", "post", "put", "delete", "patch", "head", "options"})

_HTTP_METHODS = {
    "get": ("GET",),
    "post": ("POST",),
    "put": ("PUT",),
    "delete": ("DELETE",),
    "patch": ("PATCH",),
    "head": ("HEAD",),
    "options": ("OPTIONS",),
}


class PythonCallSite(BaseModel):
    """One invocation with a literal first argument. Module calls included."""

    model_config = ConfigDict(frozen=True)

    owner: str = Field(min_length=1, description="Dotted module plus enclosing function.")
    receiver: str = Field(min_length=1, description="Receiver name or module.")
    method: str = Field(min_length=1, description="Invoked method name as written.")
    first_arg: str | None = Field(
        default=None, description="First argument when a plain string literal."
    )
    line: int = Field(ge=1, description="Call-site line, 1-based.")
    path: str = Field(min_length=1, description="Repo-relative file path.")


class PythonBoundaryResult(BaseModel):
    """Boundary declarations for one file, in walk order."""

    model_config = ConfigDict(frozen=True)

    servers: tuple[ServerMapping, ...] = Field(default_factory=tuple)
    calls: tuple[PythonCallSite, ...] = Field(default_factory=tuple)


def _text(data: bytes, node: Node) -> str:
    """Decode a node strictly from the raw source bytes."""
    start, end = node.start_byte, node.end_byte
    if not 0 <= start <= end <= len(data):
        return ""
    return data[start:end].decode("utf-8", errors="replace")


def _unquote(text: str) -> str:
    """Strip one pair of quotes: single, double, or triple."""
    stripped = text.strip()
    for quote in ('"""', "'''", '"', "'"):
        if len(stripped) >= 2 * len(quote) and stripped.startswith(quote):
            if stripped.endswith(quote):
                return stripped[len(quote) : -len(quote)]
            break
    return stripped


def _string_value(node: Node, data: bytes) -> str | None:
    """Decoded string literal, or None when the value is not a plain string."""
    if node.type == "string":
        return _unquote(_text(data, node))
    return None


def _call_parts(node: Node, data: bytes) -> tuple[str, str] | None:
    """(receiver root, method) for a call node, or None when not a.b(...)."""
    func = node.child_by_field_name("function")
    if func is None or func.type != "attribute":
        return None
    method_node = func.child_by_field_name("attribute")
    obj = func.child_by_field_name("object")
    if method_node is None or obj is None:
        return None
    method = _text(data, method_node)
    root = obj
    while root.type == "attribute":
        inner = root.child_by_field_name("object")
        if inner is None:
            return None
        root = inner
    if root.type != "identifier":
        return None
    return _text(data, root), method


def _string_args(node: Node, data: bytes) -> tuple[list[str], dict[str, Node]]:
    """Positional string literals plus keyword args (name to raw node)."""
    positionals: list[str] = []
    keywords: dict[str, Node] = {}
    args = node.child_by_field_name("arguments")
    if args is None:
        return positionals, keywords
    for child in args.children:
        if child.type == "string":
            value = _string_value(child, data)
            if value is not None:
                positionals.append(value)
        elif child.type == "keyword_argument":
            name_node = child.child_by_field_name("name")
            value_node = child.child_by_field_name("value")
            if name_node is not None and value_node is not None:
                keywords[_text(data, name_node)] = value_node
    return positionals, keywords


def _method_list(value: Node, data: bytes) -> tuple[str, ...]:
    """Method names from a methods=[...] list, uppercased, in order."""
    found: list[str] = []
    if value.type == "list":
        for child in value.children:
            if child.type == "string":
                text = _string_value(child, data)
                if text and text.upper() not in found:
                    found.append(text.upper())
    elif value.type == "string":
        text = _string_value(value, data)
        if text and text.upper() not in found:
            found.append(text.upper())
    return tuple(found)


def _normalize_path_template(segment: str) -> str:
    """Canonical path template: leading slash, no trailing slash."""
    text = segment.strip()
    if not text:
        return ""
    if not text.startswith("/"):
        text = "/" + text
    while len(text) > 1 and text.endswith("/"):
        text = text[:-1]
    return text


def _compose_paths(base: str, segments: list[str]) -> list[str]:
    """Join a router prefix with method segments, normalized, deduped."""
    composed: list[str] = []
    for segment in segments:
        joined = (base.rstrip("/") + "/" + segment.lstrip("/")) if base else segment
        normalized = _normalize_path_template(joined)
        if normalized and normalized not in composed:
            composed.append(normalized)
    return composed


def _prefix_kwargs(keywords: dict[str, Node], data: bytes) -> str:
    """Router prefix from prefix=/url_prefix= kwargs, empty when absent."""
    for key in ("prefix", "url_prefix"):
        node = keywords.get(key)
        if node is not None and isinstance(node, Node) and node.type == "string":
            value = _string_value(node, data)
            if value:
                return _normalize_path_template(value)
    return ""


def extract_python_boundary(path: str, text: str) -> PythonBoundaryResult:
    """Extract route decorators, router prefixes, and module HTTP calls."""

    @dataclass
    class _RouteEntry:
        methods: list[str] = dc_field(default_factory=list)
        line: int = 1
        receivers: list[str] = dc_field(default_factory=list)

    data = text.encode("utf-8")
    # Hold the tree for the whole walk: nodes borrow from it.
    tree = get_parser(LanguageName.PYTHON).parse(data)
    root = tree.root_node
    clean = path.lstrip("/")
    stem = clean.rsplit(".", 1)[0] if "." in clean.rsplit("/", 1)[-1] else clean
    module = stem.replace("/", ".")
    router_bases: dict[str, str] = {}
    routes: dict[str, _RouteEntry] = {}
    calls: list[PythonCallSite] = []

    def _record_route(receiver: str, at_path: str, methods: tuple[str, ...], line: int) -> None:
        base = router_bases.get(receiver, "")
        for composed in _compose_paths(base, [at_path] if at_path else [""]):
            entry = routes.setdefault(composed, _RouteEntry(line=line))
            for method in methods:
                if method not in entry.methods:
                    entry.methods.append(method)
            if receiver and receiver not in entry.receivers:
                entry.receivers.append(receiver)

    def _decorator_route(node: Node) -> None:
        """One @receiver.method(path, ...) decorator on a function."""
        for child in node.children:
            if child.type != "call":
                continue
            parts = _call_parts(child, data)
            if parts is None:
                continue
            receiver, method = parts
            if receiver == "mock":
                continue
            positionals, keywords = _string_args(child, data)
            at_path = positionals[0] if positionals else ""
            normalized = _normalize_path_template(at_path)
            if method == "route":
                methods = _method_list(keywords["methods"], data) if "methods" in keywords else ()
                if normalized:
                    _record_route(receiver, normalized, methods, node.start_point.row + 1)
            elif method == "api_route":
                methods = _method_list(keywords["methods"], data) if "methods" in keywords else ()
                if normalized:
                    _record_route(receiver, normalized, methods, node.start_point.row + 1)
            elif method in _ROUTE_METHODS:
                if normalized:
                    _record_route(
                        receiver, normalized, _HTTP_METHODS[method], node.start_point.row + 1
                    )

    def _register_call(node: Node, line: int, owner: str) -> None:
        """Programmatic route registration and module HTTP calls."""
        parts = _call_parts(node, data)
        if parts is None:
            return
        receiver, method = parts
        positionals, keywords = _string_args(node, data)
        if method in ("add_get", "add_post", "add_put", "add_delete", "add_patch"):
            add_method = (method.removeprefix("add_").upper(),)
            if positionals:
                _record_route_with_base(positionals[0], add_method, line)
            return
        if method == "add_route" and len(positionals) >= 2:
            route_method: tuple[str, ...] = (positionals[0].upper(),) if positionals[0] else ()
            _record_route_with_base(positionals[1], route_method, line)
            return
        if method == "add_routes":
            _walk_add_routes(node, line)
            return
        if receiver in ("web",) and method in _ROUTE_METHODS:
            if positionals:
                _record_route_with_base(positionals[0], _HTTP_METHODS[method], line)
            return
        if receiver in ("httpx", "requests") and method in _ROUTE_METHODS:
            first = positionals[0] if positionals else None
            calls.append(
                PythonCallSite(
                    owner=owner,
                    receiver=receiver,
                    method=method,
                    first_arg=first,
                    line=line,
                    path=path,
                )
            )

    def _record_route_with_base(at_path: str, methods: tuple[str, ...], line: int) -> None:
        normalized = _normalize_path_template(at_path)
        if normalized:
            _record_route("", normalized, methods, line)

    def _walk_add_routes(node: Node, line: int) -> None:
        """Recurse into add_routes([...]) list elements (web.get(...) calls)."""
        for child in node.children:
            if child.type == "argument_list":
                for item in child.children:
                    if item.type == "list":
                        for element in item.children:
                            if element.type == "call":
                                _register_call(element, element.start_point.row + 1, module)
                    elif item.type == "call":
                        _register_call(item, item.start_point.row + 1, module)

    def _visit(node: Node, owner: str) -> None:
        if node.type == "assignment":
            left = node.child_by_field_name("left")
            right = node.child_by_field_name("right")
            if (
                left is not None
                and left.type == "identifier"
                and right is not None
                and right.type == "call"
            ):
                _, keywords = _string_args(right, data)
                prefix = _prefix_kwargs(keywords, data)
                if prefix:
                    router_bases[_text(data, left)] = prefix
        if node.type == "decorated_definition":
            for child in node.children:
                if child.type == "decorator":
                    _decorator_route(child)
        if node.type == "call":
            _register_call(node, node.start_point.row + 1, owner)
        if node.type in ("function_definition",):
            name_node = node.child_by_field_name("name")
            name = _text(data, name_node) if name_node is not None else ""
            child_owner = f"{module}#{name}" if name else owner
            for child in node.children:
                _visit(child, child_owner)
            return
        for child in node.children:
            _visit(child, owner)

    _visit(root, module)
    servers: list[ServerMapping] = []
    if routes:
        methods = sorted({method for entry in routes.values() for method in entry.methods})
        servers.append(
            ServerMapping(
                owner=module,
                paths=tuple(sorted(routes)),
                http_methods=tuple(methods),
                line=1,
                path=path,
            )
        )
    return PythonBoundaryResult(servers=tuple(servers), calls=tuple(calls))


__all__ = [
    "PythonBoundaryResult",
    "PythonCallSite",
    "SUPPORTS",
    "extract_python_boundary",
]


SUPPORTS = CapabilityDescriptor(
    languages=("python",),
    servers=("fastapi", "starlette", "flask", "aiohttp"),
    clients=("httpx", "requests"),
    kinds=("route", "client", "server"),
)
"""What this extractor understands. The registry aggregates it; never hand-edit elsewhere."""
