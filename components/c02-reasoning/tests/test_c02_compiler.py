"""C02 slice-2 tests: deterministic compilation, merges, absences, limits."""

from __future__ import annotations

from inquest.evidence.model import (
    EvidenceResult,
    EvidenceRow,
    EvidenceSource,
    MissedSource,
)
from inquest.profiles.model import TenantProfile
from inquest.reasoning.compiler import ContextCompilerService, compile_context
from inquest.reasoning.model import (
    AgendaItem,
    CompileRequest,
    HypothesisConfidence,
    WorkingHypothesis,
)


def _profile() -> TenantProfile:
    return TenantProfile(tenant_id="t", name="n", revision="r1")


def _row(source: EvidenceSource, ref: str, snippet: str = "s") -> EvidenceRow:
    return EvidenceRow(tenant_id="t", source=source, datasource_id="shop", ref=ref, snippet=snippet)


def _request(
    rows: tuple[EvidenceRow, ...] = (),
    misses: tuple[MissedSource, ...] = (),
    limit: int = 50,
) -> CompileRequest:
    return CompileRequest(
        tenant_id="t",
        investigation_id="i",
        frame_id="f",
        frame_version="v1",
        evidence=EvidenceResult(entries=rows, misses=misses, total=len(rows)),
        profile=_profile(),
        limit=limit,
    )


def test_table_catalog_row_collapse_to_one_section() -> None:
    """Same table through three families merges with provenance union."""
    request = _request(
        (
            _row(EvidenceSource.TABLE, "orders", "id, offer_id"),
            _row(EvidenceSource.CATALOG, "orders", "id, offer_id"),
            _row(EvidenceSource.ROW, "orders:28000", "id=1, offer_id=28000"),
        )
    )
    compiled = compile_context(request)
    evidence = compiled.sections[1:]
    assert len(evidence) == 1
    merged = evidence[0]
    assert merged.citable is True
    assert merged.provenance == "table:shop:orders"
    assert merged.merged == (
        "table:shop:orders",
        "catalog:shop:orders",
        "row:shop:orders:28000",
    )


def test_row_pk_suffix_and_casefold_merge() -> None:
    """ROW refs strip :pk and match case-insensitively."""
    request = _request(
        (
            _row(EvidenceSource.CATALOG, "Orders", "id"),
            _row(EvidenceSource.ROW, "orders:1", "id=1"),
        )
    )
    compiled = compile_context(request)
    assert len(compiled.sections[1:]) == 1


def test_exact_duplicate_rows_drop_keeping_columns() -> None:
    """Same row plus same snippet twice drops; same row new columns keep."""
    request = _request(
        (
            _row(EvidenceSource.ROW, "orders:1", "id=1"),
            _row(EvidenceSource.ROW, "orders:1", "id=1"),
            _row(EvidenceSource.ROW, "orders:1", "offer_id=28000"),
        )
    )
    compiled = compile_context(request)
    evidence = compiled.sections[1:]
    assert len(evidence) == 1
    assert evidence[0].merged == ("row:shop:orders:1",)
    assert "offer_id=28000" in evidence[0].excerpt


def test_profile_first_code_paths_pass_through() -> None:
    """Profile orientation leads; path and log refs never merge."""
    request = _request(
        (
            _row(EvidenceSource.CODE, "shop.py", "def checkout"),
            _row(EvidenceSource.LOG, "app:9f2", "boom"),
        )
    )
    compiled = compile_context(request)
    assert compiled.sections[0].label == "profile"
    assert compiled.sections[0].citable is False
    assert [section.label for section in compiled.sections[1:]] == ["shop.py", "app:9f2"]
    assert all(section.merged == () for section in compiled.sections)


def test_misses_become_explicit_absences() -> None:
    """A missed family is an absence section, never a silent gap."""
    request = _request(
        (),
        (
            MissedSource(
                source=EvidenceSource.LOG,
                reason="ungranted",
                grant_reason="no_match",
            ),
        ),
    )
    compiled = compile_context(request)
    assert len(compiled.sections) == 1
    assert len(compiled.absences) == 1
    absence = compiled.absences[0]
    assert absence.label == "absence:log"
    assert absence.citable is False
    assert absence.excerpt == "ungranted:no_match"


def test_limit_cuts_evidence_keeping_profile_and_absences() -> None:
    """The profile and absences survive; truncation flags the cut."""
    request = _request(
        (
            _row(EvidenceSource.CODE, "a.py"),
            _row(EvidenceSource.CODE, "b.py"),
        ),
        (MissedSource(source=EvidenceSource.ROW, reason="empty"),),
        limit=1,
    )
    compiled = compile_context(request)
    assert [section.label for section in compiled.sections] == ["profile", "a.py"]
    assert compiled.truncated is True
    assert len(compiled.absences) == 1


def test_label_is_first_ref_verbatim() -> None:
    """Labels never split refs: ROW-anchored groups keep the :pk suffix."""
    row_first = _request(
        (
            _row(EvidenceSource.ROW, "orders:28000", "id=1"),
            _row(EvidenceSource.CATALOG, "orders", "id"),
        )
    )
    assert compile_context(row_first).sections[1].label == "orders:28000"
    catalog_first = _request(
        (
            _row(EvidenceSource.CATALOG, "orders", "id"),
            _row(EvidenceSource.ROW, "orders:28000", "id=1"),
        )
    )
    assert compile_context(catalog_first).sections[1].label == "orders"


def test_planner_section_renders_plan_and_links() -> None:
    """Planner orientation survives limits; working sections link agenda items."""
    request = _request(
        (
            _row(EvidenceSource.TABLE, "orders", "id"),
            _row(EvidenceSource.TABLE, "product", "id"),
            _row(EvidenceSource.TABLE, "customer", "id"),
        ),
        limit=1,
    )
    working = (
        WorkingHypothesis(
            id="h1", statement="typo in orders", confidence=HypothesisConfidence.HIGH
        ),
    )
    agenda = (
        AgendaItem(item="check product", for_hypotheses=("h1",)),
        AgendaItem(item="check customer", for_hypotheses=()),
    )
    request = request.model_copy(
        update={"working": working, "agenda": agenda, "focus_terms": ("orders",)}
    )
    compiled = compile_context(request)
    labels = [section.label for section in compiled.sections]
    assert labels[0] == "profile"
    assert labels[1] == "planner"
    assert compiled.sections[1].citable is False
    assert "focus: orders" in compiled.sections[1].excerpt
    assert "check product" in compiled.sections[1].excerpt
    assert [section.label for section in compiled.sections[2:3]] == ["orders"]
    assert compiled.truncated is True
    working_section = [s for s in compiled.sections if s.label == "h1"][0]
    assert working_section.citable is False
    assert "agenda: check product" in working_section.excerpt


def test_compile_twice_is_identical() -> None:
    """Determinism: same request, same context, byte for byte."""
    request = _request(
        (
            _row(EvidenceSource.TABLE, "orders"),
            _row(EvidenceSource.ROW, "orders:28000", "id=1"),
        ),
        (MissedSource(source=EvidenceSource.LOG, reason="empty"),),
    )
    assert compile_context(request) == compile_context(request)


def test_sanitized_evidence_reaches_compiled_context() -> None:
    """Context compilation receives the already-redacted serialized boundary value."""
    request = _request((_row(EvidenceSource.LOG, "app:1", "Authorization: Bearer opaque-token"),))
    compiled = compile_context(request)
    assert "opaque-token" not in compiled.model_dump_json()
    assert "authorization: ***" in compiled.sections[1].excerpt.lower()


def test_service_implements_port() -> None:
    """The service compiles through the port with the builder behind it."""
    import asyncio

    from inquest.reasoning.model import ContextCompilerPort
    from inquest.reasoning.services import build_reasoning_services

    service = build_reasoning_services()
    assert isinstance(service, ContextCompilerPort)
    assert isinstance(service, ContextCompilerService)
    compiled = asyncio.run(service.compile(_request((_row(EvidenceSource.TABLE, "t"),))))
    assert compiled.sections[0].label == "profile"
