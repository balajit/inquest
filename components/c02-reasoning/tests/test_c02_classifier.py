"""C02 slice-4 tests: deterministic cause classification over scripted contexts."""

from __future__ import annotations

from inquest.evidence.model import EvidenceRow, EvidenceSource, MissedSource
from inquest.reasoning.classifier import (
    attach_classification,
    build_replay_record,
    classify,
    render_classification,
)
from inquest.reasoning.model import (
    AlternateCause,
    ClassificationResult,
    CompiledContext,
    ContextSection,
    FaultCause,
    ReplayRecord,
)
from inquest.runtime.config_store import ConfigDiff, ConfigFlip


def _section(
    ref: str,
    snippet: str,
    source: str = "log",
    datasource: str = "shop",
    citable: bool = True,
    label: str | None = None,
) -> ContextSection:
    tag = f"{source}:{datasource}:{ref}"
    return ContextSection(
        label=label or ref,
        provenance=tag,
        citable=citable,
        ref=ref,
        excerpt=snippet,
        merged=(),
    )


def _absence(family: str, reason: str, datasource: str = "shop") -> ContextSection:
    return ContextSection(
        label=f"absence:{family}",
        provenance=f"{family}:{datasource}",
        citable=False,
        excerpt=reason,
    )


def _compiled(
    sections: tuple[ContextSection, ...] = (),
    absences: tuple[ContextSection, ...] = (),
) -> CompiledContext:
    return CompiledContext(
        tenant_id="t",
        frame_id="f",
        frame_version="v1",
        sections=sections,
        absences=absences,
    )


def _row(ref: str, snippet: str, source: EvidenceSource = EvidenceSource.ROW) -> EvidenceRow:
    return EvidenceRow(tenant_id="t", source=source, datasource_id="shop", ref=ref, snippet=snippet)


def _miss(source: EvidenceSource, reason: str) -> MissedSource:
    return MissedSource(source=source, reason=reason, datasource_id="shop")


def _replay(
    rows: tuple[EvidenceRow, ...] = (),
    misses: tuple[MissedSource, ...] = (),
    partial: bool = False,
) -> ReplayRecord:
    return ReplayRecord(rows=rows, misses=misses, partial=partial)


def _diff(*keys: str) -> ConfigDiff:
    return ConfigDiff(
        tenant_id="t",
        scope="shop",
        old_fingerprint="old",
        new_fingerprint="new",
        flips=tuple(
            ConfigFlip(key=key, old_digest="a", new_digest="b", old_value="x", new_value="y")
            for key in keys
        ),
    )


def _config_section(key: str = "server.port", value: str = "8080") -> ContextSection:
    return _section(f"application.yaml:{key}", value, source="config")


def _citable_of(result: ClassificationResult, compiled: CompiledContext) -> set[str]:
    from inquest.reasoning.classifier import _citable_refs

    return _citable_refs(compiled)


def test_session_wiring_matches_null_session() -> None:
    """Session identifiers null across hops classify session with the row cited."""
    compiled = _compiled(
        sections=(_section("trace-1", "session is null after hop 2, count drop", source="log"),)
    )
    result = classify(compiled, _replay(), None)
    assert result.primary is FaultCause.SESSION
    assert result.primary_facts == ("trace-1",)
    assert result.alternates == ()
    assert set(result.primary_facts) <= _citable_of(result, compiled)


def test_cache_heuristic_matches_stale_hit() -> None:
    """A cache hit predating the incident classifies cache."""
    compiled = _compiled(
        sections=(_section("cache-1", "cache hit returned stale payload", source="log"),)
    )
    result = classify(compiled, _replay(), None)
    assert result.primary is FaultCause.CACHE
    assert result.primary_facts == ("cache-1",)


def test_config_diff_hit_cites_referenced_key() -> None:
    """A flipped key referenced by a config row classifies config with the row cited."""
    compiled = _compiled(sections=(_config_section(),))
    result = classify(compiled, _replay(), _diff("server.port", "other.key"))
    assert result.primary is FaultCause.CONFIG
    assert result.primary_facts == ("application.yaml:server.port",)


def test_config_flip_without_citing_row_passes() -> None:
    """Flips no compiled row references are not cited: unknown with probes instead."""
    compiled = _compiled(sections=(_config_section("server.port"),))
    result = classify(compiled, _replay(), _diff("unrelated.key"))
    assert result.primary is FaultCause.UNKNOWN
    assert any("approve a golden" in probe for probe in result.unknowns) is False
    assert result.unknowns


def test_oracle_predicate_fail_matches_error_carrier() -> None:
    """A predicate error carrier in replay rows classifies data with the row cited."""
    row = _row("orders:1", "relation orderss does not exist")
    compiled = _compiled(sections=(_section("orders:1", row.snippet, source="row"),))
    result = classify(compiled, _replay(rows=(row,)), None)
    assert result.primary is FaultCause.DATA
    assert result.primary_facts == ("orders:1",)


def test_rule_content_heuristic_matches_suppression() -> None:
    """A rules-engine suppression hit classifies rule."""
    compiled = _compiled(
        sections=(_section("rule-9", "suppression seq1 skipped by engine", source="log"),)
    )
    result = classify(compiled, _replay(), None)
    assert result.primary is FaultCause.RULE
    assert result.primary_facts == ("rule-9",)


def test_runtime_health_matches_timeout_absence() -> None:
    """A timed-out family classifies runtime; absences need no row to cite."""
    compiled = _compiled(absences=(_absence("log", "timeout"),))
    result = classify(compiled, _replay(), None)
    assert result.primary is FaultCause.RUNTIME
    assert result.primary_facts == ()
    assert result.alternates == ()


def test_runtime_health_matches_ungranted() -> None:
    """A grant refusal is an auth signal, not a silent skip."""
    compiled = _compiled(absences=(_absence("table", "ungranted:no-match"),))
    result = classify(compiled, _replay(), None)
    assert result.primary is FaultCause.RUNTIME


def test_env_scope_miss_matches_parent_walk() -> None:
    """A hierarchy parent-walk miss classifies env."""
    compiled = _compiled(
        sections=(_section("tree-2", "parent walk miss at level 3", source="log"),)
    )
    result = classify(compiled, _replay(), None)
    assert result.primary is FaultCause.ENV
    assert result.primary_facts == ("tree-2",)


def test_first_match_wins_with_ranked_alternates() -> None:
    """Dual matches record every cause: earliest primary, later as alternates."""
    compiled = _compiled(
        sections=(
            _section("trace-1", "session is null after hop 2", source="log"),
            _section("rule-9", "suppression seq1 skipped", source="log"),
        )
    )
    result = classify(compiled, _replay(), _diff("server.port"))
    assert result.primary is FaultCause.SESSION
    assert [alt.cause for alt in result.alternates] == [FaultCause.RULE]
    assert result.alternates[0].fact_ids == ("rule-9",)
    assert result.unknowns == ()


def test_stale_only_yields_unknown_with_flashback_probe() -> None:
    """Currency unproven means no confident cause; the probe names the replay rows."""
    row = _row("orders:1", "id=1, evaluated_at=2024-06-01T00:00:00+00:00")
    compiled = _compiled(sections=(_section("orders:1", row.snippet, source="row"),))
    replay = _replay(rows=(row,), misses=(_miss(EvidenceSource.ROW, "partial"),), partial=True)
    result = classify(compiled, replay, None)
    assert result.primary is FaultCause.UNKNOWN
    assert any("flashback replay for orders:1" in probe for probe in result.unknowns)


def test_no_confident_data_rides_stale_rows() -> None:
    """An error carrier plus staleness still yields unknown, never data."""
    row = _row("orders:1", "relation orderss does not exist")
    compiled = _compiled(sections=(_section("orders:1", row.snippet, source="row"),))
    replay = _replay(rows=(row,), misses=(_miss(EvidenceSource.ROW, "partial"),), partial=True)
    result = classify(compiled, replay, None)
    assert result.primary is FaultCause.UNKNOWN
    assert all(alt.cause is not FaultCause.DATA for alt in result.alternates)
    assert any("flashback" in probe for probe in result.unknowns)


def test_stale_config_match_keeps_primary_with_flashback_probe() -> None:
    """Staleness suppresses data only; a config match still leads with a probe."""
    row = _row("orders:1", "id=1")
    compiled = _compiled(
        sections=(
            _section("orders:1", row.snippet, source="row"),
            _config_section(),
        )
    )
    replay = _replay(rows=(row,), misses=(_miss(EvidenceSource.ROW, "partial"),), partial=True)
    result = classify(compiled, replay, _diff("server.port"))
    assert result.primary is FaultCause.CONFIG
    assert any("flashback" in probe for probe in result.unknowns)


def test_empty_inputs_yield_unknown_with_probes() -> None:
    """Nothing compiled, nothing replayed, no diff: unknown names the next pulls."""
    result = classify(_compiled(), _replay(), None)
    assert result.primary is FaultCause.UNKNOWN
    assert result.unknowns == ("pull evidence",)


def test_empty_families_become_pull_probes_in_order() -> None:
    """Each empty family names its pull; order follows the absences."""
    compiled = _compiled(
        absences=(
            _absence("code", "empty"),
            _absence("log", "empty"),
            _absence("config", "empty"),
        )
    )
    result = classify(compiled, _replay(), None)
    assert result.primary is FaultCause.UNKNOWN
    assert result.unknowns == (
        "pull code evidence",
        "pull log evidence",
        "pull config evidence",
    )


def test_unconfigured_family_becomes_configure_probe() -> None:
    """A missing runner is a setup probe, never a cause."""
    compiled = _compiled(absences=(_absence("row", "unconfigured"),))
    result = classify(compiled, _replay(), None)
    assert result.primary is FaultCause.UNKNOWN
    assert result.unknowns == ("configure row pull",)


def test_missing_golden_becomes_approval_probe() -> None:
    """Config rows without a golden diff ask for approval, not a config cause."""
    compiled = _compiled(sections=(_config_section(),))
    result = classify(compiled, _replay(), None)
    assert result.primary is FaultCause.UNKNOWN
    assert result.unknowns == ("approve a golden for shop",)


def test_malformed_inputs_never_raise() -> None:
    """Garbage tags, empty refs, and unknown fingerprints yield unknown."""
    compiled = _compiled(
        sections=(
            ContextSection(
                label="???",
                provenance="not-a-tag",
                citable=True,
                ref="",
                excerpt="%%% $$$",
                merged=("broken",),
            ),
        )
    )
    result = classify(compiled, _replay(), None)
    assert result.primary is FaultCause.UNKNOWN
    assert result.unknowns


def test_determinism_pair() -> None:
    """Identical inputs classify identically with no ports or doubles involved."""
    compiled = _compiled(
        sections=(
            _section("trace-1", "session is null after hop 2", source="log"),
            _config_section(),
        )
    )
    first = classify(compiled, _replay(), _diff("server.port"))
    second = classify(compiled, _replay(), _diff("server.port"))
    assert first == second
    assert first.primary is FaultCause.SESSION
    assert [alt.cause for alt in first.alternates] == [FaultCause.CONFIG]


def test_build_replay_record_filters_row_family() -> None:
    """Only ROW rows and misses ride the replay record; partial reads the marker."""
    from inquest.evidence.model import EvidenceResult

    code = EvidenceRow(
        tenant_id="t", source=EvidenceSource.CODE, datasource_id="s", ref="a.py", snippet="x"
    )
    row = _row("orders:1", "id=1")
    record = build_replay_record(
        EvidenceResult(
            tenant_id="t",
            entries=(code, row),
            misses=(_miss(EvidenceSource.LOG, "timeout"), _miss(EvidenceSource.ROW, "partial")),
        )
    )
    assert record.rows == (row,)
    assert [miss.source for miss in record.misses] == [EvidenceSource.ROW]
    assert record.partial is True


def test_render_classification_line() -> None:
    """Planner line carries causes, facts, and probes; values never appear."""
    result = ClassificationResult(
        primary=FaultCause.CONFIG,
        primary_facts=("application.yaml:server.port",),
        alternates=(AlternateCause(cause=FaultCause.RULE, fact_ids=("rule-9",)),),
        unknowns=("flashback replay for orders:1",),
    )
    line = render_classification(result)
    assert line == (
        "classification: primary=config facts=application.yaml:server.port "
        "alternates=rule:rule-9 probes=flashback replay for orders:1"
    )


def test_attach_classification_appends_to_planner() -> None:
    """The rendering lands on the planner section, still non-citable."""
    compiled = _compiled(
        sections=(
            ContextSection(
                label="planner",
                provenance="planner:t",
                citable=False,
                excerpt="focus: checkout",
            ),
        )
    )
    result = ClassificationResult(primary=FaultCause.UNKNOWN, unknowns=("pull evidence",))
    updated = attach_classification(compiled, result, "t")
    planner = [s for s in updated.sections if s.label == "planner"]
    assert len(planner) == 1
    assert planner[0].citable is False
    assert "focus: checkout" in planner[0].excerpt
    assert "classification: primary=unknown probes=pull evidence" in planner[0].excerpt


def test_attach_classification_creates_missing_planner() -> None:
    """No agenda means no planner section; the classifier still orients the model."""
    compiled = _compiled(sections=(_section("trace-1", "session is null", source="log"),))
    result = ClassificationResult(primary=FaultCause.SESSION, primary_facts=("trace-1",))
    updated = attach_classification(compiled, result, "t")
    planner = [s for s in updated.sections if s.label == "planner"]
    assert len(planner) == 1
    assert planner[0].provenance == "planner:t"
    assert "classification: primary=session facts=trace-1" in planner[0].excerpt
