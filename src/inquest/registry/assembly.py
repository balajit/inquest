"""Registry assembly. Connections from declarations plus onboarding capture.

Pure functions: client declarations and bean bindings become ServiceConnection
rows, a known-target map resolves them, and onboarding stamps one
RepositoryDetails with both digests. Resolution never guesses — anything
unproven stays UNRESOLVED with its reason.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import Literal

from inquest.code_intel.java.boundary import (
    BeanDecl,
    JavaBoundaryResult,
    JavaCallSite,
    RestClientDecl,
    ServerMapping,
)
from inquest.code_intel.python.boundary import PythonCallSite
from inquest.registry.model import RepositoryDetails, ServiceConnection
from inquest.registry.services import stamp_details
from inquest.routing.model import RepoEntry
from inquest.routing.services import inventory_digest

_CAMEL_SPLIT_RE = re.compile(r"[A-Z]+(?![a-z])|[A-Z][a-z0-9]*|[a-z0-9]+")

_NOISE_TOKENS = frozenset(
    {"rest", "client", "endpoint", "bean", "proxy", "connector", "handler", "service"}
)


def _logical_from_config_key(config_key: str) -> str:
    """Strip the endpoint suffix: browse-endpoint becomes browse."""
    if config_key.endswith("-endpoint"):
        return config_key[: -len("-endpoint")]
    return config_key


def _logical_for_client(decl: RestClientDecl) -> tuple[str, str]:
    """Logical service id plus reason note. Placeholders and URLs never resolve blind.

    Prefers the declared Feign service name, then the config key with any
    ${...} wrapper unwrapped and the endpoint suffix stripped. A raw URL or
    unparsable placeholder stays as-is and resolves to nothing downstream.
    """
    service = (decl.service or "").strip()
    if service:
        return service, "declared-service"
    key = (decl.config_key or "").strip()
    if not key:
        return decl.name.strip(), "type-name"
    if key.startswith("${") and key.endswith("}"):
        inner = key[2:-1].strip()
        inner_key, _, _ = inner.partition(":")
        inner_key = inner_key.strip()
        if inner_key:
            return _logical_from_config_key(inner_key), "placeholder-key"
        return key, "placeholder-only"
    if "://" in key:
        return key, "url-only"
    return _logical_from_config_key(key), "logical-only"


def _logical_from_bean_name(name: str) -> str:
    """Condense a bean name to its significant tokens: browseRestClient -> browse.

    Framework-noise tokens (rest, client, endpoint, bean, proxy, connector,
    handler) carry no service identity and are dropped; the rest compound
    back together, mirroring service-name conventions.
    """
    tokens = [piece.lower() for piece in _CAMEL_SPLIT_RE.findall(name)]
    significant = [token for token in tokens if token not in _NOISE_TOKENS]
    return "".join(significant) or name.lower()


def connection_from_client(decl: RestClientDecl, from_repo: str) -> ServiceConnection:
    """One edge per declared REST client. Target resolution happens later."""
    logical, reason = _logical_for_client(decl)
    return ServiceConnection(
        from_repo_root=from_repo,
        to_qualified=None,
        to_logical=logical,
        via=f"rest-client:{decl.name}",
        paths=decl.paths,
        status="UNRESOLVED",
        reason=reason,
        evidence={"config_key": decl.config_key, "kind": decl.kind, "service": decl.service},
    )


def connection_from_bean(bean: BeanDecl, endpoint_key: str, from_repo: str) -> ServiceConnection:
    """One edge per endpoint-backed bean. Return type recorded as evidence."""
    return ServiceConnection(
        from_repo_root=from_repo,
        to_qualified=None,
        to_logical=_logical_from_bean_name(bean.name),
        via=f"bean:{bean.name}",
        status="UNRESOLVED",
        reason="logical-only",
        evidence={"endpoint_key": endpoint_key, "return_type": bean.return_type},
    )


def connections_for_boundary(
    result: JavaBoundaryResult, from_repo: str
) -> tuple[ServiceConnection, ...]:
    """Build registry edges from one extracted file. Pure, no resolution.

    Client edges carry their declared service or config key; bean edges join
    to the first value/config/qualifier binding on the same factory method
    for evidence, falling back to empty when the bean has no endpoint key.
    Call sites on known client-typed fields become programmatic client edges.
    Resolution stays a separate explicit step.
    """
    by_owner: dict[str, list[str]] = {}
    for binding in result.bindings:
        if binding.kind in ("value", "config_property", "qualifier"):
            by_owner.setdefault(binding.owner, []).append(binding.key)
    edges: list[ServiceConnection] = [
        connection_from_client(client, from_repo) for client in result.clients
    ]
    for bean in result.beans:
        candidates = by_owner.get(bean.owner, [])
        edges.append(connection_from_bean(bean, candidates[0] if candidates else "", from_repo))
    field_types: dict[tuple[str, str], str] = {}
    for field in result.fields:
        owner_type = field.owner
        field_types[(owner_type, field.name)] = _simple_type_name(field.type_name)
    for call in result.calls:
        owner_type = call.owner.rsplit("#", 1)[0]
        receiver_type = field_types.get((owner_type, call.receiver))
        if receiver_type is None:
            continue
        kind = _PROGRAMMATIC_CLIENT_KINDS.get(receiver_type)
        if kind is None:
            continue
        allowed = _SOAP_CALL_METHODS if kind == "soap" else _REST_CALL_METHODS
        if call.method not in allowed:
            continue
        edges.append(connection_from_callsite(call, receiver_type, kind, from_repo))
    return tuple(edges)


_PROGRAMMATIC_CLIENT_KINDS = {
    "RestTemplate": "rest-template",
    "RestOperations": "rest-template",
    "WebClient": "rest-template",
    "RestClient": "rest-template",
    "WebServiceTemplate": "soap",
}

_PROGRAMMATIC_MODULE_CLIENTS = {
    "httpx": "rest-template",
    "requests": "rest-template",
}

_PROGRAMMATIC_HTTP_METHODS = frozenset({"get", "post", "put", "delete", "patch", "head", "options"})


def connections_for_python_calls(
    calls: tuple[PythonCallSite, ...], from_repo: str
) -> tuple[ServiceConnection, ...]:
    """One edge per module-level HTTP call with a literal URL or path.

    httpx/requests receivers are the module itself, so no field-type
    resolution is needed: the receiver names the client directly. Method
    names are lowercase HTTP verbs, unlike the Java programmatic shapes.
    """
    edges: list[ServiceConnection] = []
    for call in calls:
        kind = _PROGRAMMATIC_MODULE_CLIENTS.get(call.receiver)
        if kind is None or call.method not in _PROGRAMMATIC_HTTP_METHODS:
            continue
        edges.append(connection_from_callsite(call, call.receiver, kind, from_repo))
    return tuple(edges)


_REST_CALL_METHODS = frozenset(
    {
        "exchange",
        "getForObject",
        "getForEntity",
        "postForObject",
        "postForEntity",
        "put",
        "delete",
        "patchForObject",
        "headForHeaders",
        "optionsForAllow",
        "execute",
    }
)

_SOAP_CALL_METHODS = frozenset({"marshalSendAndReceive", "sendAndReceive"})


def connection_from_callsite(
    call: JavaCallSite | PythonCallSite, receiver_type: str, kind: str, from_repo: str
) -> ServiceConnection:
    """One edge per programmatic call on a known client-typed field.

    The URL is evidence, never identity: a literal URL or path stays as-is
    with a programmatic reason, anything else keeps the receiver as the
    logical anchor. Status never changes here.
    """
    url = (call.first_arg or "").strip()
    if "://" in url:
        logical, reason = url, "programmatic-url"
        path_part = url.split("://", 1)[1]
        slash = path_part.find("/")
        paths = (
            (_normalize_url_path(path_part[slash:]),)
            if slash >= 0 and _normalize_url_path(path_part[slash:])
            else ()
        )
    elif url:
        logical, reason = url, "programmatic-path"
        normalized = _normalize_url_path(url)
        paths = (normalized,) if normalized else ()
    else:
        logical, reason = f"{receiver_type}#{call.receiver}", "programmatic-variable"
        paths = ()
    return ServiceConnection(
        from_repo_root=from_repo,
        to_qualified=None,
        to_logical=logical,
        via=f"rest-client:{call.owner.rsplit('#', 1)[0]}#{call.receiver}",
        paths=paths,
        status="UNRESOLVED",
        reason=reason,
        evidence={
            "config_key": None,
            "kind": kind,
            "service": None,
            "receiver": call.receiver,
            "receiver_type": receiver_type,
            "method": call.method,
            "url": url or None,
        },
    )


def _normalize_url_path(path: str) -> str:
    """Slash-normalized path from a URL or relative reference."""
    text = (path or "").split("?", 1)[0].split("#", 1)[0].strip()
    if not text:
        return ""
    if not text.startswith("/"):
        text = "/" + text
    while len(text) > 1 and text.endswith("/"):
        text = text[:-1]
    return text


def _simple_type_name(qualified: str) -> str:
    """Simple name from a declared type: strips generics, arrays, packages."""
    text = (qualified or "").strip()
    text = re.sub(r"<[^<>]*>", "", text).strip()
    text = text.rstrip("[]").strip()
    return text.rsplit(".", 1)[-1].strip()


def connections_for_corpus(
    files: Iterable[tuple[str, JavaBoundaryResult]], from_repo: str
) -> tuple[ServiceConnection, ...]:
    """Build registry edges for a whole repo with cross-file bean matching.

    Pure, no resolution. Per-file edges come from connections_for_boundary;
    then each client edge is matched against every bean in the corpus by
    exact simple return-type name. One match enriches the client edge with
    the bean name and its endpoint key; several matches record the
    candidates and stay silent on the key. Status never changes here —
    evidence only, resolution stays a separate explicit step.
    """
    ordered = sorted(files, key=lambda item: item[0])
    per_file = [(path, connections_for_boundary(result, from_repo)) for path, result in ordered]
    bean_index: dict[str, list[tuple[str, str]]] = {}
    for _, result in ordered:
        by_owner: dict[str, list[str]] = {}
        for binding in result.bindings:
            if binding.kind in ("value", "config_property", "qualifier"):
                by_owner.setdefault(binding.owner, []).append(binding.key)
        for bean in result.beans:
            simple = _simple_type_name(bean.return_type)
            if not simple:
                continue
            keys = by_owner.get(bean.owner, [])
            bean_index.setdefault(simple, []).append((bean.name, keys[0] if keys else ""))
    enriched: list[ServiceConnection] = []
    for _, edges in per_file:
        for edge in edges:
            if not edge.via.startswith("rest-client:"):
                enriched.append(edge)
                continue
            simple = _simple_type_name(edge.via.removeprefix("rest-client:"))
            candidates = bean_index.get(simple, [])
            if len(candidates) == 1:
                (bean_name, endpoint_key) = candidates[0]
                evidence = dict(edge.evidence)
                evidence["matched_bean"] = bean_name
                if endpoint_key:
                    evidence["endpoint_key"] = endpoint_key
                enriched.append(edge.model_copy(update={"evidence": evidence}))
            elif candidates:
                evidence = dict(edge.evidence)
                evidence["candidate_beans"] = sorted(name for name, _ in candidates)
                enriched.append(edge.model_copy(update={"evidence": evidence}))
            else:
                enriched.append(edge)
    return tuple(enriched)


def connections_via_paths(
    edges: tuple[ServiceConnection, ...],
    servers: tuple[ServerMapping, ...],
) -> tuple[ServiceConnection, ...]:
    """Enrich client edges with controllers exposing the same paths.

        Pure, evidence-only. A client path meeting exactly one controller's
    exposed path records matched_controller plus the shared paths; several
    controllers record a candidate_controllers list. Swagger evidence rides
    along: nickname_match when a shared path restates a Swagger nickname,
    server_hidden when it is doc-hidden. A controller never matches its own
    client contract. Paths meet on exact normalized templates (:var and
    {var} canonicalize at extraction, so no guessing happens here).
    Status and reason never change.
    """
    by_path: dict[str, list[str]] = {}
    by_owner: dict[str, ServerMapping] = {}
    for server in servers:
        by_owner.setdefault(server.owner, server)
        for exposed in server.paths:
            owners = by_path.setdefault(exposed, [])
            if server.owner not in owners:
                owners.append(server.owner)
    enriched: list[ServiceConnection] = []
    for edge in edges:
        if not edge.via.startswith("rest-client:") or not edge.paths:
            enriched.append(edge)
            continue
        own = edge.via.removeprefix("rest-client:")
        matched: dict[str, list[str]] = {}
        for path in edge.paths:
            owners = sorted(owner for owner in by_path.get(path, []) if owner != own)
            if owners:
                matched[path] = owners
        if not matched:
            enriched.append(edge)
            continue
        evidence = dict(edge.evidence)
        evidence["matched_paths"] = sorted(matched)
        controllers = sorted({owner for owners in matched.values() for owner in owners})
        if len(controllers) == 1:
            evidence["matched_controller"] = controllers[0]
            matched_server = by_owner.get(controllers[0])
            if matched_server is not None:
                shared = set(matched)
                if shared & set(matched_server.operation_nicknames):
                    evidence["nickname_match"] = True
                if shared & set(matched_server.hidden_paths):
                    evidence["server_hidden"] = True
        else:
            evidence["candidate_controllers"] = controllers
        enriched.append(edge.model_copy(update={"evidence": evidence}))
    return tuple(enriched)


def resolve_connections(
    connections: tuple[ServiceConnection, ...], known: Mapping[str, str]
) -> tuple[ServiceConnection, ...]:
    """Resolve edges against known logical-or-qualified to repo_root targets.

    Matching is case-insensitive; service names compound and case varies
    across bean names, config keys, and inventory spellings.
    """
    folded = {key.casefold(): target for key, target in known.items()}
    resolved: list[ServiceConnection] = []
    for connection in connections:
        target = None
        if connection.to_qualified is not None:
            target = folded.get(connection.to_qualified.casefold())
        if target is None:
            target = folded.get(connection.to_logical.casefold())
        if target is None:
            resolved.append(connection)
            continue
        resolved.append(
            connection.model_copy(
                update={
                    "status": "RESOLVED",
                    "reason": f"target:{target}",
                }
            )
        )
    return tuple(resolved)


def onboard_repository(
    tenant_id: str,
    repo_root: str,
    name: str,
    services: tuple[str, ...],
    datasources: tuple[str, ...],
    summary: str,
    connections: tuple[ServiceConnection, ...] = (),
    owns: tuple[str, ...] = (),
    aliases: tuple[str, ...] = (),
    exposed_paths: tuple[str, ...] = (),
    kind: Literal["service", "library"] = "library",
    provides: tuple[str, ...] = (),
    datasource_schemas: dict[str, list[str]] | None = None,
    ignored_findings: tuple[str, ...] = (),
    responsibilities: str = "",
    workflows: str = "",
    source_revision: str = "",
    evidence: dict[str, object] | None = None,
) -> RepositoryDetails:
    """Capture one tenant repo at onboarding. Curated text is never mined.

    summary is capped at 50 words by the model validator. responsibilities
    and workflows are unbounded here; the prompt-rendering budget truncates
    them at render time, never at capture time.
    """
    text = summary.strip()
    details = RepositoryDetails(
        tenant_id=tenant_id,
        repo_root=repo_root,
        name=name,
        kind=kind,
        services=services,
        provides=provides,
        external_services=connections,
        datasources=datasources,
        datasource_schemas=dict(datasource_schemas or {}),
        ignored_findings=ignored_findings,
        owns=owns,
        aliases=aliases,
        exposed_paths=exposed_paths,
        summary=text,
        responsibilities=responsibilities.strip(),
        workflows=workflows.strip(),
        source_revision=source_revision,
        evidence=dict(evidence or {}),
    )
    return stamp_details(details)


def project_inventory(
    details: tuple[RepositoryDetails, ...],
) -> tuple[tuple[RepoEntry, ...], str]:
    """Project registry rows to the router inventory snapshot plus its digest."""
    from inquest.registry.services import to_repo_entry

    entries = tuple(to_repo_entry(item) for item in sorted(details, key=lambda d: d.repo_root))
    return entries, inventory_digest(entries)


__all__ = [
    "connection_from_bean",
    "connection_from_callsite",
    "connection_from_client",
    "connection_from_callsite",
    "connections_for_boundary",
    "connections_for_corpus",
    "connections_for_python_calls",
    "connections_via_paths",
    "onboard_repository",
    "project_inventory",
    "resolve_connections",
]
