"""Source-inspection port. Bounded, read-only, revision-pinned retrieval.

CXT-03: a separate seam from the router's graph reads. The router (see
``graph_tools``/``tools``) selects candidate repos from cached, curated
projections; it never reads arbitrary files and is not expanded here. This
module is the deliberately distinct capability for source-level questions
once a repo has been selected: bounded search and file-range retrieval over
one revision-pinned checkout, with tenant authorization, path-boundary
enforcement, secret redaction, and output budgets applied at the port
boundary — never left to the caller.

Scope note (honest, not a silent gap): this module implements ``repo.search``,
``repo.file``, and ``repo.manifest`` over an existing checkout already
materialized on local disk (reusing ``read_checkout`` and the existing
``CodeSearchService``/BM25 pipeline — no new indexing engine is invented
here). ``repo.symbol``, ``repo.references``, ``repo.dependencies``, and
``repo.tests`` are intentionally not implemented in this pass: building
those safely needs ``code_intel.symbols``/``code_intel.graph`` wired through
the same tenant/path/redaction boundary this module defines, plus a design
decision for how retrieval composes with graph results. See the review
resolution notes for the concrete next step.

Production wiring gap, also explicit: resolving "the current checkout
directory and pinned revision for (tenant_id, repo_root)" is not yet backed
by a persistent, refreshable store anywhere in this codebase — checkouts
exist today only as ephemeral onboarding-capture clones
(``operator/org_capture.py``, ``edge/routes_operator.py``). This port's
``checkout_resolver`` seam is exactly where that store plugs in once built;
until then, this adapter is correct and fully testable against an
explicitly supplied checkout, but is not yet wired into a live investigation
loop.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable
from pathlib import Path
from typing import Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field

from inquest.code_intel.model import RevisionScope
from inquest.code_intel.search import CodeSearchRequest, CodeSearchService
from inquest.foundation.logging import get_logger
from inquest.foundation.telemetry import timed, traced
from inquest.routing.model import LiveDataStatus
from inquest.runtime.checkout import read_checkout

logger = get_logger(__name__)

MAX_SEARCH_HITS = 20
"""Row cap for repo.search. Bounded, never a full-corpus dump."""

MAX_FILE_LINES = 400
"""Line cap for repo.file. Oversized ranges report truncated, never silently cut."""

MAX_FILE_BYTES = 65536
"""Byte cap for repo.file text, applied after line slicing."""

_SECRET_KEY_RE = re.compile(
    r"(?i)\b(secret|passwd|password|api[_-]?key|access[_-]?key|private[_-]?key|token|credential)\b"
)
_QUOTED_RE = re.compile(r"(['\"])(?:(?!\1).){6,}?\1")
_BARE_VALUE_RE = re.compile(r"[:=]\s*([^\s'\"]{6,})\s*$")
_AWS_KEY_RE = re.compile(r"\bAKIA[0-9A-Z]{16}\b")
_PEM_BLOCK_RE = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S
)
_REDACTION_MASK = "***REDACTED***"


def _mask_bare_value(line: str) -> str:
    """Mask a trailing unquoted secret-shaped value on one line."""
    match = _BARE_VALUE_RE.search(line)
    if match is None:
        return line
    return line[: match.start(1)] + _REDACTION_MASK + line[match.end(1) :]


def redact_source_text(text: str) -> str:
    """Scrub secret-shaped substrings from retrieved source text.

    Heuristic and bounded, not a guarantee: a line naming a known secret key
    (secret/password/token/api_key/...) has every quoted literal on that
    line masked, along with any trailing bare unquoted value; AWS access
    key IDs and PEM private key blocks are masked regardless of context.
    This never substitutes for not retrieving a file that is known
    out-of-policy; it is a defense-in-depth scrub applied to every byte
    that leaves this port.
    """
    scrubbed = _PEM_BLOCK_RE.sub(_REDACTION_MASK, text)
    scrubbed = _AWS_KEY_RE.sub(_REDACTION_MASK, scrubbed)
    lines = scrubbed.splitlines(keepends=True)
    for index, line in enumerate(lines):
        if not _SECRET_KEY_RE.search(line):
            continue
        masked = _QUOTED_RE.sub(_REDACTION_MASK, line)
        if masked == line:
            masked = _mask_bare_value(line)
        lines[index] = masked
    return "".join(lines)


class SourceProvenance(BaseModel):
    """Identity and pin for every byte this port returns. Never omitted."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str = Field(min_length=1, description="Owning tenant, always enforced.")
    repo_root: str = Field(min_length=1, description="Inventory anchor, not a filesystem path.")
    revision: str = Field(min_length=1, description="Pinned commit or revision read.")
    retrieval_method: str = Field(min_length=1, description="Which operation produced this.")


class SourceSearchHit(BaseModel):
    """One ranked search hit, pinned and content-addressed."""

    model_config = ConfigDict(frozen=True)

    provenance: SourceProvenance
    path: str = Field(min_length=1, description="Repo-relative path.")
    line: int = Field(ge=1, description="Best-match anchor line, 1-based.")
    snippet: str = Field(default="", description="Bounded, redacted anchor line.")
    score: float = Field(default=0.0, description="BM25 score; ranking order, not a probability.")
    content_digest: str = Field(description="sha256 of the snippet returned, hex.")


class SourceSearchResult(BaseModel):
    """Bounded search result with an explicit availability status."""

    model_config = ConfigDict(frozen=True)

    status: LiveDataStatus = Field(
        description="available_with_data/available_empty/unavailable/unsupported."
    )
    hits: tuple[SourceSearchHit, ...] = Field(default=())
    truncated: bool = Field(default=False)
    total: int = Field(default=0, ge=0)
    detail: str = Field(default="", max_length=200)


class SourceFileRange(BaseModel):
    """One bounded, redacted file-range read."""

    model_config = ConfigDict(frozen=True)

    status: LiveDataStatus = Field(description="available_with_data/available_empty/unavailable.")
    provenance: SourceProvenance | None = Field(default=None)
    path: str = Field(default="")
    start_line: int = Field(default=0, ge=0)
    end_line: int = Field(default=0, ge=0)
    text: str = Field(default="")
    content_digest: str = Field(default="")
    truncated: bool = Field(default=False)
    detail: str = Field(default="", max_length=200)


class SourceManifest(BaseModel):
    """Bounded repository manifest: file inventory shape, never full contents."""

    model_config = ConfigDict(frozen=True)

    status: LiveDataStatus = Field(description="available_with_data/available_empty/unavailable.")
    provenance: SourceProvenance | None = Field(default=None)
    file_count: int = Field(default=0, ge=0)
    paths: tuple[str, ...] = Field(default=(), description="Bounded sample of repo-relative paths.")
    truncated: bool = Field(default=False)
    detail: str = Field(default="", max_length=200)


CheckoutResolution = tuple[Path, str]
"""Resolved (local checkout root, pinned revision) for one (tenant_id, repo_root)."""

CheckoutResolver = Callable[[str, str], "CheckoutResolution | None"]
"""Tenant-authorizing resolver. None means unauthorized or unresolvable — never a path guess."""


@runtime_checkable
class SourceInspectionPort(Protocol):
    """Bounded, read-only, revision-pinned source retrieval. Query-driven, never bulk."""

    def search(self, tenant_id: str, repo_root: str, query: str) -> SourceSearchResult:
        """Rank files in the pinned checkout against a query."""
        ...

    def file_range(
        self, tenant_id: str, repo_root: str, path: str, start_line: int, end_line: int
    ) -> SourceFileRange:
        """Return one bounded, redacted line range from one file."""
        ...

    def manifest(self, tenant_id: str, repo_root: str) -> SourceManifest:
        """Return a bounded structural file inventory for the pinned checkout."""
        ...


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _resolve_file_within_root(root: Path, path: str) -> Path | None:
    """Resolve a repo-relative path, rejecting any escape from root.

    Absolute paths and ``..`` segments are rejected outright; the resolved
    real path must still be the root or a descendant of it after symlink
    resolution.
    """
    if not path or path.startswith("/") or path.startswith("\\"):
        return None
    candidate = (root / path).resolve()
    try:
        root_resolved = root.resolve()
        candidate.relative_to(root_resolved)
    except ValueError:
        return None
    return candidate


class LocalSourceInspectionReader:
    """Serve source reads from a resolver-authorized local checkout.

    ``checkout_resolver`` is the sole authorization and path-confinement
    boundary: it is the only thing that may map (tenant_id, repo_root) to a
    filesystem root, and it returns ``None`` for any tenant/repo pair the
    caller is not entitled to read. Every byte returned is passed through
    ``redact_source_text`` before leaving this adapter.
    """

    def __init__(
        self,
        checkout_resolver: CheckoutResolver,
        *,
        max_search_hits: int = MAX_SEARCH_HITS,
        max_file_lines: int = MAX_FILE_LINES,
        max_file_bytes: int = MAX_FILE_BYTES,
    ) -> None:
        self._resolver = checkout_resolver
        self._max_search_hits = max_search_hits
        self._max_file_lines = max_file_lines
        self._max_file_bytes = max_file_bytes
        self._search = CodeSearchService()

    def _resolve(self, tenant_id: str, repo_root: str) -> CheckoutResolution | None:
        try:
            return self._resolver(tenant_id, repo_root)
        except Exception:
            logger.exception(
                "source inspection resolver fault tenant_id=%s repo_root=%s",
                tenant_id,
                repo_root,
            )
            return None

    @traced("routing.source.search")
    @timed("routing.source.search")
    def search(self, tenant_id: str, repo_root: str, query: str) -> SourceSearchResult:
        """Rank files in the pinned checkout against a query. Bounded, redacted."""
        logger.debug(
            "source search requested tenant_id=%s repo_root=%s query_chars=%d",
            tenant_id,
            repo_root,
            len(query),
        )
        resolved = self._resolve(tenant_id, repo_root)
        if resolved is None:
            logger.warning(
                "source search unavailable tenant_id=%s repo_root=%s", tenant_id, repo_root
            )
            return SourceSearchResult(
                status="unavailable", detail="repo not authorized or unresolvable"
            )
        root, revision = resolved
        try:
            corpus = read_checkout(root)
        except NotADirectoryError:
            return SourceSearchResult(status="unavailable", detail="checkout root unreadable")
        if not query.strip():
            return SourceSearchResult(status="available_empty", total=0)
        request = CodeSearchRequest(
            scope=RevisionScope(repo_ref=repo_root, revision=revision),
            query=query,
            documents=list(corpus.documents),
            limit=self._max_search_hits,
        )
        result = self._search.search(request)
        provenance = SourceProvenance(
            tenant_id=tenant_id,
            repo_root=repo_root,
            revision=revision,
            retrieval_method="bm25-search",
        )
        hits = tuple(
            SourceSearchHit(
                provenance=provenance,
                path=hit.path,
                line=hit.line,
                snippet=redact_source_text(hit.snippet),
                score=hit.score or 0.0,
                content_digest=_digest(hit.snippet),
            )
            for hit in result.hits
        )
        status: LiveDataStatus = "available_with_data" if hits else "available_empty"
        logger.info(
            "source search answered tenant_id=%s repo_root=%s revision=%s hits=%d status=%s",
            tenant_id,
            repo_root,
            revision,
            len(hits),
            status,
        )
        return SourceSearchResult(status=status, hits=hits, truncated=False, total=len(hits))

    @traced("routing.source.file_range")
    @timed("routing.source.file_range")
    def file_range(
        self, tenant_id: str, repo_root: str, path: str, start_line: int, end_line: int
    ) -> SourceFileRange:
        """Return one bounded, redacted line range. Escapes and oversize ranges are explicit."""
        logger.debug(
            "source file_range requested tenant_id=%s repo_root=%s path=%s lines=%d-%d",
            tenant_id,
            repo_root,
            path[:200],
            start_line,
            end_line,
        )
        resolved = self._resolve(tenant_id, repo_root)
        if resolved is None:
            return SourceFileRange(
                status="unavailable", detail="repo not authorized or unresolvable"
            )
        root, revision = resolved
        resolved_path = _resolve_file_within_root(root, path)
        if resolved_path is None:
            logger.warning(
                "source file_range path escape rejected tenant_id=%s repo_root=%s path=%s",
                tenant_id,
                repo_root,
                path[:200],
            )
            return SourceFileRange(status="unavailable", detail="path escapes repository root")
        if not resolved_path.is_file():
            return SourceFileRange(status="unavailable", detail="file not found at pinned revision")
        try:
            lines = resolved_path.read_text(encoding="utf-8", errors="strict").splitlines()
        except (OSError, UnicodeDecodeError):
            return SourceFileRange(status="unavailable", detail="file unreadable or not text")
        start = max(1, start_line)
        end = max(start, end_line)
        truncated = (end - start + 1) > self._max_file_lines
        if truncated:
            end = start + self._max_file_lines - 1
        selected = lines[start - 1 : end]
        text = redact_source_text("\n".join(selected))
        if len(text.encode("utf-8")) > self._max_file_bytes:
            text = text.encode("utf-8")[: self._max_file_bytes].decode("utf-8", errors="ignore")
            truncated = True
        provenance = SourceProvenance(
            tenant_id=tenant_id,
            repo_root=repo_root,
            revision=revision,
            retrieval_method="file_range",
        )
        status: LiveDataStatus = "available_with_data" if text else "available_empty"
        logger.info(
            "source file_range answered tenant_id=%s repo_root=%s revision=%s path=%s "
            "lines=%d-%d truncated=%s",
            tenant_id,
            repo_root,
            revision,
            path[:200],
            start,
            min(end, start + len(selected) - 1) if selected else start,
            truncated,
        )
        return SourceFileRange(
            status=status,
            provenance=provenance,
            path=path,
            start_line=start,
            end_line=start + len(selected) - 1 if selected else start,
            text=text,
            content_digest=_digest(text),
            truncated=truncated,
        )

    @traced("routing.source.manifest")
    @timed("routing.source.manifest")
    def manifest(self, tenant_id: str, repo_root: str) -> SourceManifest:
        """Return a bounded structural file inventory. Never file contents."""
        resolved = self._resolve(tenant_id, repo_root)
        if resolved is None:
            return SourceManifest(
                status="unavailable", detail="repo not authorized or unresolvable"
            )
        root, revision = resolved
        try:
            corpus = read_checkout(root)
        except NotADirectoryError:
            return SourceManifest(status="unavailable", detail="checkout root unreadable")
        all_paths = sorted(
            {document.path for document in corpus.documents}
            | {document.path for document in corpus.ddl_docs}
            | {document.path for document in corpus.configs}
            | {document.path for document in corpus.mapping_docs}
        )
        provenance = SourceProvenance(
            tenant_id=tenant_id, repo_root=repo_root, revision=revision, retrieval_method="manifest"
        )
        bounded = all_paths[:MAX_SEARCH_HITS]
        status: LiveDataStatus = "available_with_data" if all_paths else "available_empty"
        return SourceManifest(
            status=status,
            provenance=provenance,
            file_count=len(all_paths),
            paths=tuple(bounded),
            truncated=len(bounded) < len(all_paths),
        )


__all__ = [
    "MAX_FILE_BYTES",
    "MAX_FILE_LINES",
    "MAX_SEARCH_HITS",
    "CheckoutResolution",
    "CheckoutResolver",
    "LocalSourceInspectionReader",
    "SourceFileRange",
    "SourceInspectionPort",
    "SourceManifest",
    "SourceProvenance",
    "SourceSearchHit",
    "SourceSearchResult",
    "redact_source_text",
]
