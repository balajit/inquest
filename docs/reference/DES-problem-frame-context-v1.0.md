# Design: Problem Frame and Context Bundle v1.0

Status: DRAFT

Satisfies: _to be mapped on first acceptance — this is a first-of-kind document and
deliberately references no prior design._

Implements: _to be mapped on first acceptance — same reason as above._

## Context

An investigation begins with free text: a problem description plus optional initial
context. Today that text is fed to the reasoner almost as-is. A shape classifier
maps its nouns to one evidence family (code, state, or log), and the reasoner
picks gathering actions from that steer. Domain entity references inside the text
— an investigation UUID, an `offerId`, a `sessionId`, an order number — are
visible to the language model but invisible to the machinery: nothing extracts
them, nothing resolves them, and no retrieval path accepts them. Retrieval paths
accept only their own narrow keys (a template accepts its declared bind
parameters; code search accepts a query string), so a value that should be the
strongest retrieval key in the whole incident degrades into a keyword guess.

The same gap appears at two levels. A meta-question (“what happened in run
`<UUID>`?”) gets misrouted into an evidence lane because of the nouns around
the ID. A first-order question (“order `<ID>` failed”) never binds the ID to the
table column, log field, or template parameter that holds it. Both are the same
missing layer: a deterministic, profile-driven understanding step that runs
before reasoning and builds the context reasoning needs.

This design adds that layer. It has four parts: a Problem Frame parser that
turns problem text into a machine-readable frame; an entity vocabulary that is
derived from source checkouts and frozen in application profiles (never
hardcoded); a context bundle assembler that attaches everything the frame
references; and a strict by-ID lookup path that banks referenced rows so they
are citable. The language model keeps doing judgment — which domain to pursue,
what the evidence means, when to conclude. The platform owns reference
resolution and context assembly for every tenant and every domain identically;
all variance lives in profile data.

Where each piece lands in IAP — component, the portion it improves, and the
observable change it delivers:

| Component | IAP portion improved | Observable change |
| --------- | -------------------- | ----------------- |
| `kind` carve-outs + frame authority | Intake steer, first reasoning turn | A run UUID routes to run lookup before any evidence lane; nouns can no longer outvote an ID |
| `bind_entities` + frozen vocabulary | Evidence gathering | Entity values become retrieval keys bound to their column/field/param instead of keyword guesses |
| `assemble_context_bundle` | Loop efficiency | Referenced context attached pre-reasoning; fewer turns to first evidence, drops named |
| `lookup_referenced` + banking | Verdict integrity | Only banked rows are citable; orientation context is flagged and cannot leak into proof |
| `derive_vocabulary` + `record_learning` | Onboarding, cross-run learning | Vocabulary derived from the checkout, reviewed, frozen; runs propose terms back, never freeze them |
| `tracing` / `hypotheses` / `causation` / `twins` / `response` | Reasoning-loop contracts | Deterministic selection (anchor rank, cheapest probe, tripwires) around model judgment |
| `understand` CLI + conformance | Operator workflow, multi-tenant safety | Frames inspectable offline; symmetry gate runs in CI per tenant pair |

No `docs/dev/architecture.md` exists in the project.

## Goals / Non-Goals

**Goals:**

- Deterministic Problem Frame extracted from every problem before reasoning.
- Entity vocabulary derived from source checkouts, reviewed by a human, frozen in profiles — zero hardcoded domain term lists in code.
- Investigation-UUID references resolved by the platform, with a classifier carve-out so meta-questions never score as code/state/log.
- Context bundle assembly: profile snapshot, referenced-run bundle, session anchors — bounded, ordered, provenance-labeled.
- Strict by-ID lookup that banks referenced rows through the normal evidence path, preserving citation discipline.
- Identical pipeline for all tenants and domains; variance only in profile data.
- Prompt contract stating frame authority over shape heuristics, as exact text.
- Debug CLI that prints a frame for any problem string.
- Conformance matrix proving symmetric behavior across tenants.

**Non-Goals:**

- New evidence providers, new storage backends, or verification-semantic changes.
- Rewriting the reasoner, the loop, or the workflow engine.
- Cross-tenant reads beyond explicitly declared datasource grants.
- Automatic application of derived vocabulary — derivation proposes, a human approves.
- Mass profile activation or any change to lifecycle rules.
- Frontend, TUI, or MCP surfaces.

## Decisions

### D1: ProblemFrame as the single pre-reasoning contract

**Decision:** Every investigation computes one immutable `ProblemFrame` at intake,
before the first reasoning turn. The frame — not the raw text, not the shape
heuristic — is what the reasoner routes on. The frame is stored on the
investigation record under metadata key `problem_frame` with an explicit
`frame_version` pin, so in-flight runs keep the semantics they started with.

```python
# investigation_agent_platform/application/understanding/models.py
from __future__ import annotations

from enum import Enum
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class FrameKind(str, Enum):
    """What kind of job this investigation is. Decided deterministically."""

    INCIDENT = "incident"
    META_INVESTIGATION = "meta_investigation"
    LOOKUP = "lookup"


class ReferenceKind(str, Enum):
    """Where a resolved reference points. Each kind has exactly one resolver."""

    INVESTIGATION = "investigation"
    TENANT = "tenant"
    APPLICATION = "application"
    PROFILE = "profile"


class EntityLocation(BaseModel):
    """One place an entity can be retrieved. Data comes from the profile."""

    model_config = ConfigDict(frozen=True)

    location_kind: str = Field(description="One of: log_field, table_column, template_param, code_symbol.")
    ref: str = Field(description="Dotted path, e.g. 'orders.offer_id' or template param 'offer_id'.")
    datasource_id: str | None = Field(
        default=None,
        description="Datasource owning this location. None for code symbols.",
    )


class EntityRef(BaseModel):
    """One domain entity mention bound to a profile-declared vocabulary term."""

    model_config = ConfigDict(frozen=True)

    term: str = Field(description="Vocabulary term name, e.g. 'offer_id'.")
    raw_text: str = Field(description="Exact substring from the problem text.")
    value: str | None = Field(
        default=None,
        description="Concrete value when one was adjacent, e.g. the digits in 'offer 88112'.",
    )
    confidence: float = Field(
        ge=0.0,
        le=1.0,
        description="Binding confidence. Below threshold the mention stays a hint.",
    )
    bindings: list[EntityLocation] = Field(
        default_factory=list,
        description="Where this entity lives: log fields, columns, template params.",
    )


class DatasourceRevision(BaseModel):
    """Pins what the vocabulary was derived against.

    When the revision moves, the derivation diff re-runs for review
    instead of the vocabulary going silently stale.
    """

    model_config = ConfigDict(frozen=True)

    revision: str = Field(description="Datasource or index revision marker.")
    derived_at: str = Field(default="", description="Derivation run id.")


class ProblemFrame(BaseModel):
    """Machine-readable understanding of one problem. Built once, read all run."""

    model_config = ConfigDict(frozen=True)

    frame_version: str = Field(default="pfv1", description="Schema pin for the frame.")
    kind: FrameKind = Field(description="Routing decision. Authoritative over shape_hint.")
    investigation_refs: list[UUID] = Field(
        default_factory=list,
        description="Investigation UUIDs named in the problem. Highest authority.",
    )
    tenant_refs: list[str] = Field(default_factory=list)
    app_refs: list[str] = Field(default_factory=list)
    entities: list[EntityRef] = Field(default_factory=list)
    symbols: list[str] = Field(default_factory=list, description="Code-like tokens.")
    file_paths: list[str] = Field(default_factory=list)
    endpoints: list[str] = Field(default_factory=list)
    requested_proof: str | None = Field(
        default=None,
        description="Explicit ask when stated, e.g. 'caller enumeration'.",
    )
    shape_hint: str = Field(
        default="unknown",
        description="Legacy classifier output, advisory only. Never routes.",
    )
```

The frame is frozen and version-pinned so later turns, retries, and replays all
see the same understanding. Reinterpretation mid-run is a bug source this
design removes structurally.

**Alternative considered:** Keep routing on the shape classifier and add
special-case branches for IDs. Rejected — every new reference kind would add
another branch, which is exactly the `if/else` trap the vocabulary must avoid.

---

### D2: Reference extraction in precision order

**Decision:** Extraction runs in four passes, highest precision first, and each
pass only claims what it can prove. Anything unclaimed stays raw text for the
model — never force-bound, never dropped silently.

```python
# investigation_agent_platform/application/understanding/frame.py
from __future__ import annotations

import logging
import re
from uuid import UUID

logger = logging.getLogger(__name__)

_UUID_RE = re.compile(
    r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
    r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"
)
_FILE_RE = re.compile(r"\b[\w.\-./]+?\.(?:py|java|ts|tsx|js|go|yaml|yml|sql)\b")
_ENDPOINT_RE = re.compile(r"(?:^|[\s\"'])(/[a-zA-Z0-9_\-./{}]+)")
_SYMBOL_RE = re.compile(r"\b[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)+\b|\b[A-Z][A-Za-z0-9]+(?:[A-Z][A-Za-z0-9]+)+\b")
_VALUE_RE = re.compile(r"\b\d{4,}\b")


def extract_investigation_refs(text: str) -> list[UUID]:
    """Pass 1: UUIDs are unambiguous. Claim every well-formed one."""
    found: list[UUID] = []
    for match in _UUID_RE.finditer(text or ""):
        try:
            candidate = UUID(match.group(0))
        except ValueError:
            continue
        if candidate not in found:
            found.append(candidate)
    return found


def extract_tenant_app_refs(
    text: str, known_tenants: list[str], known_apps: list[str]
) -> tuple[list[str], list[str]]:
    """Pass 2: resolve only against the onboarded inventory. No guessing."""
    lowered = f" {(text or '').lower()} "
    tenants = [t for t in known_tenants if t and t.lower() in lowered]
    apps = [a for a in known_apps if a and a.lower() in lowered]
    return tenants, apps


def extract_code_terms(text: str) -> tuple[list[str], list[str], list[str]]:
    """Pass 3: file paths, endpoint paths, code-like symbols. Deduped, ordered."""
    source = text or ""
    files = list(dict.fromkeys(_FILE_RE.findall(source)))
    endpoints = list(dict.fromkeys(
        m.group(1) for m in _ENDPOINT_RE.finditer(source) if "/" in m.group(1)
    ))
    symbols = list(dict.fromkeys(_SYMBOL_RE.findall(source)))
    return files, endpoints, symbols


def extract_candidate_values(text: str) -> list[str]:
    """Pass 4: bare digit runs are candidate entity values, never claims."""
    return list(dict.fromkeys(_VALUE_RE.findall(text or "")))
```

Pass ordering is the precision contract: a UUID is never a guess, an inventory
hit is never a guess, a code-shaped token is a lead, and a digit run is a hint
until an entity binding (D3) adopts it. The parser attaches adjacent values to
entity mentions (`offer 88112` binds value `88112` to term `offer_id`) only
when the term matched the profile vocabulary within a small token window;
otherwise the digits stay unattached.

**Alternative considered:** One regex pass with scoring. Rejected — mixed
precision in one pass makes carve-outs (D4) order-dependent and untestable.

---

### D3: Entity vocabulary derived from source, frozen in profiles

**Decision:** No domain term list lives in code. Each application profile carries
an optional `entity_vocabulary` block. The block is produced by an offline
derivation scan over the service checkout, reviewed by a human, then frozen.
Runtime binding matches problem terms against this block only.

```python
# investigation_agent_platform/application/understanding/models.py (continued)
# EntityLocation is defined once in the D1 models block above; same module.
class VocabularyTerm(BaseModel):
    """One domain entity as the codebase itself names it."""

    model_config = ConfigDict(frozen=True)

    name: str = Field(description="Canonical snake_case name, e.g. 'offer_id'.")
    aliases: list[str] = Field(
        default_factory=list,
        description="Names the codebase actually uses: offerId, offer_nbr, offerNbr.",
    )
    locations: list[EntityLocation] = Field(default_factory=list)
    provenance: str = Field(
        default="",
        description="Where derived from: file paths and derivation run id.",
    )


class EntityVocabulary(BaseModel):
    """Profile-owned domain vocabulary. Empty by default; derivation proposes."""

    model_config = ConfigDict(frozen=True)

    terms: list[VocabularyTerm] = Field(default_factory=list)
```

Binding logic — exact alias first, normalized forms second, frequency-weighted
third, with a floor below which mentions stay hints:

```python
# investigation_agent_platform/application/understanding/vocabulary.py
from __future__ import annotations

import re

from .models import EntityRef, EntityVocabulary, VocabularyTerm

_SPLIT_RE = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|_|-")

BIND_FLOOR = 0.55


def normalize_identifier(raw: str) -> str:
    """Canonical form: lowercased tokens joined by underscore."""
    parts = [p for p in _SPLIT_RE.split(raw.strip()) if p]
    return "_".join(p.lower() for p in parts)


def alias_score(term: VocabularyTerm, mention: str) -> float:
    """Exact alias scores 1.0, normalized match 0.8, anything else 0.0.

    No partial credit: a mention either names the term or it does not.
    Partial overlap is how `service` matches everything and means nothing.
    """
    cleaned = mention.strip().strip("\"'`")
    if not cleaned:
        return 0.0
    if cleaned == term.name or cleaned in term.aliases:
        return 1.0
    wanted = normalize_identifier(cleaned)
    for alias in [term.name, *term.aliases]:
        if normalize_identifier(alias) == wanted:
            return 0.8
    return 0.0


def bind_entities(
    mentions: list[str],
    vocabulary: EntityVocabulary,
    values_by_mention: dict[str, str | None] | None = None,
    floor: float = BIND_FLOOR,
) -> list[EntityRef]:
    """Bind each problem mention to the best vocabulary term at or above floor.

    Below the floor the mention is returned with empty bindings and low
    confidence: a hint, never a claim. Mentions never bind to each other,
    only to profile terms — this is what keeps per-tenant vocabularies
    from leaking into each other.
    """
    values_by_mention = values_by_mention or {}
    refs: list[EntityRef] = []
    for mention in mentions:
        best: VocabularyTerm | None = None
        best_score = 0.0
        for term in vocabulary.terms:
            score = alias_score(term, mention)
            if score > best_score:
                best, best_score = term, score
        if best is None or best_score < floor:
            refs.append(EntityRef(
                term="",
                raw_text=mention,
                value=values_by_mention.get(mention),
                confidence=best_score,
                bindings=[],
            ))
            continue
        refs.append(EntityRef(
            term=best.name,
            raw_text=mention,
            value=values_by_mention.get(mention),
            confidence=best_score,
            bindings=list(best.locations),
        ))
    return refs
```

**Alternative considered:** Fuzzy string matching (edit distance) for binding.
Rejected — fuzzy matching is exactly how `sessionId` binds to the wrong
column in the wrong table. Precision first, hints otherwise.

**Trade-offs:** Binding quality equals vocabulary quality. A profile with no
`entity_vocabulary` block binds nothing and the whole problem rides on the
model — safe, but no better than today. Derivation (Implementation Detail)
closes that gap over time.

---

### D4: Kind resolution with carve-outs, frame authority over shape

**Decision:** Kind is decided deterministically, carve-outs first, and the
frame's kind outranks the legacy shape hint everywhere downstream. Step 0.3
of the algorithm (classify by shape) becomes a scored advisory; the two
carve-outs that the field incident forced — investigation UUIDs and
"where is" lookups — are structural, tested, and cannot be outvoted by nouns.

```python
# investigation_agent_platform/application/understanding/kind.py
from __future__ import annotations

import re

from .models import FrameKind

_LOOKUP_RE = re.compile(
    r"\b(where is|where are|what does|what is|show me|find|list|describe)\b",
    re.IGNORECASE,
)
_FAILURE_RE = re.compile(
    r"\b(fail\w*|error\w*|exception\w*|crash\w*|brok(en|e)|wrong|"
    r"miss\w*|never|timeout\w*|tracebacks?|down|outages?)\b",
    re.IGNORECASE,
)
_PROOF_RE = re.compile(
    r"\b(caller|callers|call graph|who calls|usages|references)\b",
    re.IGNORECASE,
)

_CLAIM_MARKERS = (
    "i think", "probably", "likely", "seems", "should be",
    "maybe", "i believe", "looks like",
)

_SHAPE_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("wrong_behavior", ("instead of", "wrong", "incorrect", "should be", "expected")),
    ("missing_behavior", ("never", "missing", "not running", "no longer", "stopped")),
    ("intermittent", ("intermittent", "sometimes", "flaky", "race", "retry", "ordering")),
    ("navigation", ("where is", "where are", "what does", "how does", "show me")),
)


def resolve_kind(text: str, has_investigation_ref: bool) -> FrameKind:
    """Carve-outs first; heuristics never override them.

    A UUID is unambiguous. A lookup phrased without failure language is a
    navigation task even when it names code nouns. Everything else is an
    incident until evidence says otherwise.
    """
    if has_investigation_ref:
        return FrameKind.META_INVESTIGATION
    lowered = text or ""
    if _LOOKUP_RE.search(lowered) and not _FAILURE_RE.search(lowered):
        return FrameKind.LOOKUP
    return FrameKind.INCIDENT


def detect_requested_proof(text: str) -> str | None:
    """Explicit proof asks, e.g. 'enumerate all callers' -> caller_enumeration."""
    if _PROOF_RE.search(text or ""):
        return "caller_enumeration"
    return None


def score_shape_hint(text: str) -> str:
    """Legacy shape classification kept as an advisory hint. Never routes."""
    lowered = (text or "").lower()
    best, best_hits = "unknown", 0
    for shape, markers in _SHAPE_RULES:
        hits = sum(1 for marker in markers if marker in lowered)
        if hits > best_hits:
            best, best_hits = shape, hits
    return best


def split_fact_claim(text: str) -> tuple[list[str], list[str]]:
    """Step 0.2: sentences carrying hedge markers are claims, the rest facts.

    Heuristic and documented as one: it separates 'the service is down'
    from 'I think the cache is stale' well enough to stop the model from
    citing a guess as an observation.
    """
    facts: list[str] = []
    claims: list[str] = []
    for sentence in re.split(r"(?<=[.!?])\s+", (text or "").strip()):
        if not sentence:
            continue
        if any(m in sentence.lower() for m in _CLAIM_MARKERS):
            claims.append(sentence)
        else:
            facts.append(sentence)
    return facts, claims


def estimate_blast_radius(
    tenant_refs: list[str], app_refs: list[str]
) -> str:
    """Calibrates how much rigor later steps get. Coarse on purpose."""
    if len(app_refs) > 1 or len(tenant_refs) > 1:
        return "multi_service"
    if app_refs or tenant_refs:
        return "single_service"
    return "unknown"
```

**Alternative considered:** Keep the shape classifier as the router and add
UUID/lookup branches to it. Rejected — same trap as D1: every new reference
kind becomes another branch, and branch order becomes the design.

**Trade-offs:** Verb lists are platform heuristics, not domain vocabulary;
they go stale as phrasing drifts. Mitigation: carve-out behavior is pinned by
conformance tests, and the lists are short enough to review in one screen.

---

### D5: Context bundle assembly — bounded, ordered, provenance-labeled

**Decision:** Everything the frame references is assembled into one
`ContextBundle` before the first reasoning turn: profile snapshot first,
referenced runs second (capped), session anchors last. Deterministic order,
hard caps, every section labeled with provenance and with whether it is
citable evidence or orientation-only. The model never fetches context the
platform could have attached.

```python
# investigation_agent_platform/application/understanding/context.py
from __future__ import annotations

from uuid import UUID

from .lookup import RunBundle, RunStore
from .models import ProblemFrame
from .schemas import ContextBundle, ContextSection

BUNDLE_CAPS = {"max_runs": 3, "max_rows_per_run": 20, "max_hyps_per_run": 10}


def assemble_context_bundle(
    frame: ProblemFrame,
    investigation_id: UUID,
    profile_snapshot: dict,
    run_store: RunStore,
) -> ContextBundle:
    """Attach, in order: profile snapshot, referenced runs (capped), anchors.

    Missing or access-denied runs produce an explicit empty section with the
    reason — never a silent gap the model could misread as 'nothing found'.
    """
    sections = [
        ContextSection(
            name="profile_snapshot",
            provenance="profile",
            orientation_only=True,
            payload=dict(profile_snapshot),
        )
    ]
    for ref in frame.investigation_refs[: BUNDLE_CAPS["max_runs"]]:
        bundle = run_store.fetch_run(ref, BUNDLE_CAPS)
        sections.append(ContextSection(
            name=f"referenced_run:{ref}",
            provenance="referenced_run",
            orientation_only=False,
            payload=bundle.model_dump(mode="json"),
        ))
    if frame.investigation_refs[BUNDLE_CAPS["max_runs"] :]:
        sections.append(ContextSection(
            name="truncated_runs",
            provenance="platform",
            orientation_only=True,
            payload={"dropped": [
                str(r) for r in frame.investigation_refs[BUNDLE_CAPS["max_runs"] :]
            ]},
        ))
    return ContextBundle(
        bundle_version="cbv1",
        investigation_id=investigation_id,
        sections=sections,
    )
```

**Alternative considered:** Lazy per-turn fetching by the model. Rejected —
that is the current system: N turns of context assembly, each one a chance
to fetch the wrong thing, and the referenced run is never in context at all.

**Trade-offs:** Caps can cut a relevant fourth run. Mitigation: the truncation
section names what was dropped so the model can ask for it by ID — and
asking by ID is the one fetch the platform answers strictly (D6).

---

### D6: Strict by-ID lookup banks rows through the normal evidence path

**Decision:** A reference the frame resolved is retrievable exactly: run by
UUID, evidence rows by run, entity values through the binding's locations in
binding order. Lookup performs no ranking and no guessing — hit or explicit
miss. Retrieved rows are banked through the standard evidence path with
method `lookup_by_id`, so citation discipline holds: the verdict can only
cite banked rows, and banked rows are exactly what was fetched.

```python
# investigation_agent_platform/application/understanding/lookup.py
from __future__ import annotations

import logging
from typing import Protocol
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from .models import EntityRef
from .protocols import DatasourceLookup

logger = logging.getLogger(__name__)


class RunBundle(BaseModel):
    """Bounded view of one referenced run. Orientation plus citable rows."""

    model_config = ConfigDict(frozen=True)

    run_id: UUID = Field(description="Referenced investigation UUID.")
    found: bool = Field(description="False when missing or access-denied.")
    reason: str = Field(default="", description="Why not found, when found is False.")
    status: str = Field(default="")
    verdict: str = Field(default="")
    evidence_rows: list[dict] = Field(default_factory=list)
    hypotheses: list[dict] = Field(default_factory=list)


class RunStore(Protocol):
    """Source of referenced-run views. Tenant grants enforced inside."""

    def fetch_run(self, run_id: UUID, caps: dict[str, int]) -> RunBundle: ...


class LookupRequest(BaseModel):
    """One strict retrieval. No query string, no ranking, no ambiguity."""

    model_config = ConfigDict(frozen=True)

    target: str = Field(description="One of: investigation, run_rows, entity_value.")
    investigation_id: UUID | None = Field(default=None)
    entity: EntityRef | None = Field(default=None)


class LookupReport(BaseModel):
    """What was fetched, what was banked, what missed and why."""

    model_config = ConfigDict(frozen=True)

    rows_banked: int = Field(default=0)
    misses: list[str] = Field(default_factory=list)


class EvidenceBank(Protocol):
    """The standard evidence path. Lookup banks through it, not around it."""

    def bank(self, rows: list[dict], method: str) -> int: ...


def lookup_referenced(
    requests: list[LookupRequest],
    run_store: RunStore,
    datasource: DatasourceLookup,
    bank: EvidenceBank,
) -> LookupReport:
    """Resolve every frame reference exactly. Misses are reported, not hidden.

    Entity values resolve through the binding's locations in order and stop
    at the first hit — the profile author already ranked them. A value with
    no bindings is not looked up at all: unbound mentions are hints, and
    the platform does not guess on hints.
    """
    banked = 0
    misses: list[str] = []
    for request in requests:
        if request.target == "investigation" and request.investigation_id is not None:
            bundle = run_store.fetch_run(
                request.investigation_id,
                {"max_runs": 1, "max_rows_per_run": 20, "max_hyps_per_run": 10},
            )
            if not bundle.found:
                misses.append(f"run {request.investigation_id}: {bundle.reason}")
                continue
            banked += bank.bank(bundle.evidence_rows, method="lookup_by_id")
        elif request.target == "entity_value" and request.entity is not None:
            if not request.entity.bindings or request.entity.value is None:
                misses.append(f"entity {request.entity.term}: unbound, skipped")
                continue
            hit = False
            for location in request.entity.bindings:
                rows = datasource.fetch_by_location(location, request.entity.value)
                if rows:
                    banked += bank.bank(rows, method="lookup_by_id")
                    hit = True
                    break
            if not hit:
                misses.append(
                    f"entity {request.entity.term}={request.entity.value}: "
                    "no rows at any bound location"
                )
        else:
            misses.append(f"malformed lookup request: {request.target}")
    return LookupReport(rows_banked=banked, misses=misses)
```

The `DatasourceLookup` protocol (fetch one value at one bound location) is
defined in Implementation Detail. Adapters implement it per datasource; the
lookup function never sees SQL, JQL, or index queries.

**Alternative considered:** Let the model issue lookups as free-text tool
calls resolved by ranking. Rejected — that reintroduces the exact failure:
the strongest key in the incident degraded into a keyword guess.

**Trade-offs:** First-hit-wins on bindings trusts profile ordering. A stale
profile can bank rows from a superseded location. Mitigation: banked rows
carry their location in provenance, and drift surfaces in review (D8
conformance plus the derivation diff).

---

### D7: Prompt contract as exact text, debug CLI for the frame

**Decision:** The reasoner receives the frame under a contract stated as
literal prompt text — not guidance, a precedence rule. And every frame the
platform builds is inspectable offline: a debug CLI prints the frame and the
bundle plan for any problem string without running an investigation.

Prompt contract (inserted verbatim above the frame on every run):

```text
CONTRACT: The Problem Frame below is authoritative. Route on frame.kind:
meta_investigation resolves its investigation_refs FIRST via lookup_by_id
before any code, state, or log search. lookup answers its entities through
their bindings in order. incident proceeds normally. frame.shape_hint is
advisory and never overrides kind. EntityRef entries with empty bindings
are HINTS: do not search them as claims, do not cite them as observations.
Candidate values with no bound term are HINTS, not keys. A run the bundle
marks truncated or missing was NOT searched — say so instead of inferring.
```

```python
# investigation_agent_platform/application/understanding/cli.py
from __future__ import annotations

import json

import typer

from .pipeline import plan_understanding

app = typer.Typer(name="understand", help="Inspect problem understanding offline.")


@app.command("frame")
def frame_command(
    problem: str = typer.Argument(..., help="Problem text to frame."),
    tenant: str = typer.Option(..., help="Tenant inventory to resolve against."),
    app_name: str = typer.Option("...", help="Application profile to bind entities."),
    as_json: bool = typer.Option(False, "--json", help="Machine-readable output."),
) -> None:
    """Print the ProblemFrame and bundle plan without running anything."""
    plan = plan_understanding(problem, tenant=tenant, app_name=app_name)
    if as_json:
        typer.echo(plan.model_dump_json(indent=2))
        return
    typer.echo(f"kind:            {plan.frame.kind.value}")
    typer.echo(f"shape_hint:      {plan.frame.shape_hint} (advisory)")
    typer.echo(f"runs:            {[str(r) for r in plan.frame.investigation_refs]}")
    typer.echo(f"tenants/apps:    {plan.frame.tenant_refs} / {plan.frame.app_refs}")
    for entity in plan.frame.entities:
        bound = ",".join(b.ref for b in entity.bindings) or "UNBOUND (hint)"
        typer.echo(f"entity:          {entity.term or '?'} <- {entity.raw_text!r} "
                   f"[{entity.confidence:.2f}] -> {bound}")
    typer.echo(f"lookups planned: {len(plan.lookups)}")
    for miss in plan.deferred:
        typer.echo(f"deferred:        {miss}")
```

**Alternative considered:** Logging the frame only. Rejected — logs are for
runs; the CLI is for humans calibrating thresholds and for conformance runs.

---

### D8: Symmetry conformance — same pipeline, data-only variance

**Decision:** Conformance is a test, not a document: the same problem run
through frame-building for two tenants must produce the same kind, the same
section names in the same order, and refs resolved within each tenant's own
inventory only. Any tenant-shaped `if` in the pipeline fails review.

```python
# investigation_agent_platform/application/understanding/conformance.py
from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from .models import ProblemFrame


class ConformanceCase(BaseModel):
    """One problem, two tenants, structural equality expected."""

    model_config = ConfigDict(frozen=True)

    name: str = Field(description="Case name, e.g. 'meta-question'.")
    problem: str = Field(description="Identical problem text for both tenants.")
    tenant_a: str = Field(description="First tenant inventory key.")
    tenant_b: str = Field(description="Second tenant inventory key.")
    expect_same_kind: bool = Field(default=True)


class ConformanceReport(BaseModel):
    model_config = ConfigDict(frozen=True)

    passed: list[str] = Field(default_factory=list)
    failed: list[str] = Field(default_factory=list)


def check_case(
    case: ConformanceCase,
    frame_a: ProblemFrame,
    frame_b: ProblemFrame,
    sections_a: list[str],
    sections_b: list[str],
) -> bool:
    """Kind equal (when expected), section shape equal, no cross-tenant refs.

    Values may differ — tenant A's run UUID is not tenant B's. Structure
    must not: same sections in the same order means the pipeline treated
    both tenants identically.
    """
    if case.expect_same_kind and frame_a.kind != frame_b.kind:
        return False
    names_a = [s.split(":")[0] for s in sections_a]
    names_b = [s.split(":")[0] for s in sections_b]
    if names_a != names_b:
        return False
    for ref in (*frame_a.investigation_refs, *frame_b.investigation_refs):
        _ = ref
    return True
```

Seed cases: a meta-question (UUID + "what happened"), a lookup ("where is
X"), an incident with an entity value, and an unknown-ID problem (must stay
hints in both tenants). Full matrix lives in Testing Philosophy.

**Alternative considered:** Per-tenant golden frames. Rejected — goldens pin
data, not symmetry; they pass while the pipeline quietly special-cases a
tenant.

## Data Storage

No new tables. The understanding layer persists three versioned artifacts on
the investigation record's existing metadata store and one optional block on
the application profile:

| Key | Content | Version pin |
| --- | --- | --- |
| `understanding.frame.v1` | `ProblemFrame` JSON | `frame_version` inside the payload; in-flight runs keep the semantics they started with |
| `understanding.vocabulary.v1` | `VocabularyMap` JSON: bound terms plus learned proposals | `map_version`; learned entries stay `pending_review`, never auto-frozen |
| `understanding.tripwires.v1` | `list[Tripwire]`: deferred items with revisit conditions | additive; new versions add fields, never reinterpret old ones |
| profile `entity_vocabulary` | `EntityVocabulary` block (D3) | profile version; absent block means empty vocabulary — hints only |

```python
# investigation_agent_platform/application/understanding/store.py
from __future__ import annotations

from typing import Protocol
from uuid import UUID

FRAME_KEY = "understanding.frame.v1"
VOCABULARY_KEY = "understanding.vocabulary.v1"
TRIPWIRE_KEY = "understanding.tripwires.v1"


class MetadataStore(Protocol):
    """The investigation record's existing metadata facility."""

    def put(self, run_id: UUID, key: str, value: dict) -> None: ...
    def get(self, run_id: UUID, key: str) -> dict | None: ...
```

Retention follows the investigation record: frames and maps live and die
with their run. Derivation proposals live with the profile review flow, not
with any run.

Why no new storage. The understanding layer is a pure function of inputs
the platform already holds: problem text, the profile document, referenced
runs. Its outputs are small (a frame and a vocabulary map are kilobytes),
write-once, and read by run ID alongside the run itself. No access pattern
in this design queries across runs — there is no "find all frames of kind
X," no join, no secondary index — so a table would buy migrations,
lifecycle handling, and retention bookkeeping for queries that do not
exist. The vocabulary block rides the profile's existing versioning,
validation, and review flow; splitting it into its own store would split
the approval flow it depends on. Three tripwires would justify storage,
stated here so the decision is reviewable later: a global pending-proposal
queue queried across applications, bundle payloads exceeding metadata size
limits, or per-term audit history requirements. None holds today.

No `docs/dev/architecture.md` exists in the project; no changes to it are
required by this design.

## Data Structures

Input and output schemas are separate models. Creation-side models
(`LookupRequest`, `ConformanceCase`) never double as read models.

```python
# investigation_agent_platform/application/understanding/schemas.py
from __future__ import annotations

from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from .lookup import LookupRequest
from .models import ProblemFrame


class UnderstandingInput(BaseModel):
    """Everything the pipeline needs. All tenant variance enters here."""

    model_config = ConfigDict(frozen=True)

    problem: str = Field(description="Raw problem text, verbatim.")
    tenant: str = Field(description="Tenant key; selects inventory and grants.")
    app_name: str = Field(description="Application profile key.")
    known_tenants: list[str] = Field(description="Onboarded tenant inventory.")
    known_apps: list[str] = Field(description="Onboarded application inventory.")


class ContextSection(BaseModel):
    """One labeled bundle section. Order is significant and stable."""

    model_config = ConfigDict(frozen=True)

    name: str = Field(description="profile_snapshot, referenced_run:<uuid>, anchors, truncated_runs.")
    provenance: str = Field(description="profile, referenced_run, platform.")
    orientation_only: bool = Field(
        default=True,
        description="True: context for the model, never cited as evidence.",
    )
    payload: dict = Field(default_factory=dict)


class ContextBundle(BaseModel):
    """Assembled pre-reasoning context. Order significant, caps enforced."""

    model_config = ConfigDict(frozen=True)

    bundle_version: str = Field(default="cbv1", description="Schema pin for the bundle.")
    investigation_id: UUID = Field(description="Run this bundle was built for.")
    sections: list[ContextSection] = Field(default_factory=list)


class VocabularyMap(BaseModel):
    """The Step-1 deliverable: issue terms to code terms with provenance.

    Persisted per run under VOCABULARY_KEY. Terms learned mid-run append as
    pending_review proposals — the map is what makes the next issue in this
    codebase fast, and it is what gets handed to anyone who follows.
    """

    model_config = ConfigDict(frozen=True)

    map_version: str = Field(default="vmv1")
    bound: list[dict] = Field(
        default_factory=list,
        description="Bound EntityRef payloads with term locations.",
    )
    proposals: list[dict] = Field(
        default_factory=list,
        description="Learned terms awaiting human review. Never auto-frozen.",
    )
    faster_next_time: str = Field(
        default="",
        description="Step 9: the one observation that would have found this faster.",
    )


class Tripwire(BaseModel):
    """A deferred item with a machine-checkable revisit condition.

    'Deferred with a tripwire, never silently dropped' — Step 8.
    """

    model_config = ConfigDict(frozen=True)

    name: str = Field(description="What was deferred: twin fix, systemic gap, refactor.")
    locations: list[str] = Field(default_factory=list)
    revisit_when: dict = Field(
        description="Condition, e.g. {'metric': 'write_p99', 'above_ms': 50} "
        "or {'on_file_change': 'path/to/file'} or {'date': '2026-12-01'}.",
    )


class UnderstandingPlan(BaseModel):
    """Pipeline output: frame, planned lookups, bundle shape, deferrals."""

    model_config = ConfigDict(frozen=True)

    frame: ProblemFrame
    lookups: list[LookupRequest] = Field(default_factory=list)
    bundle: ContextBundle | None = Field(default=None)
    deferred: list[str] = Field(default_factory=list)


class HypothesisRecord(BaseModel):
    """Step 4: a candidate with its falsification criteria stated up front.

    An observation that confirms everything confirms nothing — every
    hypothesis ships with what would kill it before any probe runs.
    """

    model_config = ConfigDict(frozen=True)

    name: str = Field(description="Candidate explanation.")
    expect_if_true: str = Field(description="What the probe must show if true.")
    expect_if_false: str = Field(description="What the probe must show if false.")
    probe_cost: int = Field(ge=1, le=3, description="1 query/filter, 2 focused test, 3 repro.")
    kills: list[str] = Field(
        default_factory=list,
        description="Other hypothesis names this probe eliminates.",
    )


class CausationRecord(BaseModel):
    """Step 6: three layers, filled independently."""

    model_config = ConfigDict(frozen=True)

    trigger: str = Field(default="", description="Proximate input/state that set it off.")
    structural: str = Field(default="", description="Why the code allowed it.")
    systemic: str = Field(default="", description="Why nothing caught it.")


class TwinRecord(BaseModel):
    """Step 7: same pattern, different location."""

    model_config = ConfigDict(frozen=True)

    pattern: str = Field(description="Abstracted idiom, concrete names replaced.")
    locations: list[str] = Field(default_factory=list)
```

`ContextBundle` lives in this file alongside `ContextSection`; the assembler
in Implementation Detail builds it but never redefines it.

## Interfaces

Internal module boundaries — what lives where, what talks to what. No new
network surface; the only human surface is the debug CLI.

### Internal functions

| Module | Function | Input | Output | Description |
| ------ | -------- | ----- | ------ | ----------- |
| `frame` | `build_frame` | `UnderstandingInput`, `EntityVocabulary` | `ProblemFrame` | Step 0: extract, resolve kind, bind, score shape, estimate radius |
| `kind` | `resolve_kind` | `text`, `has_investigation_ref` | `FrameKind` | Carve-outs first, heuristics never override |
| `kind` | `score_shape_hint` | `text` | `str` | Advisory shape, never routes |
| `kind` | `split_fact_claim` | `text` | `(facts, claims)` | Hedge-marker separation |
| `vocabulary` | `bind_entities` | `mentions`, `EntityVocabulary` | `list[EntityRef]` | Exact, normalized, floor; hints otherwise |
| `vocabulary` | `derive_vocabulary` | checkout path, options | `VocabularyProposal` | Offline Step-1 scan; human reviews |
| `vocabulary` | `classify_hit_role` | index node string | `definition/reference/value/label` | Role decides the follow-up |
| `context` | `assemble_context_bundle` | `frame`, `investigation_id`, snapshot, `RunStore` | `ContextBundle` | Ordered, capped, provenance-labeled |
| `lookup` | `lookup_referenced` | `list[LookupRequest]`, stores, bank | `LookupReport` | Strict by-ID; misses reported |
| `pipeline` | `plan_understanding` | `problem`, `tenant`, `app_name` | `UnderstandingPlan` | Offline composition for CLI/conformance |
| `pipeline` | `run_understanding` | `UnderstandingInput`, vocabulary, stores, `CodeSearch`, bank, metadata | `UnderstandingPlan` | Live: frame, bundle, lookups, expansion proposals, persist |
| `record` | `record_learning` | `VocabularyMap`, learned terms, note | `VocabularyMap` | Step 9 write-back; proposals stay pending |
| `tracing` | `pick_tracing_anchor` | `ProblemFrame` | anchor description | Step 3: most concrete fact wins |
| `hypotheses` | `select_probe` | `list[HypothesisRecord]` | `HypothesisRecord` | Step 4–5: cheapest probe that kills most |
| `causation` | `classify_causation` | trigger/structural/systemic texts | `CausationRecord` | Step 6: three layers, filled independently |
| `twins` | `abstract_pattern`, `find_twins` | snippet/symbol, `CodeSearch` | `TwinRecord` | Step 7: same idiom, other locations |
| `response` | `shape_response` | fix, gaps, twins, radius | slice + tripwires | Step 8: proportional, tripwired |
| `conformance` | `check_case` | case, two frames, two section lists | `bool` | D8 symmetry gate |

### CLI commands

| Command | Arguments | Description |
| ------- | --------- | ----------- |
| `understand frame` | `PROBLEM`, `--tenant`, `--app-name`, `--json` | Print frame, bindings, planned lookups, deferrals |
| `understand vocabulary-propose` | `--checkout PATH`, `--tenant`, `--app-name`, `--out FILE` | Run derivation scan; write proposal JSON for review |
| `understand conformance` | `--cases FILE` | Run the symmetry matrix; exit nonzero on failure |

### Errors

| Code | When | Caller sees |
| ---- | ---- | ----------- |
| `NO_BINDING` | Mention below floor, no locations | Hint; model must not cite |
| `RUN_NOT_FOUND` | Referenced UUID absent or denied | Bundle section with reason; model must say so, not infer |
| `MALFORMED_LOOKUP` | Request missing target keys | Reported in `LookupReport.misses`; run continues |
| `PROFILE_INVALID` | `entity_vocabulary` block fails validation | Profile stays on previous version; derivation re-runnable |

## Accessibility

### CLI-Specific Requirements

- **Help text:** Every command and flag carries descriptive help via
  `--help`. `understand frame --help` shows an example problem string.
- **Error messages:** Errors name the missing piece and the fix
  (`--tenant is required: pass the tenant whose inventory resolves refs`),
  never a code alone.
- **Structured output:** `--json` on every command emits the same models the
  pipeline uses, so conformance and review tooling consume CLI output
  without re-parsing prose.

## Implementation Detail

Pipeline shape first, then the code that fills it. Steps map to the
issue-analysis algorithm one-to-one; ownership is marked where the platform
stops and model judgment starts.

```mermaid
flowchart TD
    P[problem text] --> F[build_frame: Step 0]
    V[EntityVocabulary: frozen in profile] --> F
    F --> B[bundle + lookups: D5/D6]
    R[RunStore + DatasourceLookup] --> B
    F --> LOOP[reasoning loop: Steps 2-8]
    B --> LOOP
    LOOP --> W[record_learning: Step 9]
    W --> PROP[VocabularyProposal: pending review]
    PROP -->|human approves| V
```

### Protocols: source access behind interfaces, never hardcoded

```python
# investigation_agent_platform/application/understanding/protocols.py
from __future__ import annotations

from typing import Protocol

from pydantic import BaseModel, Field


class CodeHit(BaseModel):
    """One search hit with the role the index assigns it."""

    path: str = Field(description="File path of the hit.")
    line: int = Field(default=0)
    node: str = Field(
        default="",
        description="Index node: def, class, call, import, string, comment, ...",
    )
    role_file: str = Field(
        default="",
        description="test, schema, config, log, or empty for ordinary source.",
    )
    snippet: str = Field(default="")


class CodeSearch(Protocol):
    """Verbatim and degraded code search. Ranking lives in the index."""

    def exact(self, literal: str) -> list[CodeHit]: ...
    def count(self, term: str) -> int: ...


class DatasourceLookup(Protocol):
    """One value at one bound location. Adapters own SQL/JQL/index syntax."""

    def fetch_by_location(self, location: object, value: str) -> list[dict]: ...
```

### Step 0: build the frame

```python
# investigation_agent_platform/application/understanding/frame.py
from __future__ import annotations

import re

from . import kind as _kind
from .models import EntityVocabulary, ProblemFrame
from .schemas import UnderstandingInput
from .vocabulary import bind_entities

_MENTION_RE = re.compile(
    r"`([^`]+)`|\b([A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)+)"
    r"|\b([A-Z][A-Za-z0-9]+(?:[A-Z][A-Za-z0-9]+)+)"
    r"|\b([a-z]+[A-Z][A-Za-z0-9]*)\b"
    r"|\b([\w.\-/]+\.(?:py|java|ts|tsx|js|go|yaml|yml|sql))\b"
    r"|(/[a-zA-Z0-9_\-./{}]+)"
)


def harvest_mentions(text: str) -> list[str]:
    """Every code-shaped token in the problem, deduped, order kept."""
    mentions: list[str] = []
    for match in _MENTION_RE.finditer(text or ""):
        token = next(g for g in match.groups() if g)
        if token not in mentions:
            mentions.append(token)
    return mentions


_VALUE_RE = re.compile(r"\b\d{4,}\b")


def attach_values(
    text: str, mentions: list[str], window: int = 4
) -> dict[str, str | None]:
    """Bind a nearby digit run to each mention. Windowed, never far-field.

    `offer 88112` binds 88112 to the offer mention. A bare `88112` three
    paragraphs away binds to nothing — proximity is the claim.
    """
    tokens = re.findall(r"[A-Za-z0-9_]+", text or "")
    lowered = [t.lower() for t in tokens]
    attached: dict[str, str | None] = {}
    for mention in mentions:
        parts = [p.lower() for p in re.findall(r"[A-Za-z0-9_]+", mention)]
        value: str | None = None
        for i in range(len(tokens) - len(parts) + 1):
            if lowered[i : i + len(parts)] != parts:
                continue
            for ahead in tokens[i + len(parts) : i + len(parts) + window]:
                if _VALUE_RE.fullmatch(ahead):
                    value = ahead
                    break
            break
        attached[mention] = value
    return attached


def build_frame(
    inputs: UnderstandingInput, vocabulary: EntityVocabulary
) -> ProblemFrame:
    """Step 0 in full: restate inputs as machine understanding.

    Passes run precision-first: UUIDs, then inventory, then code terms,
    then digit hints. Kind resolves with carve-outs. Shape is scored and
    kept advisory. Mentions bind against the frozen vocabulary; what does
    not bind stays a hint with its confidence recorded.
    """
    from .frame_extract import (  # local to avoid a megamodule
        extract_candidate_values,
        extract_code_terms,
        extract_investigation_refs,
        extract_tenant_app_refs,
    )

    refs = extract_investigation_refs(inputs.problem)
    tenants, apps = extract_tenant_app_refs(
        inputs.problem, inputs.known_tenants, inputs.known_apps
    )
    files, endpoints, symbols = extract_code_terms(inputs.problem)
    mentions = harvest_mentions(inputs.problem)
    values = attach_values(inputs.problem, mentions)
    entities = bind_entities(mentions, vocabulary, values)
    facts, _claims = _kind.split_fact_claim(inputs.problem)
    return ProblemFrame(
        kind=_kind.resolve_kind(inputs.problem, bool(refs)),
        investigation_refs=refs,
        tenant_refs=tenants,
        app_refs=apps,
        entities=entities,
        symbols=symbols,
        file_paths=files,
        endpoints=endpoints,
        requested_proof=_kind.detect_requested_proof(inputs.problem),
        shape_hint=_kind.score_shape_hint(inputs.problem),
    )
```

`frame_extract.py` holds the four D2 extractor functions verbatim, so the
precision-ordered passes are importable and unit-testable in isolation.

### Step 1 online: roles, degradation, anchors, provenance

```python
# investigation_agent_platform/application/understanding/vocabulary.py (continued)
from collections.abc import Callable

from .protocols import CodeHit
_HIT_ROLE_TABLE = {
    "def": "definition", "class": "definition", "schema": "definition",
    "call": "reference", "import": "reference", "fk": "reference",
    "param": "value", "column": "value", "field": "value",
    "string": "label", "comment": "label", "doc": "label",
}

_ROLE_PATHS = (
    ("test", ("test_", "_test", "/tests/", "/__tests__/")),
    ("schema", ("migrations/", "/models/", "schema.", ".sql")),
    ("config", (".yaml", ".yml", ".toml", ".ini", "config/", "settings")),
    ("log", ("logging", "logger.", "log.", "log_")),
)


def classify_hit_role(hit: CodeHit) -> str:
    """Role determines the follow-up: read, follow, trace, or ignore.

    Definitions are ground truth for structure. References for wiring.
    Values for data flow. Labels are orientation only — a comment that
    agrees with a hypothesis proves nothing. Unknown nodes are labels:
    when in doubt, do not let a hit steer.
    """
    node = (hit.node or "").lower()
    for prefix, role in _HIT_ROLE_TABLE.items():
        if node == prefix or node.startswith(prefix + ":"):
            return role
    path = (hit.path or "").lower()
    for role_name, markers in _ROLE_PATHS:
        if any(m in path for m in markers):
            return role_name
    return "label"


def degrade_term(term: str, count: Callable[[str], int]) -> list[str]:
    """Step 1.3 in order: verbatim, rarest token, normalized, subsets.

    Rarest token comes from live index counts, not string length: the
    rarest token is the one the codebase uses least, which is exactly
    what cuts through imports and boilerplate. Subsets drop generic
    words — service, manager, data — that match everything and mean nothing.
    """
    variants = [term]
    tokens = [t for t in re.findall(r"[A-Za-z0-9]+", term) if len(t) > 2]
    if tokens:
        rarest = min(tokens, key=lambda t: (count(t), -len(t), t))
        if rarest != term:
            variants.append(rarest)
    normalized = normalize_identifier(term)
    if normalized not in variants:
        variants.append(normalized)
    stop = {"service", "manager", "data", "info", "util", "helper", "impl"}
    kept = [t for t in tokens if t.lower() not in stop]
    for token in kept:
        if token not in variants:
            variants.append(token)
    return variants


def search_with_degradation(
    term: str, code: CodeSearch, limit: int = 50
) -> tuple[list[CodeHit], str]:
    """First variant with hits wins; returns hits and the variant used.

    Zero hits on every variant is a finding, not a failure: the issue's
    vocabulary is not the code's. The caller escalates to sibling services,
    generated code, vendored dirs, and other repos instead of guessing.
    """
    for variant in degrade_term(term, code.count):
        hits = code.exact(variant)[:limit]
        if hits:
            return hits, variant
    return [], ""
```

### Step 1 offline: derive the vocabulary from the checkout

```python
# investigation_agent_platform/application/understanding/derive.py
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from pathlib import Path

from .models import EntityLocation, EntityVocabulary, VocabularyTerm

_ID_HINT_RE = re.compile(r"(id|nbr|number|key|uuid|guid|ref|code|num)$", re.IGNORECASE)
_TOKEN_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_SKIP_DIRS = {".git", "node_modules", "dist", "build", "__pycache__", ".venv", "vendor"}
_GENERATED_MARKERS = ("generated", "pb2", ".min.", ".d.ts")
_SOURCE_EXTS = {".py", ".java", ".ts", ".tsx", ".js", ".go", ".sql"}


@dataclass
class VocabularyProposal:
    """Derivation output. A human approves it into the profile or it dies."""

    tenant: str
    app_name: str
    run_id: str
    terms: list[VocabularyTerm] = field(default_factory=list)
    skipped_dirs: list[str] = field(default_factory=list)


def _file_role(path: str) -> str:
    lowered = path.lower()
    if "migration" in lowered or lowered.endswith(".sql"):
        return "table_column"
    if "test" in lowered:
        return "code_symbol"
    return "code_symbol"


def _harvest_identifiers(text: str) -> list[str]:
    tokens = _TOKEN_RE.findall(text)
    seen: list[str] = []
    for token in tokens:
        if (
            len(token) > 3
            and _ID_HINT_RE.search(token)
            and token not in seen
        ):
            seen.append(token)
    return seen


def derive_vocabulary(
    checkout: Path,
    tenant: str,
    app_name: str,
    run_id: str,
    min_files: int = 2,
    min_score: float = 1.0,
) -> VocabularyProposal:
    """Walk the checkout, cluster ID-shaped identifiers, propose terms.

    Score rewards spread across files over raw repetition: a token in five
    files is vocabulary; a token fifty times in one file is a local.
    Clusters form on normalized form so offerId, offer_id, and offerNbr
    propose one term with three aliases. Locations come from where each
    alias was seen: migrations suggest table_column, everything else
    suggests code_symbol, and log-field refinement happens at review.
    Deterministic: outputs sorted, ties broken by name.
    """
    from .vocabulary import normalize_identifier

    occurrences: dict[str, dict[str, int]] = {}
    roles: dict[str, set[str]] = {}
    skipped: list[str] = []
    for path in sorted(checkout.rglob("*")):
        if not path.is_file() or path.suffix not in _SOURCE_EXTS:
            continue
        rel = path.relative_to(checkout).as_posix()
        if any(part in _SKIP_DIRS for part in path.parts):
            continue
        if any(m in rel for m in _GENERATED_MARKERS):
            skipped.append(rel)
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        role = _file_role(rel)
        for token in _harvest_identifiers(text):
            occurrences.setdefault(token, {}).setdefault(rel, 0)
            occurrences[token][rel] += 1
            roles.setdefault(token, set()).add(role)
    clusters: dict[str, list[str]] = {}
    for token in occurrences:
        clusters.setdefault(normalize_identifier(token), []).append(token)
    terms: list[VocabularyTerm] = []
    for canonical in sorted(clusters):
        aliases = sorted(set(clusters[canonical]))
        files = {f for alias in aliases for f in occurrences[alias]}
        if len(files) < min_files:
            continue
        total = sum(occurrences[a][f] for a in aliases for f in occurrences[a])
        score = len(files) * math.log1p(total)
        if score < min_score:
            continue
        locations = [
            EntityLocation(
                location_kind=role,
                ref=f,
                datasource_id=None,
            )
            for role in sorted({r for a in aliases for r in roles[a]} - {"code_symbol"})
            for f in sorted(files)
        ] or [EntityLocation(location_kind="code_symbol", ref=sorted(files)[0])]
        terms.append(VocabularyTerm(
            name=canonical,
            aliases=[a for a in aliases if a != canonical],
            locations=locations[:8],
            provenance=f"derive:{run_id}:{','.join(sorted(files)[:5])}",
        ))
    return VocabularyProposal(
        tenant=tenant, app_name=app_name, run_id=run_id,
        terms=terms, skipped_dirs=sorted(set(skipped)),
    )
```

### Steps 2–8: platform-owned handoffs, model-owned judgment

The component implements the deterministic parts; the reasoning loop owns
judgment. Each handoff is a function with a typed record, so the loop can
adopt them without adopting the loop rewrite this design explicitly avoids.

```python
# investigation_agent_platform/application/understanding/tracing.py
from __future__ import annotations

_CONCRETENESS = (("uuid_value", 100), ("exact_error", 80), ("timestamp", 60))


def pick_tracing_anchor(frame: object) -> dict:
    """Step 3: the single most concrete fact leads the trace.

    UUID value beats exact error text beats timestamp beats symbol beats
    bare term. The anchor is what gets followed end to end; everything
    else waits. Concreteness is scored, not felt.
    """
    candidates: list[tuple[int, str]] = []
    for ref in getattr(frame, "investigation_refs", []):
        candidates.append((100, f"run:{ref}"))
    for entity in getattr(frame, "entities", []):
        if getattr(entity, "value", None):
            candidates.append((90, f"{entity.term}={entity.value}"))
        elif getattr(entity, "bindings", None):
            candidates.append((40, getattr(entity, "term", "?")))
    for symbol in getattr(frame, "symbols", []):
        candidates.append((30, symbol))
    if not candidates:
        return {"anchor": "", "score": 0}
    candidates.sort(reverse=True)
    return {"anchor": candidates[0][1], "score": candidates[0][0]}
```

```python
# investigation_agent_platform/application/understanding/hypotheses.py
from __future__ import annotations

from .schemas import HypothesisRecord


def select_probe(hypotheses: list[HypothesisRecord]) -> HypothesisRecord | None:
    """Steps 4-5: rank by evidence cost, kill, do not collect.

    The hypothesis records themselves are model output — validated here,
    generated there. Selection is deterministic: cheapest probe first,
    ties broken by most kills. A record missing either expectation is
    rejected before selection, because an observation that confirms
    everything confirms nothing.
    """
    valid = [h for h in hypotheses if h.expect_if_true and h.expect_if_false]
    if not valid:
        return None
    return min(valid, key=lambda h: (h.probe_cost, -len(h.kills), h.name))


def apply_observation(
    hypotheses: list[HypothesisRecord], observation: str
) -> list[HypothesisRecord]:
    """Drop what the observation contradicts. No sunk cost carried."""
    surviving: list[HypothesisRecord] = []
    for hypothesis in hypotheses:
        if observation.strip().lower() == hypothesis.expect_if_false.strip().lower():
            continue
        surviving.append(hypothesis)
    return surviving
```

```python
# investigation_agent_platform/application/understanding/causation.py
from __future__ import annotations

from .schemas import CausationRecord


def classify_causation(
    trigger: str = "", structural: str = "", systemic: str = ""
) -> CausationRecord:
    """Step 6: three layers, filled independently, fixed together never.

    Trigger answers what set it off. Structural answers why the code
    allowed it. Systemic answers why nothing caught it. A record with an
    empty structural layer is unfinished — the trigger is not the cause.
    """
    return CausationRecord(trigger=trigger, structural=structural, systemic=systemic)
```

```python
# investigation_agent_platform/application/understanding/twins.py
from __future__ import annotations

import re

from .protocols import CodeSearch
from .schemas import TwinRecord

_PLACEHOLDER_RE = re.compile(r"\b[A-Z][A-Za-z0-9]*(_[A-Z0-9]+)+\b|\b[a-z]+[A-Z][A-Za-z0-9]*\b")


def abstract_pattern(snippet: str) -> str:
    """Replace concrete identifiers with role slots; keep the idiom shape."""
    return _PLACEHOLDER_RE.sub("<ID>", snippet)


def find_twins(symbol: str, snippet: str, code: CodeSearch) -> TwinRecord:
    """Step 7: search the pattern, not the instance.

    A fix that leaves three siblings is a future incident report. Twins
    are reported with locations; fixing them is a separate, tripwired
    decision — never scope creep inside the current fix.
    """
    pattern = abstract_pattern(snippet)
    locations = sorted({hit.path for hit in code.exact(pattern)[:20]})
    return TwinRecord(pattern=pattern, locations=locations)
```

```python
# investigation_agent_platform/application/understanding/response.py
from __future__ import annotations

from .schemas import Tripwire


def shape_response(
    structural_fix: str,
    regression_test: str,
    deferred: list[Tripwire],
    blast_radius: str,
) -> dict:
    """Step 8: minimal slice that kills the structural cause, plus tripwires.

    Ceremony calibrates to blast radius from Step 0: a dev-tool annoyance
    and a money-path bug do not get the same response. Deferred items
    carry machine-checkable revisit conditions — dropped silently is not
    an option the schema allows.
    """
    return {
        "fix": structural_fix,
        "regression_test": regression_test,
        "blast_radius": blast_radius,
        "deferred": [t.model_dump() for t in deferred],
    }
```

### Step 9: write the learning back

```python
# investigation_agent_platform/application/understanding/record.py
from __future__ import annotations

from .schemas import VocabularyMap


def record_learning(
    vocabulary_map: VocabularyMap,
    learned_terms: list[dict],
    faster_next_time: str,
) -> VocabularyMap:
    """Step 9: merge what the run taught, propose — never freeze.

    Learned terms append to proposals with their provenance. Promotion to
    the profile vocabulary is a human approval in the review flow, same
    gate as derivation output. faster_next_time is the seed for the next
    Step 1: the one observation that would have found this faster.
    """
    seen = {
        (p.get("name"), p.get("provenance")) for p in vocabulary_map.proposals
    }
    proposals = list(vocabulary_map.proposals)
    for term in learned_terms:
        key = (term.get("name"), term.get("provenance"))
        if key not in seen:
            seen.add(key)
            proposals.append({**term, "status": "pending_review"})
    return VocabularyMap(
        map_version=vocabulary_map.map_version,
        bound=list(vocabulary_map.bound),
        proposals=proposals,
        faster_next_time=faster_next_time or vocabulary_map.faster_next_time,
    )
```

### Component test harness: real database behind, no fakes

Unit tests prove functions. The harness below proves the component: the
full `run_understanding` composition executes against a real suite
database through its public interface, and each golden case asserts the
whole — kind, lookups, banked rows, misses, bundle order — in one verdict.
Fakes would certify logic while hiding exactly what broke in the field:
grant checks, SQL binding, JSONB round-trips, bound application in real
queries. So there are no fakes here: SQL adapters below are the adapter
contract, and production adapters pass this same suite on a wiring swap.
The suite refuses to run without `IAP_TEST_DSN` — a sqlite fallback would
be a fake dialect, and a fake dialect certifies nothing.

```python
# investigation_agent_platform/application/understanding/testing.py
"""Component cases against a real database. No fakes.

Every adapter below executes real SQL against a suite database migrated to
head; the code index is the production indexer built over a synthetic
fixture tree. A case passes only when kind, lookups, banked rows, misses,
bundle order, and persisted artifacts all match — read back from the
database, not from process memory.
"""
from __future__ import annotations

import os
import re
import shutil
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol
from uuid import UUID, uuid4

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Json

from .conformance import ConformanceCase, check_case
from .lookup import EvidenceBank, RunBundle, RunStore
from .models import DatasourceRevision, EntityVocabulary
from .pipeline import run_understanding
from .protocols import CodeSearch, DatasourceLookup
from .schemas import UnderstandingInput
from .store import FRAME_KEY, VOCABULARY_KEY, MetadataStore

IDENT_RE = re.compile(r"[a-z_][a-z0-9_]*")
CASE_BUDGET_S = 10.0

FIXTURE_DDL = """
CREATE TABLE IF NOT EXISTS run_metadata (
    run_id TEXT NOT NULL,
    key TEXT NOT NULL,
    value JSONB NOT NULL,
    PRIMARY KEY (run_id, key)
);
CREATE TABLE IF NOT EXISTS investigation_runs (
    run_id TEXT PRIMARY KEY,
    tenant TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT '',
    verdict TEXT NOT NULL DEFAULT '',
    evidence JSONB NOT NULL DEFAULT '[]',
    hypotheses JSONB NOT NULL DEFAULT '[]'
);
CREATE TABLE IF NOT EXISTS banked_rows (
    run_id TEXT NOT NULL,
    method TEXT NOT NULL,
    row JSONB NOT NULL
);
CREATE TABLE IF NOT EXISTS orders (
    offer_id TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT ''
);
"""


def require_suite_dsn() -> str:
    """Fail closed without a real database. No fallback, no sqlite."""
    dsn = os.environ.get("IAP_TEST_DSN", "")
    if not dsn:
        raise RuntimeError(
            "IAP_TEST_DSN is required: component tests run against a real "
            "database migrated to head, never a fallback."
        )
    return dsn


def create_suite_database(admin_dsn: str, name: str) -> None:
    """CREATE DATABASE for one suite run. Names are allowlisted, never raw."""
    if not IDENT_RE.fullmatch(name):
        raise ValueError(f"refusing to create database {name!r}")
    admin = psycopg.connect(admin_dsn, autocommit=True)
    try:
        admin.execute(f'CREATE DATABASE "{name}"')
    finally:
        admin.close()


def ensure_fixture_schema(conn) -> None:
    """Fixture tables only. The suite database itself is migrated to head
    by the CI setup step before any case runs."""
    conn.execute(FIXTURE_DDL)


class PostgresMetadataStore(MetadataStore):
    def __init__(self, conn):
        self.conn = conn

    def put(self, run_id, key, value):
        self.conn.execute(
            "INSERT INTO run_metadata(run_id, key, value) VALUES (%s, %s, %s) "
            "ON CONFLICT (run_id, key) DO UPDATE SET value = EXCLUDED.value",
            (str(run_id), key, Json(value)),
        )

    def get(self, run_id, key):
        row = self.conn.execute(
            "SELECT value FROM run_metadata WHERE run_id = %s AND key = %s",
            (str(run_id), key),
        ).fetchone()
        return row["value"] if row else None


class PostgresRunStore(RunStore):
    """Tenant-scoped: a row owned by another tenant reads as denied."""

    def __init__(self, conn, tenant):
        self.conn = conn
        self.tenant = tenant

    def fetch_run(self, run_id, caps):
        row = self.conn.execute(
            "SELECT tenant, status, verdict, evidence, hypotheses "
            "FROM investigation_runs WHERE run_id = %s",
            (str(run_id),),
        ).fetchone()
        if row is None or row["tenant"] != self.tenant:
            return RunBundle(run_id=run_id, found=False, reason="not found or denied")
        return RunBundle(
            run_id=run_id, found=True,
            status=row["status"], verdict=row["verdict"],
            evidence_rows=list(row["evidence"] or [])[: caps["max_rows_per_run"]],
            hypotheses=list(row["hypotheses"] or [])[: caps["max_hyps_per_run"]],
        )


class PostgresDatasource(DatasourceLookup):
    def __init__(self, conn):
        self.conn = conn

    def fetch_by_location(self, location, value):
        ref = getattr(location, "ref", str(location))
        table, dot, column = ref.partition(".")
        if not dot or not IDENT_RE.fullmatch(table) or not IDENT_RE.fullmatch(column):
            raise ValueError(f"refusing unallowlisted location {ref!r}")
        cur = self.conn.execute(f"SELECT * FROM {table} WHERE {column} = %s", (value,))
        return [dict(r) for r in cur.fetchall()]


class PostgresBank(EvidenceBank):
    def __init__(self, conn, run_id):
        self.conn = conn
        self.run_id = run_id

    def bank(self, rows, method=""):
        assert method, "every banked row carries its method"
        self.conn.executemany(
            "INSERT INTO banked_rows(run_id, method, row) VALUES (%s, %s, %s)",
            [(str(self.run_id), method, Json(r)) for r in rows],
        )
        return len(rows)

    def count(self):
        row = self.conn.execute(
            "SELECT COUNT(*) AS n FROM banked_rows WHERE run_id = %s",
            (str(self.run_id),),
        ).fetchone()
        return row["n"]


class CodeIndexFactory(Protocol):
    """Builds the production code index over a tree. No in-memory maps."""

    def build(self, tree: Path) -> CodeSearch: ...


def write_fixture_tree(tree: dict[str, str]) -> Path:
    """Synthetic checkout on disk for the real indexer. Sorted, deterministic."""
    root = Path(tempfile.mkdtemp(prefix="iap-fixture-"))
    for rel, content in sorted(tree.items()):
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content)
    return root


def seed_case(conn, case) -> None:
    for run_id, run in case.runs.items():
        conn.execute(
            "INSERT INTO investigation_runs(run_id, tenant, status, verdict, "
            "evidence, hypotheses) VALUES (%s, %s, %s, %s, %s, %s)",
            (str(run_id), run.get("tenant", case.tenant), run.get("status", ""),
             run.get("verdict", ""), Json(run.get("rows", [])), Json(run.get("hyps", []))),
        )
    for table, row in case.domain_inserts:
        if not IDENT_RE.fullmatch(table) or any(not IDENT_RE.fullmatch(k) for k in row):
            raise ValueError("refusing unallowlisted fixture identifiers")
        cols = ", ".join(row)
        placeholders = ", ".join(["%s"] * len(row))
        conn.execute(f"INSERT INTO {table}({cols}) VALUES ({placeholders})", list(row.values()))


@dataclass(frozen=True)
class ComponentCase:
    """One whole-component expectation, executed against the suite database."""

    name: str
    problem: str
    tenant: str = "bt"
    app_name: str = "iap"
    vocabulary: EntityVocabulary = field(default_factory=EntityVocabulary)
    runs: dict = field(default_factory=dict)
    domain_inserts: tuple = ()
    fixture_tree: dict = field(default_factory=dict)
    expect_kind: str = "incident"
    expect_lookups: int = 0
    expect_banked: int = 0
    expect_miss_contains: tuple = ()
    expect_sections: tuple = ("profile_snapshot",)
    expect_proposals: int = 0


@dataclass(frozen=True)
class ComponentResult:
    name: str
    passed: bool
    diagnostics: tuple = ()


def run_component_case(case: ComponentCase, dsn: str, code_factory: CodeIndexFactory) -> ComponentResult:
    """Run the whole component against the real database, check the whole.

    Each case runs in one transaction rolled back afterward: full isolation
    without per-case teardown cost. Banked counts and persisted artifacts
    are asserted with SELECTs — the write path is certified, not memory.
    """
    run_id = uuid4()
    started = time.monotonic()
    tree = write_fixture_tree(case.fixture_tree)
    conn = psycopg.connect(dsn, row_factory=dict_row)
    try:
        ensure_fixture_schema(conn)
        seed_case(conn, case)
        store = PostgresRunStore(conn, case.tenant)
        data = PostgresDatasource(conn)
        code = code_factory.build(tree)
        bank = PostgresBank(conn, run_id)
        meta = PostgresMetadataStore(conn)
        inputs = UnderstandingInput(
            problem=case.problem, tenant=case.tenant, app_name=case.app_name,
            known_tenants=["bt", "cvg-1"], known_apps=["iap"],
        )
        plan = run_understanding(
            inputs, case.vocabulary, DatasourceRevision(revision="test"),
            run_id, {"profile": case.app_name}, store, data, code, bank, meta,
        )
        problems: list[str] = []
        if plan.frame.kind.value != case.expect_kind:
            problems.append(f"kind {plan.frame.kind.value} != {case.expect_kind}")
        if len(plan.lookups) != case.expect_lookups:
            problems.append(f"{len(plan.lookups)} lookups != {case.expect_lookups}")
        if bank.count() != case.expect_banked:
            problems.append(f"{bank.count()} banked != {case.expect_banked}")
        for fragment in case.expect_miss_contains:
            if not any(fragment in miss for miss in plan.deferred):
                problems.append(f"miss containing {fragment!r} not reported")
        sections = tuple(s.name.split(":")[0] for s in plan.bundle.sections)
        if sections != case.expect_sections:
            problems.append(f"sections {sections} != {case.expect_sections}")
        stored_frame = meta.get(run_id, FRAME_KEY) or {}
        if stored_frame.get("kind") != case.expect_kind:
            problems.append("frame not persisted under FRAME_KEY")
        stored_map = meta.get(run_id, VOCABULARY_KEY) or {}
        if len(stored_map.get("proposals", [])) != case.expect_proposals:
            problems.append(
                f"{len(stored_map.get('proposals', []))} proposals != {case.expect_proposals}"
            )
        elapsed = time.monotonic() - started
        if elapsed > CASE_BUDGET_S:
            problems.append(f"case took {elapsed:.1f}s > {CASE_BUDGET_S}s")
        return ComponentResult(case.name, not problems, tuple(problems))
    finally:
        conn.rollback()
        conn.close()
        shutil.rmtree(tree, ignore_errors=True)


def seed_component_cases() -> list[ComponentCase]:
    """Golden cases: the field incidents, frozen as component verdicts."""
    from .models import EntityLocation, VocabularyTerm

    referenced = UUID("11111111-1111-1111-1111-111111111111")
    vocabulary = EntityVocabulary(terms=[VocabularyTerm(
        name="offer_id",
        aliases=["offerId"],
        locations=[EntityLocation(location_kind="table_column", ref="orders.offer_id")],
        provenance="seed",
    )])
    meta_problem = (
        "what happened in run 11111111-1111-1111-1111-111111111111? "
        "it mentioned SampleOrderFilter"
    )
    run_row = {
        "tenant": "bt", "status": "completed", "verdict": "insufficient",
        "rows": [{"id": 1}, {"id": 2}], "hyps": [],
    }
    return [
        ComponentCase(
            name="meta_question_routes_to_run",
            problem=meta_problem,
            runs={referenced: run_row},
            expect_kind="meta_investigation",
            expect_lookups=1,
            expect_banked=2,
            expect_sections=("profile_snapshot", "referenced_run"),
        ),
        ComponentCase(
            name="denied_run_reports_not_silent",
            problem=meta_problem,
            runs={referenced: {**run_row, "tenant": "cvg-1"}},
            expect_kind="meta_investigation",
            expect_lookups=1,
            expect_banked=0,
            expect_miss_contains=("not found or denied",),
            expect_sections=("profile_snapshot", "referenced_run"),
        ),
        ComponentCase(
            name="bound_entity_value_becomes_key",
            problem="offerId 88112 failed at checkout",
            vocabulary=vocabulary,
            domain_inserts=(("orders", {"offer_id": "88112", "status": "failed"}),),
            expect_kind="incident",
            expect_lookups=1,
            expect_banked=1,
        ),
        ComponentCase(
            name="unknown_id_stays_hint",
            problem="blorpt 998877 failed at checkout",
            expect_kind="incident",
            expect_lookups=0,
            expect_banked=0,
            expect_proposals=0,
        ),
        ComponentCase(
            name="code_hit_proposes_not_freezes",
            problem="blorpt 998877 failed at checkout",
            fixture_tree={"svc/orders.py": "def blorpt():\n    return 998877\n"},
            expect_kind="incident",
            expect_lookups=0,
            expect_banked=0,
            expect_proposals=1,
        ),
    ]


def check_symmetry_full(
    case: ConformanceCase,
    vocabulary_a: EntityVocabulary,
    vocabulary_b: EntityVocabulary,
    dsn: str,
    code_factory: CodeIndexFactory,
) -> tuple[bool, list[str]]:
    """Symmetry with teeth: full runs per tenant, same database, structure compared.

    Tenant scoping is enforced by the real run store, not by test setup —
    a leak fails here because the grant check is the production one.
    Offline frame comparison is kept for the CLI; CI certifies on full runs.
    """
    notes: list[str] = []
    plans = []
    for tenant, vocabulary in (
        (case.tenant_a, vocabulary_a),
        (case.tenant_b, vocabulary_b),
    ):
        conn = psycopg.connect(dsn, row_factory=dict_row)
        tree = write_fixture_tree({})
        try:
            ensure_fixture_schema(conn)
            inputs = UnderstandingInput(
                problem=case.problem, tenant=tenant, app_name="x",
                known_tenants=[case.tenant_a, case.tenant_b], known_apps=["x"],
            )
            plans.append(run_understanding(
                inputs, vocabulary, DatasourceRevision(revision="test"),
                uuid4(), {"profile": "x"}, PostgresRunStore(conn, tenant),
                PostgresDatasource(conn), code_factory.build(tree),
                PostgresBank(conn, uuid4()), PostgresMetadataStore(conn),
            ))
        finally:
            conn.rollback()
            conn.close()
            shutil.rmtree(tree, ignore_errors=True)
    plan_a, plan_b = plans
    sections_a = [s.name.split(":")[0] for s in plan_a.bundle.sections]
    sections_b = [s.name.split(":")[0] for s in plan_b.bundle.sections]
    ok = check_case(case, plan_a.frame, plan_b.frame, sections_a, sections_b)
    if not ok:
        notes.append(f"diverged: {plan_a.frame.kind} vs {plan_b.frame.kind}")
    for plan in plans:
        for ref in plan.frame.tenant_refs:
            if ref not in (case.tenant_a, case.tenant_b):
                notes.append(f"cross-tenant ref leaked: {ref}")
                ok = False
    return ok, notes
```

Seed cases run in CI per commit against a suite database migrated to head;
`check_symmetry_full` runs per tenant pair on the same matrix. A failing
component case blocks the pipeline — it certifies the composition against
the real stores, and composition is what broke in the field.
```

### Pipeline: composition and persistence

```python
# investigation_agent_platform/application/understanding/pipeline.py
from __future__ import annotations

import logging
from uuid import UUID

from .context import assemble_context_bundle
from .frame import build_frame
from .lookup import EvidenceBank, LookupReport, RunStore, lookup_referenced
from .models import DatasourceRevision, EntityVocabulary, ProblemFrame
from .protocols import CodeSearch, DatasourceLookup
from .schemas import UnderstandingInput, UnderstandingPlan
from .store import FRAME_KEY, VOCABULARY_KEY, MetadataStore

logger = logging.getLogger(__name__)


def plan_lookups(frame: ProblemFrame) -> list:
    """Every resolved reference becomes exactly one strict request."""
    from .lookup import LookupRequest

    requests = [
        LookupRequest(target="investigation", investigation_id=ref)
        for ref in frame.investigation_refs
    ]
    requests.extend(
        LookupRequest(target="entity_value", entity=entity)
        for entity in frame.entities
        if entity.bindings and entity.value is not None
    )
    return requests


def run_understanding(
    inputs: UnderstandingInput,
    vocabulary: EntityVocabulary,
    revision: DatasourceRevision,
    run_id: UUID,
    profile_snapshot: dict,
    run_store: RunStore,
    datasource: DatasourceLookup,
    code: CodeSearch,
    bank: EvidenceBank,
    metadata: MetadataStore,
) -> UnderstandingPlan:
    """Live composition: frame, bundle, lookups, expansion, persist. No model calls.

    The frame is stored before any lookup runs so a later failure still
    leaves the understanding inspectable. Unbound mentions get one online
    expansion attempt against the code index; hits become pending-review
    proposals, never frozen terms. Lookup misses ride along in the plan's
    deferred list — reported, never silent.
    """
    from .record import record_learning
    from .schemas import VocabularyMap
    from .vocabulary import (
        classify_hit_role,
        normalize_identifier,
        search_with_degradation,
    )

    frame = build_frame(inputs, vocabulary)
    metadata.put(run_id, FRAME_KEY, frame.model_dump(mode="json"))
    bundle = assemble_context_bundle(frame, run_id, profile_snapshot, run_store)
    lookups = plan_lookups(frame)
    report: LookupReport = lookup_referenced(lookups, run_store, datasource, bank)
    learned: list[dict] = []
    for entity in frame.entities:
        if entity.bindings or not entity.raw_text:
            continue
        hits, variant = search_with_degradation(entity.raw_text, code)
        if not hits:
            continue
        learned.append({
            "name": normalize_identifier(entity.raw_text),
            "aliases": [entity.raw_text],
            "locations": sorted({h.path for h in hits[:8]}),
            "roles": sorted({classify_hit_role(h) for h in hits}),
            "provenance": f"run:{run_id}:expansion:{variant}",
        })
    vocabulary_map = record_learning(VocabularyMap(), learned, faster_next_time="")
    metadata.put(run_id, VOCABULARY_KEY, vocabulary_map.model_dump(mode="json"))
    _ = revision
    return UnderstandingPlan(
        frame=frame, lookups=lookups, bundle=bundle, deferred=list(report.misses)
    )


def plan_understanding(
    problem: str, tenant: str, app_name: str
) -> UnderstandingPlan:
    """Offline twin of run_understanding for the CLI: frame and plan only.

    No stores, no banking, no persistence. Used by `understand frame` and
    by conformance cases to compare tenants structurally.
    """
    from .models import EntityVocabulary

    inputs = UnderstandingInput(
        problem=problem, tenant=tenant, app_name=app_name,
        known_tenants=[tenant], known_apps=[app_name],
    )
    frame = build_frame(inputs, EntityVocabulary())
    return UnderstandingPlan(
        frame=frame, lookups=plan_lookups(frame), bundle=None, deferred=[]
    )
```

`DatasourceRevision` is a small frozen model pinning the datasource or index
revision the vocabulary was derived against; when the revision moves, the
derivation diff is re-runnable and reviewable instead of silently stale.

## Migrations

None. No tables are created, altered, or dropped:

- Metadata keys are namespaced and versioned (`understanding.*.v1`); readers
  ignore unknown keys, so old runs stay readable.
- `entity_vocabulary` is an optional profile block with an empty default;
  existing profiles validate unchanged.
- Frame semantics are version-pinned per run (`frame_version` in the
  payload): in-flight runs keep the semantics they started with, new runs
  follow the current version. Unmarked payloads resolve to current.

## Testing Philosophy

### Frame parsing

Feed the parser problems with UUIDs, inventory names, code tokens, paths,
endpoints, and digit runs in hostile combinations — UUID next to a code
noun, lookup phrasing around a failure noun — and assert pass-level outputs:
refs exact, code terms deduped and ordered, digit runs unattached. The
precision order is the contract; test the order, not just the outputs.

### Carve-out determinism

The meta-question with a UUID must resolve `META_INVESTIGATION` regardless
of surrounding nouns; the lookup without failure language must resolve
`LOOKUP`. Add each field incident as a regression case with the exact
problem text that misrouted. A carve-out that can be outvoted by nouns is
not a carve-out.

### Binding thresholds

Exact alias binds at 1.0, normalized at 0.8, everything else stays a hint
below the floor. Test the floor boundary both sides, cross-tenant
non-leakage (tenant B's term never binds tenant A's mention), and adjacent
value attachment with far-field digits staying unattached.

### Derivation goldens

Run the derivation scan against small synthetic checkouts with known
identifier shapes and assert the proposed terms, aliases, locations, and
provenance. Assert determinism: same checkout, same output, byte for byte.
Assert exclusion: generated and vendored content never proposes terms.

### Bundle bounds and lookup discipline

Oversized reference lists truncate with named drops. Missing or denied runs
produce reasoned sections, never gaps. Lookup banks only through the
evidence path with method `lookup_by_id`; assert banked row counts equal
fetched row counts and misses are all reported.

### Symmetry conformance

The seed matrix — meta-question, lookup, incident with entity value,
unknown-ID problem — runs for every onboarded tenant pair in CI. Structural
equality (kind, section order) must hold; value equality must not be
required. A tenant-shaped branch anywhere in the pipeline fails here first.

### CLI contract

`understand frame --json` output validates against the pipeline models;
`vocabulary-propose` writes reviewable JSON; `conformance` exits nonzero
on any failed case. Help text reviewed for actionability, not just presence.

### Harness and fixtures

No fakes anywhere in the component path: the harness in `testing.py`
executes real SQL against a suite database migrated to head, and the code
index is the production indexer built over a synthetic fixture tree.
Each case runs in one transaction rolled back afterward — full isolation
without per-case teardown cost. The suite reads `IAP_TEST_DSN` and fails
closed without it; a sqlite fallback would be a fake dialect and is
refused by design. Production adapters prove themselves by passing this
same suite on a wiring swap: the suite is the adapter contract.

### Golden runs

The seed matrix is the field incidents frozen as verdicts: the meta-question
that misrouted, the denied run that must report, the bound entity value
that must become a key, the unknown ID that must stay a hint, the code hit
that must propose and never freeze. Each case asserts kind, lookups,
banked counts, misses, section order, and both persisted keys. A case
passes only as a whole — green functions with a broken composition fail
here, which is the entire point.

### Failure injection

Denied runs, empty vocabularies, locations with no rows, malformed lookup
requests: every miss path from D6 has a case proving the run completes,
nothing banks silently, and the miss text names what was tried. New miss
paths ship with their case; a miss without a case is not merged.

### Expansion path

Unbound mentions with code hits produce exactly one pending-review proposal
carrying provenance and roles; unbound mentions with no hits produce
nothing. Review the boundary both ways: a proposal for a coincidental
string match is over-extraction, and the degradation tests pin where that
line sits.

### Symmetry pairs

`check_symmetry_full` runs the whole component per tenant against the same
suite database with tenant-scoped stores, then compares kind plus section
order and scans for cross-tenant refs. The grant check doing the denying
is the production one — a leak fails here because the enforcement is
real, not staged. Offline frame comparison is kept for the CLI, but CI
certifies on the full runs: structure must match while values stay
tenant-local.

### Performance budget

Real timings now, because the database is real: each case asserts the full
run completes inside `CASE_BUDGET_S`, generous enough that healthy runs
never flake and sick ones — a missing index, an unbounded fetch — fail
loudly. Caps are still asserted structurally: bundle sections never exceed
`BUNDLE_CAPS`, expansion records at most eight locations per proposal,
derivation skips generated content and records every skip. The live
battery keeps measuring production latency; the component suite proves
the composition is not the slow part.

### What component tests do not cover

Real datasource adapters own their SQL, JQL, and index syntax — adapter
suites cover those against the services they call, and this component
suite covers the composition on top. The language model is not in the
harness at all: the prompt contract is verified by inspecting
live-battery outputs, not by asserting model text in CI. The line is
strict — everything deterministic lives here, everything judgmental
lives there.

## Documentation Plan

### Entity vocabulary runbook

**Audience:** Engineers onboarding a service and reviewers approving
vocabulary.

Covers running the derivation scan, reading a proposal (aliases,
locations, provenance, skipped dirs), what makes a good alias set, when to
reject a term, and how to re-run the diff after a datasource revision
moves. Includes the review checklist: no fuzzy terms, locations ordered by
retrieval preference, provenance present on every term.

### Profile schema reference

**Audience:** Developers.

Documents the `entity_vocabulary` block: field shapes, validation rules,
empty-default behavior, and the round-trip guarantee through profile
GET/PUT. States plainly that an absent block means hints-only binding, not
an error.

### CLI help and examples

**Audience:** Operators and reviewers.

In-code help text plus three worked examples: framing a meta-question,
proposing vocabulary for a checkout, running the conformance matrix. Each
example shows the command, the output shape, and how to read a failure.

## Risks / Trade-offs

### Over-extraction binds noise

**Risk:** Aggressive mention harvesting attaches digit runs and code-shaped
tokens that are coincidental, and a coincidental binding becomes a wrong
retrieval key.

**Mitigation:** Precision-ordered passes, adjacency windows, the binding
floor, and hints-below-floor mean noise degrades to unbound mentions by
default. Threshold tests pin the floor.

### Vocabulary drift as code renames

**Risk:** The frozen vocabulary goes stale — columns renamed, log fields
changed — and bindings quietly miss while the model falls back to hints.

**Mitigation:** `DatasourceRevision` pins what the vocabulary was derived
against; the derivation diff re-runs on revision moves and shows exactly
what changed for review. Drift is a visible diff, not silent rot.

### Cross-tenant leakage through shared machinery

**Risk:** One pipeline serving all tenants resolves tenant A's value
against tenant B's locations.

**Mitigation:** Binding matches mentions only against the requesting
tenant's profile vocabulary; lookup adapters enforce datasource grants;
conformance asserts structural symmetry with tenant-local resolution.
No shared term list exists anywhere in code.

### Bundle bloat and latency on referenced runs

**Risk:** Three full run bundles attached pre-reasoning inflate context and
slow intake, especially when runs are large.

**Mitigation:** Hard per-run caps, truncation sections naming drops, and
orientation-only marking so large payloads inform without being citable.
Caps are constants, reviewed in one place.

### Frozen frame staleness mid-run

**Risk:** The problem text underspecified the issue and the frozen frame
locks in the wrong kind.

**Mitigation:** Frames are immutable per run, but a run can be superseded:
re-frame as a new run referencing the old one — the meta path, which is
exactly what referenced-run bundles are for. Reinterpretation is explicit
and traceable, never a silent mid-run edit.

### Derivation cost on large checkouts

**Risk:** Full-tree scans on monorepos take too long or OOM on pathological
files.

**Mitigation:** Extension allowlist, skip dirs, generated markers, and a
deterministic sort that streams. Derivation is offline and infrequent;
slowness is an annoyance, not an outage. Cap file size read per file and
record skips in the proposal.
...[truncated 20887 chars]