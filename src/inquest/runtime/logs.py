"""Log search core. Normalized queries in, tenant-scoped searches out.

Pure builders only: no network, no SDK imports. The adapter lives in
``inquest.runtime.elastic``; this module holds the request and result shapes,
the safe body builder, the response parser, and an in-memory port for tests
and consumers that do not need a live cluster.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field, model_validator

from inquest.foundation.logging import get_logger
from inquest.foundation.telemetry import timed, traced
from inquest.runtime.config import RuntimeConfig

logger = get_logger(__name__)

MAX_QUERY_CHARS = 500
MAX_REQUEST_LIMIT = 1000


class LogSearchError(ValueError):
    """Invalid log search shape. Fails closed, never retried."""


class LogSearchRequest(BaseModel):
    """One tenant-scoped log search. Owned by the log search port."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str = Field(min_length=1, description="Owning tenant, always enforced.")
    index: str = Field(
        min_length=1,
        pattern=r"^[a-z0-9._-]+$",
        description="Bare index base, namespaced with tenant at build time.",
    )
    query: str = Field(default="", description="Free-text filter on message; empty matches all.")
    start: datetime | None = Field(default=None, description="Inclusive lower bound.")
    end: datetime | None = Field(default=None, description="Exclusive upper bound.")
    limit: int = Field(default=50, ge=1, le=MAX_REQUEST_LIMIT, description="Max hits to return.")
    offset: int = Field(default=0, ge=0, description="Hits to skip before the page.")

    @model_validator(mode="after")
    def _check_bounds(self) -> LogSearchRequest:
        for label in ("start", "end"):
            value = getattr(self, label)
            if value is not None and value.tzinfo is None:
                raise LogSearchError(f"{label} must carry timezone info")
        if self.start is not None and self.end is not None and self.start >= self.end:
            raise LogSearchError("start must precede end")
        return self


class LogHit(BaseModel):
    """One log row. Opaque fields stay scalar-only."""

    model_config = ConfigDict(frozen=True)

    id: str = Field(min_length=1, description="Document id.")
    index: str = Field(min_length=1, description="Concrete index the row came from.")
    timestamp: datetime | None = Field(default=None, description="Event time when present.")
    message: str = Field(default="", description="Human-readable message.")
    tenant_id: str = Field(min_length=1, description="Owning tenant.")
    fields: dict[str, str | int | float | bool | None] = Field(
        default_factory=dict, description="Scalar extras beyond message and time."
    )


class LogSearchResult(BaseModel):
    """One page of log hits. Empty hits are valid; absence is not a failure."""

    model_config = ConfigDict(frozen=True)

    hits: list[LogHit] = Field(default_factory=list, description="Page best-first, newest first.")
    total: int = Field(default=0, ge=0, description="Matches before paging.")
    truncated: bool = Field(default=False, description="True when ceilings cut the page.")
    limitation_code: str = Field(
        default="", description="Closed vocab: '' ok, 'truncated' when ceilings cut."
    )

    @property
    def rows(self) -> int:
        """Hits in this page. Lets the retrieval ledger account cost."""
        return len(self.hits)

    @property
    def tokens(self) -> int:
        """Log rows cost no tokens. Present for ledger shape compatibility."""
        return 0


@runtime_checkable
class LogSearchPort(Protocol):
    """Tenant-scoped log search. One page per call."""

    async def search(self, request: LogSearchRequest) -> LogSearchResult:
        """Return the page; empty scope yields empty hits, never an error."""
        ...


@traced("runtime.normalize_query")
@timed("runtime.normalize_query")
def normalize_query(raw: str) -> str:
    """Strip, collapse whitespace, and cap length. Empty stays empty."""
    collapsed = " ".join(raw.split())
    return collapsed[:MAX_QUERY_CHARS]


@traced("runtime.scope_index")
@timed("runtime.scope_index")
def scope_index(tenant_id: str, base: str, prefix: str) -> str:
    """Namespace one base index under tenant. Lowercases; rejects empties."""
    tenant = tenant_id.strip().lower()
    name = base.strip().lower()
    if not tenant or not name:
        logger.warning("index scope rejected reason=blank tenant_blank=%s", not tenant)
        raise LogSearchError("tenant and index must be non-blank")
    scoped = f"{prefix}{tenant}-{name}"
    for part in scoped.replace("-", "").replace("_", "").replace(".", ""):
        if not part.isalnum():
            logger.warning("index scope rejected reason=unsafe scope=%s", scoped)
            raise LogSearchError(f"unsafe index scope: {scoped}")
    return scoped


@traced("runtime.resolve_window")
@timed("runtime.resolve_window")
def resolve_window(
    limit: int, offset: int, max_limit: int, max_window: int
) -> tuple[int, int, bool]:
    """Apply ceilings. Returns size, from offset, and whether ceilings cut."""
    size = min(limit, max_limit)
    start = offset
    truncated = size != limit
    if start + size > max_window:
        size = max(0, max_window - start)
        truncated = True
    if start >= max_window:
        return 0, start, True
    return size, start, truncated


@traced("runtime.build_search_body")
@timed("runtime.build_search_body")
def build_search_body(
    request: LogSearchRequest, config: RuntimeConfig
) -> tuple[list[str], dict[str, object]]:
    """Build the scoped index plus a safe body. Match only, never query strings."""
    normalized = normalize_query(request.query)
    size, from_, window_cut = resolve_window(
        request.limit, request.offset, config.max_limit, config.max_window
    )
    indices = [scope_index(request.tenant_id, request.index, config.index_prefix)]
    filters: list[object] = [{"term": {"tenant_id": request.tenant_id}}]
    if request.start is not None or request.end is not None:
        bounds: dict[str, object] = {}
        if request.start is not None:
            bounds["gte"] = request.start.astimezone(UTC).isoformat()
        if request.end is not None:
            bounds["lte"] = request.end.astimezone(UTC).isoformat()
        filters.append({"range": {"@timestamp": bounds}})
    must: list[object] = []
    if normalized:
        must.append({"match": {"message": normalized}})
    query: dict[str, object] = {"bool": {"filter": filters}}
    if must:
        query["bool"] = {"filter": filters, "must": must}
    body: dict[str, object] = {
        "query": query,
        "sort": [{"@timestamp": {"order": "desc"}}],
        "from": from_,
        "size": size,
        "track_total_hits": True,
    }
    _ = window_cut
    return indices, body


def _as_str(value: object) -> str:
    return value if isinstance(value, str) else ""


def _as_timestamp(value: object) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    text = value.replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed


@traced("runtime.parse_search_payload")
@timed("runtime.parse_search_payload")
def parse_search_payload(
    payload: Mapping[str, object], tenant_id: str, truncated: bool = False
) -> LogSearchResult:
    """Parse one search response. Malformed shapes fail closed."""
    if not isinstance(payload, Mapping):
        raise LogSearchError("search payload must be a mapping")
    hits_node = payload.get("hits")
    if not isinstance(hits_node, Mapping):
        raise LogSearchError("search payload misses hits")
    raw_total = hits_node.get("total")
    raw_hits = hits_node.get("hits")
    if not isinstance(raw_hits, list):
        raise LogSearchError("search payload misses hits.hits")
    total: int
    if isinstance(raw_total, Mapping):
        value = raw_total.get("value")
        total = value if isinstance(value, int) and value >= 0 else len(raw_hits)
    elif isinstance(raw_total, int) and raw_total >= 0:
        total = raw_total
    else:
        total = len(raw_hits)
    hits: list[LogHit] = []
    for entry in raw_hits:
        if not isinstance(entry, Mapping):
            raise LogSearchError("search hit must be a mapping")
        raw_id = entry.get("_id")
        raw_index = entry.get("_index")
        source = entry.get("_source")
        if not isinstance(raw_id, str) or not raw_id:
            raise LogSearchError("search hit misses _id")
        if not isinstance(raw_index, str) or not raw_index:
            raise LogSearchError("search hit misses _index")
        if not isinstance(source, Mapping):
            raise LogSearchError("search hit misses _source")
        message = _as_str(source.get("message"))
        timestamp = _as_timestamp(source.get("@timestamp"))
        extras: dict[str, str | int | float | bool | None] = {}
        for key, value in source.items():
            if key in ("message", "@timestamp", "tenant_id"):
                continue
            if isinstance(value, str | int | float | bool) or value is None:
                extras[key] = value
        hits.append(
            LogHit(
                id=raw_id,
                index=raw_index,
                timestamp=timestamp,
                message=message,
                tenant_id=tenant_id,
                fields=extras,
            )
        )
    return LogSearchResult(
        hits=hits,
        total=total,
        truncated=truncated,
        limitation_code="truncated" if truncated else "",
    )


class InMemoryLogSearchService:
    """Log search port over preloaded hits. Deterministic; no I/O."""

    def __init__(
        self, config: RuntimeConfig | None = None, hits: Sequence[LogHit] | None = None
    ) -> None:
        self._config = config or RuntimeConfig()
        self._hits = list(hits) if hits is not None else []

    def preload(self, hit: LogHit) -> None:
        """Stage one hit. Test and consumer seeding only."""
        self._hits.append(hit)

    @traced("runtime.logs.search")
    @timed("runtime.logs.search")
    async def search(self, request: LogSearchRequest) -> LogSearchResult:
        """Filter by tenant, index, text, and time; newest first with ceilings."""
        logger.debug(
            "log search requested tenant_id=%s index=%s has_query=%s limit=%d offset=%d",
            request.tenant_id,
            request.index,
            bool(request.query.strip()),
            request.limit,
            request.offset,
        )
        scoped = scope_index(request.tenant_id, request.index, self._config.index_prefix)
        normalized = normalize_query(request.query).lower()
        terms = normalized.split() if normalized else []
        kept: list[LogHit] = []
        for hit in self._hits:
            if hit.tenant_id != request.tenant_id:
                continue
            if hit.index != scoped and hit.index != request.index:
                continue
            if terms and not all(term in hit.message.lower() for term in terms):
                continue
            if request.start is not None:
                if hit.timestamp is None or hit.timestamp < request.start:
                    continue
            if request.end is not None:
                if hit.timestamp is None or hit.timestamp >= request.end:
                    continue
            kept.append(hit)
        kept.sort(
            key=lambda item: (
                item.timestamp is None,
                -(item.timestamp.timestamp() if item.timestamp is not None else 0.0),
                item.id,
            )
        )
        size, from_, truncated = resolve_window(
            request.limit, request.offset, self._config.max_limit, self._config.max_window
        )
        page = kept[from_ : from_ + size] if size else []
        result = LogSearchResult(
            hits=page,
            total=len(kept),
            truncated=truncated,
            limitation_code="truncated" if truncated else "",
        )
        if truncated:
            logger.warning(
                "log search truncated tenant_id=%s index=%s total=%d limit=%d offset=%d",
                request.tenant_id,
                request.index,
                len(kept),
                request.limit,
                request.offset,
            )
        logger.info(
            "log search completed tenant_id=%s index=%s total=%d truncated=%s",
            request.tenant_id,
            request.index,
            len(kept),
            truncated,
        )
        return result


__all__ = [
    "InMemoryLogSearchService",
    "LogHit",
    "LogSearchError",
    "LogSearchPort",
    "LogSearchRequest",
    "LogSearchResult",
    "MAX_QUERY_CHARS",
    "MAX_REQUEST_LIMIT",
    "build_search_body",
    "normalize_query",
    "parse_search_payload",
    "resolve_window",
    "scope_index",
]
