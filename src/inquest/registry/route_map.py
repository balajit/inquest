"""Service route map. Topology projection over servers plus client edges.

Pure functions: servers and connections become service nodes and graded
edges, nothing guessed. Service identity resolves through an open registry
of resolvers. Built-ins form one hierarchy: the directory prefix anchors,
package tails and documented labels corroborate but never contradict (a
label that names another system is affinity, not a conflict — it rides as
a node tag). Genuinely independent operator resolvers register alongside;
when one of those disagrees with the anchor, the node splits and stays
visible instead of guessing. Semantically equivalent annotations live in
one equivalence class, so a new operator annotation registers a resolver
instead of reopening the core.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from inquest.code_intel.java.boundary import ServerMapping
from inquest.registry.model import ServiceConnection

IdentityGrade = Literal["strong", "firm", "split"]
"""Agreement grade. Strong when resolvers converge, firm on one voter,
split when voters disagree; split never resolves, it stays visible."""

EdgeGrade = Literal["matched", "ambiguous", "external"]
"""Evidence grade. Matched meets one controller, ambiguous lists
candidates, external leaves the corpus for an out-of-bounds stub."""


class RouteOperation(BaseModel):
    """One operation on a route. Method plus path, with how it was found."""

    model_config = ConfigDict(frozen=True)

    method: str = Field(default="", description="HTTP method, empty when undeclared.")
    path: str = Field(min_length=1, description="Exposed or invoked path template.")
    client_kind: str = Field(default="", description="Client flavor behind the call.")
    config_key: str | None = Field(default=None, description="Endpoint key, if declared.")
    soap: bool = Field(default=False, description="SOAP action, annotated differently.")
    nickname_match: bool = Field(default=False, description="Path restates a nickname.")
    server_hidden: bool = Field(default=False, description="Doc-hidden yet consumed.")


class RouteEdge(BaseModel):
    """One consumer-to-provider route. Operations, never bare adjacency."""

    model_config = ConfigDict(frozen=True)

    consumer: str = Field(min_length=1, description="Calling service key.")
    provider: str = Field(min_length=1, description="Serving service or external key.")
    grade: EdgeGrade = Field(description="Matched, ambiguous, or external.")
    self_edge: bool = Field(default=False, description="Consumer calls itself.")
    out_of_bounds: bool = Field(
        default=False, description="Provider leaves the corpus; external by proof."
    )
    client_kind: str = Field(default="", description="Client flavor behind the edge.")
    config_key: str | None = Field(default=None, description="Endpoint key, if declared.")
    soap: bool = Field(default=False, description="SOAP action edge, annotated differently.")
    operations: tuple[RouteOperation, ...] = Field(
        default=(), description="Operations on this route, path-ordered."
    )


class RouteNode(BaseModel):
    """One service node. Controllers plus the paths they expose."""

    model_config = ConfigDict(frozen=True)

    service: str = Field(min_length=1, description="Canonical key: repo/service-dir.")
    repo: str = Field(default="", description="Owning repo alias; empty for externals.")
    identity_grade: IdentityGrade = Field(description="Resolver agreement grade.")
    identity_candidates: tuple[str, ...] = Field(
        default=(), description="Split proposals; empty unless identity split."
    )
    controllers: tuple[str, ...] = Field(default=(), description="Qualified owners.")
    exposed_paths: tuple[str, ...] = Field(default=(), description="Server paths.")
    labels: tuple[str, ...] = Field(default=(), description="Documented labels.")
    hidden_paths: tuple[str, ...] = Field(default=(), description="Doc-hidden paths.")
    out_of_bounds: bool = Field(default=False, description="External stub, never mined.")


class RouteMap(BaseModel):
    """The service connectivity graph. Digest-pinned, tenant-scoped."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str = Field(min_length=1, description="Owning tenant.")
    corpus_digest: str = Field(default="", description="Extraction snapshot behind it.")
    registry_digest: str = Field(default="", description="Curation provenance.")
    nodes: tuple[RouteNode, ...] = Field(default=(), description="Service key order.")
    edges: tuple[RouteEdge, ...] = Field(default=(), description="Consumer, provider, grade order.")
    digest: str = Field(default="", description="Canonical content hash.")


class IdentityCandidate(BaseModel):
    """One resolver's service proposal for a file or controller."""

    model_config = ConfigDict(frozen=True)

    service: str = Field(min_length=1, description="Proposed canonical key.")
    resolver: str = Field(min_length=1, description="Resolver name.")
    normalized: str = Field(min_length=1, description="Comparison form.")


ResolverFn = Callable[[str, str, str], tuple[IdentityCandidate, ...]]
"""Resolver signature: repo alias, repo-relative file path, and controller
owner yield zero or more candidates. Abstention is a first-class answer."""


@dataclass
class _NodeAcc:
    """Mutable node accumulator. Folded into RouteNode at build end."""

    repo: str
    external: bool = False
    grade: IdentityGrade = "firm"
    candidates: tuple[str, ...] = ()
    controllers: list[str] = field(default_factory=list)
    paths: list[str] = field(default_factory=list)


_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")


def normalize_service_name(text: str) -> str:
    """Comparison form: lowercase, alnum only, trailing service dropped.

    cart-service, CartService, and CTP-Localization (against
    ctp-localization-service) meet here; display names never change.
    """
    folded = _NON_ALNUM_RE.sub("", text.lower())
    return folded[: -len("service")] if folded.endswith("service") else folded


def dir_prefix_resolver(repo: str, path: str, owner: str) -> tuple[IdentityCandidate, ...]:
    """Directory prefix: first repo-relative segment. Total, always votes."""
    _ = owner
    segment = (path or "").strip().strip("/").split("/", 1)[0]
    if not segment:
        return ()
    return (
        IdentityCandidate(
            service=f"{repo}/{segment}",
            resolver="dir-prefix",
            normalized=normalize_service_name(segment),
        ),
    )


def package_resolver(repo: str, path: str, owner: str) -> tuple[IdentityCandidate, ...]:
    """Package corroboration: enclosing package tail confirmed, never invented.

    Votes only when the owner carries a dotted package whose tail is
    non-trivial; the merge step decides agreement against the directory.
    """
    _ = (repo, path)
    enclosing, _, _ = owner.rpartition(".")
    tail = enclosing.rsplit(".", 1)[-1] if enclosing else ""
    if len(tail) < 2 or not normalize_service_name(tail):
        return ()
    return (
        IdentityCandidate(
            service=tail, resolver="package", normalized=normalize_service_name(tail)
        ),
    )


def label_resolver(
    labels: tuple[str, ...],
) -> ResolverFn:
    """Documented labels: @Api value, @Tag name, Swagger summaries as one class.

    Each label proposes itself; agreement with the directory normal form is
    decided at merge. Labels that match nothing simply abstain by mismatch.
    """

    def resolve(repo: str, path: str, owner: str) -> tuple[IdentityCandidate, ...]:
        _ = (repo, path, owner)
        found: list[IdentityCandidate] = []
        for label in labels:
            normalized = normalize_service_name(label)
            if normalized and all(item.service != label for item in found):
                found.append(
                    IdentityCandidate(service=label, resolver="label", normalized=normalized)
                )
        return tuple(found)

    return resolve


_BUILTIN_RESOLVERS = frozenset({"dir-prefix", "package", "label"})
"""Built-in hierarchy: the directory anchors; package and label corroborate.
Only independently registered resolvers can split a node."""


def _merge_identity(
    candidates: tuple[IdentityCandidate, ...], fallback: str
) -> tuple[str, IdentityGrade, tuple[str, ...]]:
    """Converge resolver votes. The directory anchors: built-in corroboration
    strengthens to strong, a lone anchor stays firm, and only an independent
    resolver disagreeing with the anchor splits — its proposals stay visible
    alongside the anchor instead of guessing."""
    anchors = [item for item in candidates if item.resolver == "dir-prefix"]
    if not anchors:
        return fallback, "firm", ()
    anchor = anchors[0].normalized
    corroborated = any(
        item.normalized == anchor
        for item in candidates
        if item.resolver in _BUILTIN_RESOLVERS and item.resolver != "dir-prefix"
    )
    outsiders = sorted(
        {
            item.service
            for item in candidates
            if item.resolver not in _BUILTIN_RESOLVERS and item.normalized != anchor
        }
    )
    if outsiders:
        return fallback, "split", tuple([fallback, *outsiders])
    return fallback, ("strong" if corroborated else "firm"), ()


def _scope_of(path: str, repo_roots: Mapping[str, str]) -> tuple[str, str]:
    """Repo plus service dir for a file path. Longest root wins; the first
    segment under it is the service. Unknown paths stay unscoped."""
    repo, _, relative = _relative(path, repo_roots)
    segment = relative.split("/", 1)[0] if relative else ""
    if repo and segment:
        return repo, segment
    return "", ""


def _relative(path: str, repo_roots: Mapping[str, str]) -> tuple[str, str, str]:
    """Repo alias, root, and repo-relative path. Longest root wins."""
    for repo, root in sorted(repo_roots.items(), key=lambda item: -len(item[1])):
        prefix = root.rstrip("/")
        if path == prefix or path.startswith(prefix + "/"):
            return repo, root, path[len(prefix) :].lstrip("/")
    return "", "", ""


def build_route_map(
    servers: tuple[ServerMapping, ...],
    edges: tuple[ServiceConnection, ...],
    *,
    tenant_id: str,
    corpus_digest: str = "",
    registry_digest: str = "",
    repo_roots: Mapping[str, str] | None = None,
    type_files: Mapping[str, str] | None = None,
    extra_resolvers: tuple[tuple[str, ResolverFn], ...] = (),
) -> RouteMap:
    """Project servers plus client edges into service nodes and graded routes.

    Nodes key on repo/service-dir through the identity registry; edges key
    on the consumer's service to the provider's service (or an out-of-bounds
    external stub when resolution leaves the corpus). Ambiguous joins fan
    out one edge per candidate; self calls stay flagged, SOAP stays marked.
    type_files maps qualified type names to file paths so client contracts
    attribute to the service that declares them.
    """
    roots = dict(repo_roots or {})
    files = dict(type_files or {})
    acc: dict[str, _NodeAcc] = {}
    acc_labels: dict[str, set[str]] = {}
    acc_hidden: dict[str, set[str]] = {}

    def ensure(service: str, repo: str, external: bool = False) -> _NodeAcc:
        record = acc.get(service)
        if record is None:
            record = _NodeAcc(repo=repo, external=external)
            acc[service] = record
        return record

    for server in servers:
        repo, segment = _scope_of(server.path, roots)
        if not repo:
            continue
        directory = f"{repo}/{segment}"
        _, _, relative = _relative(server.path, roots)
        votes: list[IdentityCandidate] = list(dir_prefix_resolver(repo, relative, server.owner))
        votes.extend(package_resolver(repo, relative, server.owner))
        votes.extend(label_resolver(server.operation_labels)(repo, relative, server.owner))
        for _, resolver in extra_resolvers:
            votes.extend(resolver(repo, relative, server.owner))
        _, grade, split = _merge_identity(tuple(votes), directory)
        canonical = directory
        record = ensure(canonical, repo)
        if server.owner not in record.controllers:
            record.controllers.append(server.owner)
        for exposed in server.paths:
            if exposed not in record.paths:
                record.paths.append(exposed)
        if grade == "split":
            record.grade = "split"
            record.candidates = split
        elif grade == "strong":
            record.grade = "strong"
        acc_labels.setdefault(canonical, set()).update(server.operation_labels)
        acc_hidden.setdefault(canonical, set()).update(server.hidden_paths)

    route_edges: list[RouteEdge] = []
    for edge in edges:
        if not edge.via.startswith("rest-client:"):
            continue
        consumer = _consumer_service(edge, roots, files)
        if not consumer:
            continue
        consumer_repo = consumer.split("/", 1)[0]
        ensure(consumer, consumer_repo)
        kind = str(edge.evidence.get("kind", ""))
        config_key = edge.evidence.get("config_key")
        config_text = config_key if isinstance(config_key, str) and config_key else None
        soap = kind == "soap"
        operations = tuple(
            RouteOperation(
                method="",
                path=invoked,
                client_kind=kind,
                config_key=config_text,
                soap=soap,
                nickname_match=bool(edge.evidence.get("nickname_match", False)),
                server_hidden=bool(edge.evidence.get("server_hidden", False)),
            )
            for invoked in edge.paths
        )
        if "matched_controller" in edge.evidence:
            provider = _provider_service(str(edge.evidence["matched_controller"]), acc)
            route_edges.append(
                RouteEdge(
                    consumer=consumer,
                    provider=provider,
                    grade="matched",
                    self_edge=provider == consumer,
                    client_kind=kind,
                    config_key=config_text,
                    soap=soap,
                    operations=operations,
                )
            )
        elif "candidate_controllers" in edge.evidence:
            raw_candidates = edge.evidence["candidate_controllers"]
            qualified_names = (
                sorted({str(item) for item in raw_candidates})
                if isinstance(raw_candidates, (list, tuple, set))
                else ()
            )
            for qualified in qualified_names:
                provider = _provider_service(qualified, acc)
                route_edges.append(
                    RouteEdge(
                        consumer=consumer,
                        provider=provider,
                        grade="ambiguous",
                        self_edge=provider == consumer,
                        client_kind=kind,
                        config_key=config_text,
                        soap=soap,
                        operations=operations,
                    )
                )
        else:
            logical = (edge.to_logical or "").strip() or "unknown"
            stub = f"external:{logical}"
            ensure(stub, "", external=True)
            route_edges.append(
                RouteEdge(
                    consumer=consumer,
                    provider=stub,
                    grade="external",
                    out_of_bounds=True,
                    client_kind=kind,
                    config_key=config_text,
                    soap=soap,
                    operations=operations,
                )
            )

    nodes = tuple(
        RouteNode(
            service=service,
            repo=record.repo,
            identity_grade=record.grade,
            identity_candidates=record.candidates,
            controllers=tuple(sorted(record.controllers)),
            exposed_paths=tuple(sorted(record.paths)),
            labels=tuple(sorted(acc_labels.get(service, ()))),
            hidden_paths=tuple(sorted(acc_hidden.get(service, ()))),
            out_of_bounds=record.external,
        )
        for service, record in sorted(acc.items())
    )
    ordered = ordered_edges(nodes, tuple(route_edges))
    return RouteMap(
        tenant_id=tenant_id,
        corpus_digest=corpus_digest,
        registry_digest=registry_digest,
        nodes=nodes,
        edges=ordered,
        digest=_route_map_digest(nodes, ordered),
    )


def _consumer_service(
    edge: ServiceConnection,
    roots: Mapping[str, str],
    files: Mapping[str, str],
) -> str:
    """Consumer service: the declaring file's scope, else the via anchor.

    The via contract names the qualified client type; type_files maps it to
    its file, whose scope is the service. Anchor fallback never guesses a
    service, it only echoes the contract's own package.
    """
    own = edge.via.removeprefix("rest-client:")
    anchor, sep, _ = own.rpartition("#")
    if not sep:
        anchor = own
    simple = anchor.rsplit(".", 1)[-1]
    for qualified, file_path in files.items():
        if qualified == anchor or qualified.endswith(f".{simple}"):
            repo, segment = _scope_of(file_path, roots)
            if repo and segment:
                return f"{repo}/{segment}"
    return ""


def _provider_service(qualified: str, acc: Mapping[str, _NodeAcc]) -> str:
    """Provider service: the node already holding this controller."""
    for service, record in acc.items():
        if qualified in record.controllers and not record.external:
            return service
    return "unknown"


def merge_route_maps(maps: tuple[RouteMap, ...], *, tenant_id: str) -> RouteMap:
    """Union per-org maps into one global map. Nodes dedupe by service with
    unioned controllers, paths, labels, and hidden flags; identity grade is
    split if any part split, else strong if any part strong. A service mined
    internally anywhere stops being an external stub. Edges dedupe exactly;
    the digest recomputes over the union."""

    acc_nodes: dict[str, RouteNode] = {}
    for route_map in maps:
        for node in route_map.nodes:
            existing = acc_nodes.get(node.service)
            if existing is None:
                acc_nodes[node.service] = node
                continue
            grade: IdentityGrade = (
                "split"
                if "split" in (existing.identity_grade, node.identity_grade)
                else "strong"
                if "strong" in (existing.identity_grade, node.identity_grade)
                else "firm"
            )
            acc_nodes[node.service] = RouteNode(
                service=node.service,
                repo=existing.repo or node.repo,
                identity_grade=grade,
                identity_candidates=tuple(
                    sorted(set(existing.identity_candidates) | set(node.identity_candidates))
                ),
                controllers=tuple(sorted(set(existing.controllers) | set(node.controllers))),
                exposed_paths=tuple(sorted(set(existing.exposed_paths) | set(node.exposed_paths))),
                labels=tuple(sorted(set(existing.labels) | set(node.labels))),
                hidden_paths=tuple(sorted(set(existing.hidden_paths) | set(node.hidden_paths))),
                out_of_bounds=existing.out_of_bounds and node.out_of_bounds,
            )
    seen: set[str] = set()
    acc_edges: list[RouteEdge] = []
    for route_map in maps:
        for edge in route_map.edges:
            key = json.dumps(
                {
                    "consumer": edge.consumer,
                    "provider": edge.provider,
                    "grade": edge.grade,
                    "self_edge": edge.self_edge,
                    "out_of_bounds": edge.out_of_bounds,
                    "client_kind": edge.client_kind,
                    "config_key": edge.config_key,
                    "soap": edge.soap,
                    "operations": sorted(
                        (item.method, item.path, item.client_kind) for item in edge.operations
                    ),
                },
                sort_keys=True,
            )
            if key not in seen:
                seen.add(key)
                acc_edges.append(edge)
    nodes = tuple(acc_nodes[key] for key in sorted(acc_nodes))
    edges = tuple(sorted(acc_edges, key=lambda item: (item.consumer, item.provider, item.grade)))
    corpus = "+".join(
        sorted({route_map.corpus_digest for route_map in maps if route_map.corpus_digest})
    )
    registry = "+".join(
        sorted({route_map.registry_digest for route_map in maps if route_map.registry_digest})
    )
    return RouteMap(
        tenant_id=tenant_id,
        corpus_digest=corpus,
        registry_digest=registry,
        nodes=nodes,
        edges=ordered_edges(nodes, edges),
        digest=_route_map_digest(nodes, ordered_edges(nodes, edges)),
    )


def ordered_edges(
    nodes: tuple[RouteNode, ...], edges: tuple[RouteEdge, ...]
) -> tuple[RouteEdge, ...]:
    """Consumer, provider, grade order shared by build and merge."""
    _ = nodes
    return tuple(sorted(edges, key=lambda item: (item.consumer, item.provider, item.grade)))


def _route_map_digest(nodes: tuple[RouteNode, ...], edges: tuple[RouteEdge, ...]) -> str:
    """Canonical content hash. Same nodes plus edges, same digest."""
    canonical = json.dumps(
        {
            "nodes": [
                {
                    "service": node.service,
                    "repo": node.repo,
                    "identity_grade": node.identity_grade,
                    "identity_candidates": sorted(node.identity_candidates),
                    "controllers": sorted(node.controllers),
                    "exposed_paths": sorted(node.exposed_paths),
                    "labels": sorted(node.labels),
                    "hidden_paths": sorted(node.hidden_paths),
                    "out_of_bounds": node.out_of_bounds,
                }
                for node in nodes
            ],
            "edges": [
                {
                    "consumer": edge.consumer,
                    "provider": edge.provider,
                    "grade": edge.grade,
                    "self_edge": edge.self_edge,
                    "out_of_bounds": edge.out_of_bounds,
                    "client_kind": edge.client_kind,
                    "config_key": edge.config_key,
                    "soap": edge.soap,
                    "operations": [
                        {
                            "method": item.method,
                            "path": item.path,
                            "client_kind": item.client_kind,
                            "config_key": item.config_key,
                            "soap": item.soap,
                            "nickname_match": item.nickname_match,
                            "server_hidden": item.server_hidden,
                        }
                        for item in sorted(edge.operations, key=lambda op: op.path)
                    ],
                }
                for edge in edges
            ],
        },
        sort_keys=True,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


def render_route_tables(route_map: RouteMap) -> str:
    """Markdown route tables: per-repo services, routes, and externals."""
    lines = [f"# Route map (digest `{route_map.digest}`)", ""]
    by_repo: dict[str, list[RouteNode]] = {}
    for node in route_map.nodes:
        if node.out_of_bounds:
            continue
        by_repo.setdefault(node.repo, []).append(node)
    for repo in sorted(by_repo):
        lines.append(f"## {repo} services")
        lines.append("")
        lines.append("| Service | Controllers | Exposed paths | Labels |")
        lines.append("|---|---|---|---|")
        for node in sorted(by_repo[repo], key=lambda item: item.service):
            controllers = ", ".join(f"`{name.rsplit('.', 1)[-1]}`" for name in node.controllers)
            paths = ", ".join(f"`{path}`" for path in node.exposed_paths)
            labels = ", ".join(f"`{label}`" for label in node.labels) or "—"
            lines.append(f"| `{node.service}` | {controllers} | {paths} | {labels} |")
        lines.append("")
        lines.append(f"### {repo} routes")
        lines.append("")
        lines.append("| Consumer | Provider | Grade | Operations |")
        lines.append("|---|---|---|---|")
        for edge in route_map.edges:
            if not edge.consumer.startswith(f"{repo}/"):
                continue
            operations = ", ".join(
                f"`{(item.method + ' ') if item.method else ''}{item.path}`"
                + (" (soap)" if item.soap else "")
                for item in edge.operations
            )
            if not operations:
                operations = f"`({edge.client_kind or 'programmatic'})`"
                if edge.soap:
                    operations += " (soap)"
            marker = " (self)" if edge.self_edge else ""
            lines.append(
                f"| `{edge.consumer}` | `{edge.provider}` | {edge.grade}{marker} "
                f"| {operations or '—'} |"
            )
        lines.append("")
    externals = sorted({edge.provider for edge in route_map.edges if edge.out_of_bounds})
    if externals:
        lines.append("## Out of bounds (external, unresolved in-corpus)")
        lines.append("")
        for stub in externals:
            lines.append(f"- `{stub}`")
        lines.append("")
    return "\n".join(lines)


def render_mermaid(route_map: RouteMap, repo: str) -> str:
    """Mermaid service graph for one repo. Grades ride line styles."""
    safe = re.compile(r"[^a-zA-Z0-9_]").sub
    repo_nodes = [node for node in route_map.nodes if node.repo == repo]
    node_ids = {node.service: f"n{index}" for index, node in enumerate(repo_nodes)}
    lines = ["graph LR"]
    for service, alias in sorted(node_ids.items()):
        short = safe("_", service.split("/", 1)[-1])
        lines.append(f'    {alias}["{short}"]')
    seen_externals: dict[str, str] = {}
    for edge in route_map.edges:
        if not edge.consumer.startswith(f"{repo}/"):
            continue
        source = node_ids.get(edge.consumer)
        if edge.out_of_bounds:
            target = seen_externals.get(edge.provider)
            if target is None:
                target = f"ext{len(seen_externals)}"
                seen_externals[edge.provider] = target
                lines.append(f'    {target}["{edge.provider}"]')
        else:
            target = node_ids.get(edge.provider)
        if source is None or target is None:
            continue
        count = len(edge.operations)
        tag = f"{count} self" if edge.self_edge else (str(count) if count else "")
        if edge.grade == "matched":
            lines.append(f"    {source} -->|{tag}| {target}")
        elif edge.grade == "ambiguous":
            lines.append(f"    {source} -.->|{tag}?| {target}")
        else:
            lines.append(f"    {source} -.-|{tag}x| {target}")
    return "\n".join(lines)


__all__ = [
    "EdgeGrade",
    "IdentityCandidate",
    "IdentityGrade",
    "ResolverFn",
    "RouteEdge",
    "RouteMap",
    "RouteNode",
    "RouteOperation",
    "build_route_map",
    "dir_prefix_resolver",
    "label_resolver",
    "merge_route_maps",
    "normalize_service_name",
    "package_resolver",
    "render_mermaid",
    "render_route_tables",
]
