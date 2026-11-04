# Design: C08 vocabulary derivation

Follow-up to C08 intake and triage. `term` references stop being shape-only: catalog-backed kinds (`table`, `column`, `datasource`) arrive, profile-frozen checkout terms canonicalize the rest, and recorded frames stay untouched. No orchestration, no retrieval, no verification semantics in this design.

## Context

C08 frames problems with a closed reference vocabulary of two kinds: `investigation` (UUID-shaped, routes to lookup) and `term` (machine-shaped leftovers: `table:pk`, underscored tokens, bare numerics). Bare table names (`orders` without `:28000`) match nothing and are dropped, so the frame cannot say which nouns are real. The lookup carve-out needs no vocabulary and stays exactly as is; everything below only enriches non-routing references.

Three vocabulary sources already exist in the codebase, each with the right scoping. C06 persists grant-filtered catalog snapshots per `(tenant_id, datasource_id)` with a content fingerprint, so table and column names for a tenant are readable without any live backend. C11 owns tenant profiles with subjects (datasource systems in scope) and an opaque revision pin, so vocabulary can freeze per profile without a new versioning scheme. C05 parses checkouts into symbols with pure functions, so an offline derivation scan can propose domain terms without giving intake a checkout dependency at accept time.

No `docs/dev/architecture.md` exists in the project. The architecture record is `docs/architecture/component-build-map.md`, whose C08 row and dependency edges gain one read-only seam in this design (see the component-build-map changes note under Documentation Plan).

## References

- `docs/design/c08-intake-and-triage.md` — The C08 contract this design extends: D4 leaves reference kinds closed and minimal, and the risks section records vocabulary derivation as a follow-up with its own design doc, which is this document.
- `docs/architecture/component-build-map.md` — C08 row (reads templates and grants, dispatches through orchestration ports) and the C05/C06/C11 dependency edges this design extends with one read-only snapshot seam.
- `docs/reference/DES-problem-frame-context-v1.0.md` — Prior problem-frame grounding: frozen per-profile vocabulary, offline derivation with human approval, exact-then-normalized binding with a floor, and no fuzzy matching, all of which this design adopts in current-repo shapes.
- `src/inquest/intake/framing.py` — Current extraction: investigation pass first, then shape-only token rules, casefolded dedup with first form winning, no inputs beyond text.
- `src/inquest/intake/accept.py` — Current accept order (fingerprint, extract, kind, replay check, frame store, intent validation) and the profile-pick helper this design reuses for vocabulary resolution.
- `src/inquest/runtime/db.py` — `CatalogSnapshotPort.get` (stored snapshot or `None`, never live) and `DatabaseCatalogService.capture`, whose grant-gated capture is what makes stored snapshots safe vocabulary sources.
- `src/inquest/profiles/model.py` — `TenantProfile` (subjects, exclusions, opaque revision) which gains the optional frozen vocabulary block.

## Goals / Non-Goals

**Goals:**

- Closed vocabulary-backed reference kinds: `table`, `column`, and `datasource`, resolved only against the tenant's own stored snapshots and profile subjects.
- Profile-frozen checkout terms: an offline scan proposes canonical terms with aliases, a human approves them into the active profile, runtime binds mentions to canonical names with no fuzzy matching.
- Recorded-frame stability: vocabulary affects only newly built frames; replays return recorded rows byte-identical, including their original version pin.
- Zero live backends on the accept path: vocabulary reads stored snapshots and the stored profile only; derivation runs offline, outside any request.
- Frame-schema version advance (`v1` to `v2`) for newly built frames, with mixed-version rows coexisting and old readers never force-upgraded.

**Non-Goals:**

- Fuzzy or embedding-based matching (edit distance, semantic similarity) — exact and normalized-identifier matching only, below-floor mentions stay hints.
- Bare-column grounding (`offer_id` alone never becomes `column`; unqualified columns are ambiguous by construction).
- Entity-to-location binding (which table a value lives in, which log field holds it) — that is retrieval steering for later components, not intake framing.
- Automatic vocabulary application — derivation proposes, a human approves; nothing writes the profile block except the existing profile put path.
- New CLI, routes, or TUI surfaces — the offline scan is a pure function over a checkout path; running it is operator procedure, not a product surface.
- Batch intake (separate deferred follow-up, untouched by this design).

## Decisions

### D1: C08 owns the vocabulary port; C11 owns the frozen block; C06 owns the snapshots

**Decision:** `VocabularyPort` is defined by C08 in `src/inquest/intake/vocabulary.py` and implemented there as a pure composition of two seams C08 already trusts: `ProfilePort` (C11, for the frozen term block and the subject list) and `CatalogSnapshotPort` (C06, for stored table and column names per subject datasource). C11 gains an optional `vocabulary` block on `TenantProfile` plus its row mapping; C06 changes nothing, and no new table is created. The offline derivation scan is a pure function in `src/inquest/intake/proposal.py` that may reuse C05's pure parsing helpers but runs outside any request and writes only an operator-side JSON file that never enters the repo.

```python
# src/inquest/profiles/model.py (vocabulary values live with the profile block)
from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class VocabularyLocation(BaseModel):
    """One place a frozen term is known to live. Advisory at intake."""

    model_config = ConfigDict(frozen=True)

    location_kind: str = Field(description="One of: table_column, code_symbol, log_field.")
    ref: str = Field(min_length=1, description="Dotted path or symbol name.")
    datasource_id: str | None = Field(
        default=None, description="Owning datasource. None for code symbols."
    )


class VocabularyTerm(BaseModel):
    """One human-approved domain term. Empty aliases tuple means none."""

    model_config = ConfigDict(frozen=True)

    name: str = Field(min_length=1, description="Canonical snake_case name.")
    aliases: tuple[str, ...] = Field(default=(), description="Surface forms seen in the checkout.")
    locations: tuple[VocabularyLocation, ...] = Field(
        default=(), description="Where the term lives, added at review time."
    )
    provenance: str = Field(default="", description="Derivation run id plus sighting paths.")


# src/inquest/intake/vocabulary.py (C08-owned port, snapshot view, binding)
from __future__ import annotations

from typing import Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field

from inquest.foundation.logging import bounded, get_logger
from inquest.foundation.telemetry import timed, traced
from inquest.profiles.model import TenantProfile, VocabularyTerm
from inquest.runtime.db import CatalogSnapshotPort, StoredCatalog

logger = get_logger(__name__)


class TableVocabulary(BaseModel):
    """Grounded table names plus columns for one subject datasource."""

    model_config = ConfigDict(frozen=True)

    datasource_id: str = Field(min_length=1, description="Owning datasource.")
    table: str = Field(min_length=1, description="Table name as stored in the snapshot.")
    columns: tuple[str, ...] = Field(default=(), description="Column names as stored.")


class VocabularySnapshot(BaseModel):
    """Everything the extractor may consult. Assembled per accept, never stored."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str = Field(min_length=1, description="Owning tenant, always enforced.")
    profile_name: str = Field(min_length=1, description="Profile the vocabulary froze under.")
    profile_revision: str = Field(min_length=1, description="Profile pin at assembly time.")
    terms: tuple[VocabularyTerm, ...] = Field(default=(), description="Frozen checkout terms.")
    tables: tuple[TableVocabulary, ...] = Field(
        default=(), description="Grounded tables, sorted by datasource then table."
    )
    datasources: tuple[str, ...] = Field(default=(), description="Subject datasource ids.")
    snapshot_fingerprints: tuple[str, ...] = Field(
        default=(), description="Catalog fingerprints consumed, sorted for the log line."
    )


@runtime_checkable
class VocabularyPort(Protocol):
    """Tenant vocabulary seam. Reads stored state only, never live systems."""

    def snapshot(self, tenant_id: str, profile: TenantProfile) -> VocabularySnapshot:
        """Assemble one vocabulary view from the profile block plus stored snapshots."""
        ...


def build_snapshot(profile: TenantProfile, snapshots: list[StoredCatalog]) -> VocabularySnapshot:
    """Assemble a deterministic snapshot. Union of subject snapshots, sorted."""
    tables = sorted(
        (
            TableVocabulary(
                datasource_id=snapshot.datasource_id,
                table=table.table_ref.table_name,
                columns=tuple(column.name for column in table.columns),
            )
            for snapshot in snapshots
            for table in snapshot.tables
        ),
        key=lambda entry: (entry.datasource_id, entry.table),
    )
    return VocabularySnapshot(
        tenant_id=profile.tenant_id,
        profile_name=profile.name,
        profile_revision=profile.revision,
        terms=profile.vocabulary,
        tables=tuple(tables),
        datasources=tuple(sorted({subject.datasource_id for subject in profile.subjects})),
        snapshot_fingerprints=tuple(sorted({snapshot.fingerprint for snapshot in snapshots})),
    )


class VocabularyService:
    """VocabularyPort over stored snapshots. Absent snapshots mean absent terms."""

    def __init__(self, snapshots: CatalogSnapshotPort) -> None:
        self._snapshots = snapshots

    @traced("intake.vocabulary.snapshot")
    @timed("intake.vocabulary.snapshot")
    def snapshot(self, tenant_id: str, profile: TenantProfile) -> VocabularySnapshot:
        """Read one stored snapshot per subject datasource. Misses stay missing."""
        logger.debug(
            "vocabulary snapshot requested tenant_id=%s profile=%s subjects=%d terms=%d",
            tenant_id,
            profile.name,
            len(profile.subjects),
            len(profile.vocabulary),
        )
        stored = [
            self._snapshots.get(tenant_id, subject.datasource_id) for subject in profile.subjects
        ]
        present = [snapshot for snapshot in stored if snapshot is not None]
        view = build_snapshot(profile, present)
        logger.info(
            "vocabulary snapshot assembled tenant_id=%s profile=%s revision=%s "
            "tables=%d terms=%d fingerprints=%s",
            tenant_id,
            profile.name,
            profile.revision,
            len(view.tables),
            len(view.terms),
            bounded(view.snapshot_fingerprints),
        )
        return view
```

C08 owns the port because C08 owns extraction; C11 owns the frozen block because profiles own tenant-scoped frozen truth; C06 owns snapshots because capture already persists them grant-filtered. The service never calls `DatabaseCatalogPort.capture`, so no live reflection and no grant checks happen on this path — the snapshots it reads were already grant-filtered when captured, and vocabulary only names tables; actual row retrieval still passes grant checks downstream.

**Alternative considered:** A new vocabulary table owned by C08 with its own revisioning. Rejected — it duplicates the snapshot store and the profile revision pin, creating two sources of frozen truth that can drift from each other.

---

### D2: Kinds grow by grounding, never by guessing

**Decision:** `FrameReference.kind` widens from `{"investigation", "term"}` to `{"investigation", "table", "column", "datasource", "term"}`, and extraction gains an optional vocabulary post-pass that runs after the unchanged investigation pass. One token still yields at most one reference, first match in precision order wins, and dedup stays casefolded with first surface form winning. The order is: investigation UUID, then qualified `table:column` with both sides grounded, then any token whose head names a grounded table, then bare grounded table names, then subject datasource ids, then profile-term canonicalization (kind stays `term`), then the existing shape-only rules, else dropped. Bare column names never ground: `offer_id` alone stays a `term` even when some table has that column, because the mention does not say which table it means.

```python
# src/inquest/intake/framing.py (amended excerpt)
from __future__ import annotations

import hashlib
import re
import unicodedata

from inquest.intake.model import FrameReference, JobKind
from inquest.intake.vocabulary import VocabularySnapshot, bind_term_name

_TABLE_PK_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_$]*:[A-Za-z0-9_$]+$")
_STRUCTURED_RE = re.compile(r"^(?:[A-Za-z_][A-Za-z0-9_$]*[_$][A-Za-z0-9_$]*|\d+)$")


def _table_index(vocabulary: VocabularySnapshot) -> dict[str, set[str]]:
    """Lowered table name to lowered column names, over the snapshot union."""
    index: dict[str, set[str]] = {}
    for entry in vocabulary.tables:
        index.setdefault(entry.table.casefold(), set()).update(
            column.casefold() for column in entry.columns
        )
    return index


def _classify_token(token: str, vocabulary: VocabularySnapshot | None) -> tuple[str, str] | None:
    """One token to one (kind, value). None means unmatched prose."""
    if vocabulary is None:
        if _TABLE_PK_RE.match(token):
            return ("term", token)
        if _STRUCTURED_RE.match(token):
            return ("term", token)
        return None
    lowered = token.casefold()
    tables = _table_index(vocabulary)
    datasources = {datasource.casefold() for datasource in vocabulary.datasources}
    head, separator, tail = token.partition(":")
    if separator and head.casefold() in tables:
        columns = tables[head.casefold()]
        if tail.casefold() in columns:
            return ("column", token)
        return ("table", token)
    if lowered in tables:
        return ("table", token)
    if lowered in datasources:
        return ("datasource", token)
    canonical = bind_term_name(vocabulary.terms, token)
    if canonical is not None:
        return ("term", canonical)
    if _TABLE_PK_RE.match(token):
        return ("term", token)
    if _STRUCTURED_RE.match(token):
        return ("term", token)
    return None
```

Note the `table` value keeps the full surface token (`orders:28000` grounds to kind `table` with value `orders:28000`, head `orders` being the grounded part), so pk digits are never silently dropped from the frame. `resolve_kind` is untouched: only `investigation` routes to lookup, and the new kinds are inert for routing — a problem mentioning only tables is still an incident unless a carve-out fires.

**Alternative considered:** Emitting one reference per grounded location (e.g. three `column` refs for a bare `offer_id` found in three tables). Rejected — one mention cannot prove three locations, and fan-out at extraction time is exactly the guessing this layer forbids.

---

### D3: Binding is exact-then-normalized with a floor; derivation proposes, humans freeze

**Decision:** Mention-to-term binding scores exact canonical-or-alias matches at `1.0` and normalized-identifier matches (camel and snake folds compared case-insensitively) at `0.8`, with nothing below `0.55` binding at all. There is no partial credit: a mention either names the term or it does not. The offline scan walks a checkout in sorted order, harvests ID-shaped identifiers (length over three, ending in an id-like suffix), clusters them on normalized form, and scores clusters by file spread times log volume so a token in five files outranks a token fifty times in one file. Output is a `VocabularyProposal` serialized to an operator-side JSON file that never enters the repo; approval is the existing `ProfilePort.put` path with the terms copied into the profile block and the profile revision advanced.

```python
# src/inquest/intake/vocabulary.py (continued)
import re

_SPLIT_RE = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|_|-")
BIND_FLOOR = 0.55


def normalize_identifier(raw: str) -> str:
    """Canonical fold: split camel and snake joints, lowercase, rejoin."""
    return "_".join(part.lower() for part in _SPLIT_RE.split(raw.strip()) if part)


def alias_score(term: VocabularyTerm, mention: str) -> float:
    """Exact alias 1.0, normalized match 0.8, anything else 0.0."""
    cleaned = mention.strip().strip("\"'`")
    if not cleaned:
        return 0.0
    if cleaned == term.name or cleaned in term.aliases:
        return 1.0
    wanted = normalize_identifier(cleaned)
    for alias in (term.name, *term.aliases):
        if normalize_identifier(alias) == wanted:
            return 0.8
    return 0.0


def bind_term_name(terms: tuple[VocabularyTerm, ...], mention: str) -> str | None:
    """Best canonical name at or above the floor. Below floor returns None."""
    best: VocabularyTerm | None = None
    best_score = 0.0
    for term in terms:
        score = alias_score(term, mention)
        if score > best_score:
            best, best_score = term, score
    if best is None or best_score < BIND_FLOOR:
        return None
    return best.name
```

```python
# src/inquest/intake/proposal.py
from __future__ import annotations

import math
import re
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from inquest.intake.vocabulary import VocabularyTerm, normalize_identifier

_ID_HINT_RE = re.compile(r"(id|nbr|number|key|uuid|guid|ref|code|num)$", re.IGNORECASE)
_TOKEN_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_SKIP_DIRS = frozenset({".git", "node_modules", "dist", "build", "__pycache__", ".venv", "vendor"})
_GENERATED_MARKERS = ("generated", "pb2", ".min.", ".d.ts")
_SOURCE_EXTS = frozenset({".py", ".java", ".ts", ".tsx", ".js", ".go", ".sql"})


class VocabularyProposal(BaseModel):
    """Derivation output. A human approves it into the profile or it dies."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str = Field(min_length=1, description="Tenant the proposal is for.")
    app_name: str = Field(min_length=1, description="Checkout the scan walked.")
    run_id: str = Field(min_length=1, description="Derivation run identity.")
    terms: tuple[VocabularyTerm, ...] = Field(default=(), description="Proposed terms.")


def derive_checkout_terms(
    checkout: Path,
    *,
    tenant_id: str,
    app_name: str,
    run_id: str,
    min_files: int = 2,
    min_score: float = 1.0,
) -> VocabularyProposal:
    """Walk the checkout, cluster ID-shaped identifiers, propose canonical terms."""
    occurrences: dict[str, dict[str, int]] = {}
    for path in sorted(checkout.rglob("*")):
        if not path.is_file() or path.suffix not in _SOURCE_EXTS:
            continue
        if any(part in _SKIP_DIRS for part in path.parts):
            continue
        rel = path.relative_to(checkout).as_posix()
        if any(marker in rel for marker in _GENERATED_MARKERS):
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for token in _TOKEN_RE.findall(text):
            if len(token) > 3 and _ID_HINT_RE.search(token):
                occurrences.setdefault(token, {}).setdefault(rel, 0)
                occurrences[token][rel] += 1
    clusters: dict[str, list[str]] = {}
    for token in occurrences:
        clusters.setdefault(normalize_identifier(token), []).append(token)
    terms: list[VocabularyTerm] = []
    for canonical in sorted(clusters):
        aliases = sorted(set(clusters[canonical]))
        files = sorted({path for alias in aliases for path in occurrences[alias]})
        if len(files) < min_files:
            continue
        total = sum(occurrences[alias][path] for alias in aliases for path in occurrences[alias])
        score = len(files) * math.log1p(total)
        if score < min_score:
            continue
        provenance = f"{run_id} {','.join(files[:5])}"[:512]
        terms.append(VocabularyTerm(name=canonical, aliases=tuple(aliases), provenance=provenance))
    return VocabularyProposal(
        tenant_id=tenant_id, app_name=app_name, run_id=run_id, terms=tuple(terms)
    )
```

**Alternative considered:** Fuzzy string matching for binding. Rejected — fuzzy matching is how near-miss identifiers bind to the wrong table, and the whole point of a frozen vocabulary is precision the extractor can defend.

---

### D4: New frames pin `v2`; recorded frames never rewrite

**Decision:** `_FRAME_VERSION` advances from `"v1"` to `"v2"` because the reference taxonomy grew. New accepts mint `v2` frames; replays return the recorded frame with its recorded version, so a problem framed before vocabulary approval keeps its `v1` rows forever. Version is still a schema pin, not a counter: it changes exactly when the frame shape changes, and in-flight rows keep the semantics they started with. `ProblemFrame.version` stays an opaque string to C02, which reads frames by reference and never inspects kinds.

```python
# src/inquest/intake/accept.py (amended excerpt)
_FRAME_VERSION = "v2"


async def _resolve_profile(
    profiles: ProfilePort, tenant_id: str, pinned: str | None
) -> TenantProfile | None:
    """Default-then-first active profile; template pin wins when given."""
    if pinned is not None:
        return profiles.get(tenant_id, pinned)
    active = [p for p in profiles.list_for_tenant(tenant_id) if p.status is ProfileStatus.ACTIVE]
    if not active:
        return None
    for profile in sorted(active, key=lambda item: item.name):
        if profile.name == "default":
            return profile
    return sorted(active, key=lambda item: item.name)[0]
```

The existing `_pick_profile` body moves verbatim into `_resolve_profile` so vocabulary assembly and intent validation share one resolution: `accept` resolves the profile once after the replay check, builds the vocabulary snapshot when the port is wired (skipped when no active profile, which later refuses anyway), extracts with it, and passes the same profile into validation. `IntakeService.__init__` gains an optional trailing `vocabulary: VocabularyPort | None = None`; `None` preserves today's behavior exactly and keeps every existing unit test green without fakes rewritten.

**Alternative considered:** Re-extracting references on replay so old frames gain new kinds. Rejected — replay identity means the recorded outcome, and rewriting history under a new taxonomy would fork the audit trail the ledger depends on.

## Data Storage

Metadata chain, tenant RLS, no dual-schema readers. One additive nullable column on the existing profile table (migration `0004` after `0003`); intake tables gain no columns because reference kinds ride the existing `references` JSON and the version pin rides the existing `version` string.

`tenant_profile`: gains `vocabulary` JSON nullable, default `None`, holding `[ vocabulary term dicts... ]` (`{name, aliases[], locations[{location_kind, ref, datasource_id?}], provenance}`). `None` means no frozen vocabulary — the pre-vocabulary state every existing row already has. Repository `put` writes the block from the domain model; `_to_domain` maps `None` to `()`; corrupt entries fail closed rather than guessing, matching the existing enum discipline.

## Data Structures

Input and output schemas stay separate, never shared. `IntakeRequest` is unchanged: callers never supply vocabulary, so tenant text plus profile state fully determine the frame. `VocabularyTerm`, `VocabularyLocation`, `TableVocabulary`, and `VocabularySnapshot` are defined in D1; `VocabularyProposal` in D3. `FrameReference.kind` widens to `Literal["investigation", "table", "column", "datasource", "term"]` with the same field shape (`kind` plus `value`, value keeping the full surface token). `TenantProfile` gains `vocabulary: tuple[VocabularyTerm, ...] = ()` with a frozen-model default, so profiles built before this design validate unchanged. `IntakeConfig` gains `max_vocabulary_terms: int = Field(default=2000, ge=1, description="Ceiling on assembled terms; intake refuses over it")` — a ceiling, not a behavior switch, since vocabulary applies by presence, never by environment flag.

## Interfaces

| Port | Method | Notes |
|---|---|---|
| `VocabularyPort` | `snapshot(tenant_id, profile) -> VocabularySnapshot` | C08-owned; sync over stored snapshots, never live |
| `IntakePort` | `accept(request) -> IntakeJob` | Unchanged shape; resolves profile once, extracts with vocabulary when wired |
| `ProfilePort` | `put(profile) -> TenantProfile` | Unchanged shape; carries the frozen vocabulary block on approval |

Builders land with services: `build_intake_accept_service` gains an optional trailing vocabulary argument defaulting to `None`. No routes, no CLI, no new outbound clients. The offline proposal's interchange is a JSON file with the `VocabularyProposal` shape (`tenant_id`, `app_name`, `run_id`, `terms[]`); it is operator material under the operator directory, never committed.

## Implementation Detail

Assembly order: model deltas (`FrameReference` kind widening, `TenantProfile.vocabulary`, vocabulary values) → vocabulary service plus binding functions → `extract_references` gains the optional parameter with the `None` path byte-identical → accept reorder (resolve profile once, build snapshot, extract, validate with the same profile) → proposal function plus fixture checkouts → persistence (row column, repository mapping, `0004`) → tests → docs tick.

```mermaid
graph TD
    P[Problem text] --> R[Replay check by submission key]
    R -->|hit| J[Recorded job, recorded frame version]
    R -->|miss| F[Resolve profile once]
    F --> V[Vocabulary snapshot from block + stored catalogs]
    V --> E[extract_references with vocabulary]
    E --> K[resolve_kind, investigation routes only]
    K --> N[New frame pinned v2]
    N --> A[Validate intent, triage, record]
    O[Offline checkout scan] -.->|proposal JSON, human review| PROF[Profile vocabulary block]
```

`IntakeService.accept` keeps its decorators (`@traced("intake.accept")`, `@timed("intake.accept")`) and its log contract: one DEBUG at entry with problem chars, one INFO landmark at exit with tenant, frame, and disposition, now plus the vocabulary pin (`profile revision`, consumed snapshot fingerprints) on accepted jobs. Vocabulary assembly logs DEBUG at entry with subject and term counts and one INFO landmark with table, term, and fingerprint counts. Every `except` carries the traceback per the house rule; warnings stay on refusals and degraded-but-handled paths (absent snapshot, below-floor mention). No secrets, payloads, or raw problem text in any message — counts, bounded lists, and digests only.

## Migrations

`0004_profile_vocabulary.py` adds one nullable JSON column to `tenant_profile` with a matching downgrade that drops it; RLS policies are untouched. Offline SQL tests pin the add-column and drop-column statements exactly as prior migrations do. No data backfill: existing rows read as `None`, which maps to an empty vocabulary and therefore to today's extraction behavior.

```sql
ALTER TABLE tenant_profile ADD COLUMN vocabulary JSON NULL;
```

## Testing Philosophy

### Golden extraction vectors

Pin the new taxonomy with fixed scripted snapshots: `orders` alone grounds to `table` where yesterday it dropped; `orders:offer_id` with both sides stored grounds to `column`; a subject datasource id mentioned in text grounds to `datasource`; `offerId` against a frozen term canonicalizes to `term offer_id`; ungrounded `ledger:9` stays shape-only `term`; bare `offer_id` with no qualifier stays `term` even when some table carries that column. Every vector runs twice, with vocabulary absent and present, proving the absent path is byte-identical to today.

### Version and replay stability

New accepts mint `v2`; resubmission returns the recorded frame with its recorded version, so a `v1` frame built before vocabulary approval replays as `v1` with `v1` references. Same tenant plus same text plus same vocabulary state yields identical references; changing the profile revision or a snapshot fingerprint may change references for new fingerprints only, never recorded rows.

### Tenant isolation

A table grounded for tenant A never grounds for tenant B: snapshots are keyed by tenant, the extractor consults only the current tenant's snapshot, and cross-tenant vocabulary reads return no rows in the determinism proofs. A profile with no vocabulary block behaves exactly like today.

### Proposal determinism

Fixture checkouts under `tests/fixtures/` (analyzer input, lint-excluded) pin the scan: sorted walk order, skip directories, generated markers, ID-hint filter, cluster scoring, and tie-breaks by name. Approval is untested by construction — it is a human step outside the code.

### Contract and persistence

Port shapes asserted with scripted fakes; the C01 seam shape unchanged. Migration upgrade and downgrade SQL pinned offline; repository round-trip proves `None` maps to `()` and terms survive put and get. No live backends: every new test runs on scripted ports and SQLite, keeping the no-Docker slice green.

## Documentation Plan

### `docs/design/c08-vocabulary-derivation.md`

**Audience:** Implementers and reviewers.

This document. It is the decision record for the vocabulary follow-up: ownership, the closed kind growth, binding and derivation algorithms, versioning, migration shape, and test gates. It stays current through the build; any deviation lands here first.

### `docs/design/c08-intake-and-triage.md`

**Audience:** Implementers and reviewers.

D4 and the risks section point at this design doc, closing the recorded follow-up loop without rewriting slice history. The slice narrative (what each landed slice did) stays frozen; only the forward pointer changed.

### `components/c08-intake/README.md`

**Audience:** Component contributors.

The boundary contract names this design doc as the vocabulary record and keeps batch intake as the remaining deferred follow-up. One paragraph, no restructuring.

### `docs/plans/recommendations.log`

**Audience:** Session continuity.

The vocabulary-derivation entry moved from `OPEN` to `PLANNED` with this design doc as its reference. Batch intake stays `OPEN` and untouched.

### `docs/architecture/component-build-map.md` changes

**Audience:** Architects and wave planners.

Two edits. First, the C08 row gains one read-only seam: `C08 | C11, C01 workflow ports, C06 snapshot seam | Reads templates, grants, and stored catalog snapshots; dispatches through orchestration ports`. Second, the dependency edges note gains: `C08 --> C06 (read-only: stored catalog snapshots for vocabulary; no live capture)`. No wave or phase changes: vocabulary lands inside the C08 follow-up slot already recorded.

## Risks / Trade-offs

### Stale snapshots ground yesterday's nouns

**Risk:** Stored snapshots lag live schemas, so extraction can ground a renamed table until the next capture refreshes the snapshot.

**Mitigation:** The snapshot carries its fingerprint and checked time into the log line, so staleness is visible per job; grounding names tables but never reads rows, so a stale name cannot leak data — the live evidence path still fails closed on the real schema. Freshness policy itself stays with C06 capture, not this design.

### Vocabulary quality bounds extraction quality

**Risk:** A thin or careless profile block binds nothing (safe but useless) or, worse, an over-eager review freezes near-duplicate terms that canonicalize distinct mentions together.

**Mitigation:** Binding stays exact-or-normalized with a floor, so review errors degrade to hints rather than false claims; the proposal scores file spread over repetition to suppress locals; and nothing auto-applies — every term passes a human before it can influence a frame.

### Kind growth meets opaque readers

**Risk:** Future readers of frames that pattern-match on kind could mishandle the three new kinds.

**Mitigation:** The only kind-sensitive consumers today are `resolve_kind` (checks `investigation` only, unchanged) and the persistence mapper (validates against the widened literal, updated in the same change). The contract is documented here: new kinds never route, and any future consumer must treat unknown kinds as non-routing.

### Bare mentions stay unresolved by design

**Risk:** Operators may expect `offer_id` alone to resolve to its column, and read the persistent `term` as a failure.

**Mitigation:** Explicit non-goal with a precision rationale: unqualified columns are ambiguous, and claiming one is guessing. The design doc and README state this plainly so the behavior reads as intended, not broken.

## Accessibility

No user-facing surface ships in this design. Disposition reasons, refusal causes, and the proposal JSON are machine-readable structures for operators and future surfaces; error strings stay descriptive without relying on color or layout. If a future surface renders vocabulary state, it inherits the platform's accessibility obligations then, not here.
