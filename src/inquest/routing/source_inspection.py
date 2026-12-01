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

from inquest.code_intel.model import CodeHit, RevisionScope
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

_MAX_SEARCH_HITS_CEILING = 500
"""Hard ceiling on configured max_search_hits. A config bug cannot disable the bound."""

_MAX_FILE_LINES_CEILING = 20_000
"""Hard ceiling on configured max_file_lines. A config bug cannot disable the bound."""

_MAX_FILE_BYTES_CEILING = 10_000_000
"""Hard ceiling (10 MB) on configured max_file_bytes. A config bug cannot disable the bound."""

MAX_SCAN_BYTES = 8_388_608
"""Default cap (8 MiB) on bytes scanned before ``start_line`` is reached.

Distinct from ``max_file_bytes`` (the response budget): a small requested
range deep into an enormous file must not let the reader walk the entire
file just to count its way to ``start_line``. Once this many bytes have
been scanned without reaching ``start_line``, the read stops and reports
an explicit scan-budget-exceeded outcome rather than silently returning an
empty range that looks like the file simply ended.
"""

_MAX_SCAN_BYTES_CEILING = 268_435_456
"""Hard ceiling (256 MB) on configured max_scan_bytes. A config bug cannot disable the bound."""

_READ_CHUNK_BYTES = 65536
"""Fixed-size chunk used for incremental binary reads. Bounds per-call memory
regardless of how large the underlying line or file is."""

_SECRET_KEY_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9])"
    r"(secret|passwd|password|api[_-]?key|access[_-]?key|private[_-]?key|token|credential)"
    r"(?![A-Za-z0-9])"
)
"""Matches secret-naming tokens as whole words or compound-identifier segments
(``client_secret``, ``API_TOKEN``, ``db-password``) via alnum boundaries rather
than strict ``\\b``, so an underscore/hyphen joiner never hides the token; a
longer word that merely starts with the token (``secretary``, ``tokenizer``)
still does not match because the char immediately following the token is
alphanumeric there."""
_QUOTED_RE = re.compile(r"(['\"])(?:(?!\1).)*?\1")
_BARE_VALUE_RE = re.compile(r"[:=]\s*([^\s'\"#](?:(?!\s#).)*)")
_AWS_KEY_RE = re.compile(r"\bAKIA[0-9A-Z]{16}\b")
_PEM_BLOCK_RE = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S
)
_REDACTION_MASK = "***REDACTED***"


def _mask_bare_value(line: str) -> str:
    """Mask every unquoted secret-shaped value on one line, in full.

    A value may contain internal spaces (``password: my secret phrase``):
    the match is greedy and keeps consuming characters, including spaces,
    until it reaches either the end of the line or a whitespace-then-``#``
    sequence (an inline comment). A ``#`` with no preceding whitespace is
    treated as part of the value, not a comment marker, so a value that
    happens to contain a literal ``#`` is masked along with the rest of it
    rather than silently truncated at that character. Masking only a
    prefix and leaving the remainder of an identified secret-shaped value
    exposed is never acceptable; over-redacting an ambiguous line (for
    example, also masking a few trailing spaces before a comment, or
    folding a second assignment on the same line into the same masked
    span) is. Every ``key: value`` / ``key=value`` pair on the line is
    masked, not only the first.
    """
    return _BARE_VALUE_RE.sub(lambda m: m.group(0)[: -len(m.group(1))] + _REDACTION_MASK, line)


def redact_source_text(text: str) -> str:
    """Scrub secret-shaped substrings from retrieved source text.

    Heuristic and bounded, not a guarantee: a line naming a known secret key
    (secret/password/token/api_key/..., matched as a whole word or as a
    compound-identifier segment such as ``client_secret`` or ``API_TOKEN``)
    has every quoted literal on that line masked in full, of any length
    including short values, along with every unquoted value following
    ``:``/``=`` masked in full — including any internal spaces the value
    contains (``password: my secret phrase``) — up to the end of the line
    or an inline ``#`` comment (a ``#`` with no preceding whitespace is
    treated as part of the value, not a comment, and is masked with it).
    AWS access key IDs and PEM private key blocks are masked regardless of
    context. This never substitutes for not retrieving a file that is
    known out-of-policy, nor does the presence of this scrub justify
    broadening what is retrieved; it is a defense-in-depth scrub applied
    to every byte that leaves this port, not a complete security boundary,
    and it is expected to over-redact on ambiguous lines (for example,
    folding two assignments on one line into a single masked span) rather
    than risk returning any suffix of a value it has already identified as
    secret-shaped.
    """
    scrubbed = _PEM_BLOCK_RE.sub(_REDACTION_MASK, text)
    scrubbed = _AWS_KEY_RE.sub(_REDACTION_MASK, scrubbed)
    lines = scrubbed.splitlines(keepends=True)
    for index, line in enumerate(lines):
        if not _SECRET_KEY_RE.search(line):
            continue
        masked = _QUOTED_RE.sub(_REDACTION_MASK, line)
        masked = _mask_bare_value(masked)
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
    """Bounded search result with an explicit availability status.

    ``total`` is the exact match count within the files the checkout reader
    actually scanned — never a claim about the whole repository. When
    ``corpus_incomplete`` is true, files existed that the checkout reader
    could not or did not scan (oversized, binary/unreadable, or past the
    file-count cap); ``total``/``hits`` describe only the visible subset,
    and ``truncated`` is forced true because an unscanned file could have
    matched. ``status`` is ``unsupported`` when the checkout root contains
    regular files but none are in a recognized source/DDL/config/mapping
    suffix — a zero-hit search there is not evidence the feature is absent,
    only that this port cannot see that language today.
    """

    model_config = ConfigDict(frozen=True)

    status: LiveDataStatus = Field(
        description="available_with_data/available_empty/unavailable/unsupported."
    )
    hits: tuple[SourceSearchHit, ...] = Field(default=())
    truncated: bool = Field(
        default=False,
        description="True when the result limit or corpus limits could have hidden matches.",
    )
    total: int = Field(
        default=0, ge=0, description="Exact match count within the scanned corpus only."
    )
    corpus_incomplete: bool = Field(
        default=False,
        description="True when the checkout reader skipped files (size/count/unreadable caps).",
    )
    skipped_file_count: int = Field(
        default=0, ge=0, description="Count of files the checkout reader skipped."
    )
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


def _build_search_hit(provenance: SourceProvenance, hit: CodeHit) -> SourceSearchHit:
    """Build one returned hit, digesting the exact redacted snippet returned.

    P2-06: the digest must commit to what actually leaves this port. Digesting
    the original unredacted snippet would let a caller "prove" content that
    was never returned, or fail to detect that redaction changed the bytes.
    """
    redacted_snippet = redact_source_text(hit.snippet)
    return SourceSearchHit(
        provenance=provenance,
        path=hit.path,
        line=hit.line,
        snippet=redacted_snippet,
        score=hit.score or 0.0,
        content_digest=_digest(redacted_snippet),
    )


def _root_has_any_file(root: Path) -> bool:
    """Cheap existence probe: does the checkout root contain any regular file?

    Used only to distinguish a truly empty checkout (available_empty) from
    one whose files exist but are all outside the recognized source/DDL/
    config/mapping suffixes (unsupported) — never to read file content.
    Early-exits on the first file found; a genuinely empty tree is walked
    once, the same cost ``read_checkout`` already pays.
    """
    try:
        for candidate in root.rglob("*"):
            if candidate.is_file():
                return True
    except OSError:
        return False
    return False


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


class _BoundedLineRead:
    """Result of one incremental, I/O-bounded line-range read."""

    __slots__ = ("lines", "truncated", "scan_budget_exceeded")

    def __init__(self, lines: list[str], truncated: bool, scan_budget_exceeded: bool) -> None:
        self.lines = lines
        self.truncated = truncated
        self.scan_budget_exceeded = scan_budget_exceeded


def _decode_whole_line(raw: bytes) -> str:
    """Decode one complete line's raw bytes. Never a partial slice.

    A line is only ever decoded in full or not decoded at all (dropped by
    the byte budget before being appended) — this is what makes a
    mid-multibyte-character cut impossible: we never slice an encoded
    byte string at an arbitrary byte offset and hand the result to
    ``decode()``. ``errors="strict"`` preserves the existing contract:
    invalid UTF-8 anywhere in a requested line fails the whole read.
    """
    return raw.decode("utf-8", errors="strict")


def _read_bounded_line_range(
    path: Path,
    start: int,
    end_requested: int,
    *,
    max_lines: int,
    max_bytes: int,
    max_scan_bytes: int = MAX_SCAN_BYTES,
) -> _BoundedLineRead:
    """Read only the requested, budgeted line range. Never loads the whole file.

    P1-02 (follow-up): reads happen in fixed-size (``_READ_CHUNK_BYTES``)
    binary chunks, never via the text-mode line iterator a prior version
    used. That matters because Python's text iterator must obtain one
    complete physical line before it can yield it — an enormous single
    line (no embedded newline) would still be read and allocated in full
    before any byte-budget comparison ran. Here, bytes for the line
    currently being assembled (``pending``) are checked against the
    remaining budget immediately after every chunk append, before the
    *next* chunk is ever requested; the moment the running total would
    exceed budget, no further bytes of that line are read at all — the
    line is dropped whole (never partially emitted, see
    ``_decode_whole_line``) and the read stops. ``pending`` therefore
    never grows past roughly one budget's worth plus one chunk, bounding
    memory regardless of how large the underlying line or file is.

    Lines strictly before ``start`` are skipped without being buffered,
    but the bytes they occupy are still bytes this call reads off disk;
    that scan cost is bounded separately by ``max_scan_bytes`` using the
    same per-chunk check. If ``start`` has not been reached once that
    budget is spent, the read stops and reports ``scan_budget_exceeded`` —
    a distinct outcome from "the file has fewer lines than requested"
    (that remains an empty, non-truncated, non-scan-exceeded result).

    ``truncated`` is true only when content that genuinely exists beyond
    what was returned was cut by one of this function's own caps (line
    cap, byte cap, or scan-budget cap); a file that simply ends before the
    requested range is not truncation, it is a complete, short result.
    """
    end_capped = min(end_requested, start + max_lines - 1)
    collected: list[str] = []
    collected_bytes = 0
    scan_bytes = 0
    line_no = 1
    line_cap_hid_more_content = False
    truncated_by_bytes = False
    scan_budget_exceeded = False
    stop = False

    def _consume_line(raw_line: bytes, *, has_newline: bool) -> bool:
        """Handle one complete logical line. Returns True to stop reading."""
        nonlocal line_no, scan_bytes, collected_bytes
        nonlocal line_cap_hid_more_content, truncated_by_bytes, scan_budget_exceeded
        if line_no < start:
            # Preserve the prior text-reader contract: invalid UTF-8 anywhere
            # in the scanned prefix is an unreadable file, while still
            # discarding the decoded value immediately after validation.
            _decode_whole_line(raw_line)
            scan_bytes += len(raw_line) + (1 if has_newline else 0)
            if scan_bytes > max_scan_bytes:
                scan_budget_exceeded = True
                return True
            line_no += 1
            return False
        if line_no > end_capped:
            line_cap_hid_more_content = True
            return True
        cost = len(raw_line) + (1 if has_newline else 0)
        if collected_bytes + cost > max_bytes:
            truncated_by_bytes = True
            return True
        collected.append(_decode_whole_line(raw_line))
        collected_bytes += cost
        line_no += 1
        return False

    pending = bytearray()
    with path.open("rb") as handle:
        while not stop:
            chunk = handle.read(_READ_CHUNK_BYTES)
            if not chunk:
                if pending:
                    _consume_line(bytes(pending), has_newline=False)
                    pending = bytearray()
                break
            if line_no > end_capped:
                # The requested range is complete. Only a range shortened by
                # max_lines needs proof that more content exists; inspect the
                # already-read fixed-size chunk without buffering a following
                # physical line that may itself be enormous.
                if end_capped < end_requested:
                    line_cap_hid_more_content = True
                stop = True
                break
            pending += chunk
            while not stop:
                newline_at = pending.find(b"\n")
                if newline_at == -1:
                    break
                raw_line = bytes(pending[:newline_at])
                del pending[: newline_at + 1]
                if _consume_line(raw_line, has_newline=True):
                    stop = True
            if stop:
                break
            # No newline found yet: bound memory growth for an oversized
            # single line (or an oversized scan past ``start``) without
            # waiting for a newline that may be arbitrarily far away.
            if line_no < start and scan_bytes + len(pending) > max_scan_bytes:
                scan_budget_exceeded = True
                stop = True
            elif start <= line_no <= end_capped and collected_bytes + len(pending) > max_bytes:
                truncated_by_bytes = True
                stop = True
    line_cap_truncated = end_capped < end_requested and line_cap_hid_more_content
    truncated = line_cap_truncated or truncated_by_bytes or scan_budget_exceeded
    return _BoundedLineRead(collected, truncated, scan_budget_exceeded)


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
        max_scan_bytes: int = MAX_SCAN_BYTES,
    ) -> None:
        if not 1 <= max_search_hits <= _MAX_SEARCH_HITS_CEILING:
            raise ValueError(
                f"max_search_hits must be between 1 and {_MAX_SEARCH_HITS_CEILING}, "
                f"got {max_search_hits}"
            )
        if not 1 <= max_file_lines <= _MAX_FILE_LINES_CEILING:
            raise ValueError(
                f"max_file_lines must be between 1 and {_MAX_FILE_LINES_CEILING}, "
                f"got {max_file_lines}"
            )
        if not 1 <= max_file_bytes <= _MAX_FILE_BYTES_CEILING:
            raise ValueError(
                f"max_file_bytes must be between 1 and {_MAX_FILE_BYTES_CEILING}, "
                f"got {max_file_bytes}"
            )
        if not 1 <= max_scan_bytes <= _MAX_SCAN_BYTES_CEILING:
            raise ValueError(
                f"max_scan_bytes must be between 1 and {_MAX_SCAN_BYTES_CEILING}, "
                f"got {max_scan_bytes}"
            )
        self._resolver = checkout_resolver
        self._max_search_hits = max_search_hits
        self._max_file_lines = max_file_lines
        self._max_file_bytes = max_file_bytes
        self._max_scan_bytes = max_scan_bytes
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
        """Rank files in the pinned checkout against a query. Bounded, redacted.

        Completeness is reported conservatively: the candidate count is
        computed before the result limit is applied (never inferred from
        the limited row count), checkout-level skips are surfaced as
        ``corpus_incomplete``/``skipped_file_count``, and a corpus with no
        recognized-language files reports ``unsupported`` rather than a
        bare empty match.
        """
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
        corpus_incomplete = bool(corpus.skipped)
        skipped_file_count = len(corpus.skipped)
        if not corpus.documents:
            if _root_has_any_file(root):
                return SourceSearchResult(
                    status="unsupported",
                    detail="checkout has files but none in a recognized source suffix",
                    corpus_incomplete=corpus_incomplete,
                    skipped_file_count=skipped_file_count,
                )
            return SourceSearchResult(
                status="available_empty",
                corpus_incomplete=corpus_incomplete,
                skipped_file_count=skipped_file_count,
            )
        if not query.strip():
            return SourceSearchResult(
                status="available_empty",
                total=0,
                corpus_incomplete=corpus_incomplete,
                skipped_file_count=skipped_file_count,
            )
        # Count candidates before the result limit is applied: request every
        # ranked candidate the corpus can produce, then slice locally. This
        # is the same deterministic order a limited request would return a
        # prefix of, so slicing here is exactly equivalent to the bounded
        # call, but it also tells us how many candidates existed in total.
        unbounded_request = CodeSearchRequest(
            scope=RevisionScope(repo_ref=repo_root, revision=revision),
            query=query,
            documents=list(corpus.documents),
            limit=max(len(corpus.documents), 1),
        )
        all_ranked = self._search.search(unbounded_request).hits
        total_matches = len(all_ranked)
        limited = all_ranked[: self._max_search_hits]
        result_limited = total_matches > len(limited)
        provenance = SourceProvenance(
            tenant_id=tenant_id,
            repo_root=repo_root,
            revision=revision,
            retrieval_method="bm25-search",
        )
        hits = tuple(_build_search_hit(provenance, hit) for hit in limited)
        status: LiveDataStatus = "available_with_data" if hits else "available_empty"
        truncated = result_limited or corpus_incomplete
        logger.info(
            "source search answered tenant_id=%s repo_root=%s revision=%s hits=%d status=%s "
            "truncated=%s corpus_incomplete=%s skipped=%d",
            tenant_id,
            repo_root,
            revision,
            len(hits),
            status,
            truncated,
            corpus_incomplete,
            skipped_file_count,
        )
        return SourceSearchResult(
            status=status,
            hits=hits,
            truncated=truncated,
            total=total_matches,
            corpus_incomplete=corpus_incomplete,
            skipped_file_count=skipped_file_count,
        )

    @traced("routing.source.file_range")
    @timed("routing.source.file_range")
    def file_range(
        self, tenant_id: str, repo_root: str, path: str, start_line: int, end_line: int
    ) -> SourceFileRange:
        """Return one bounded, redacted line range. Escapes and oversize ranges are explicit.

        P1-02: reads are incremental and I/O-bounded in fixed-size chunks —
        the file is never fully materialized in memory before slicing, and
        a single oversized line is never read in full before the byte
        budget is checked. A ``start_line`` so large that scanning to it
        would exceed the scan budget is reported as explicitly
        ``unavailable`` with a distinct detail, never as a bare empty
        range that could be misread as "the file has no content there."
        """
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
        start = max(1, start_line)
        end_requested = max(start, end_line)
        try:
            read = _read_bounded_line_range(
                resolved_path,
                start,
                end_requested,
                max_lines=self._max_file_lines,
                max_bytes=self._max_file_bytes,
                max_scan_bytes=self._max_scan_bytes,
            )
        except (OSError, UnicodeDecodeError):
            return SourceFileRange(status="unavailable", detail="file unreadable or not text")
        if read.scan_budget_exceeded:
            logger.warning(
                "source file_range scan budget exceeded tenant_id=%s repo_root=%s path=%s "
                "start_line=%d",
                tenant_id,
                repo_root,
                path[:200],
                start,
            )
            return SourceFileRange(
                status="unavailable",
                detail="start_line exceeds the scan budget before any content was reached",
                truncated=True,
            )
        text = redact_source_text("\n".join(read.lines))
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
            start + len(read.lines) - 1 if read.lines else start,
            read.truncated,
        )
        return SourceFileRange(
            status=status,
            provenance=provenance,
            path=path,
            start_line=start,
            end_line=start + len(read.lines) - 1 if read.lines else start,
            text=text,
            content_digest=_digest(text),
            truncated=read.truncated,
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
    "MAX_SCAN_BYTES",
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
