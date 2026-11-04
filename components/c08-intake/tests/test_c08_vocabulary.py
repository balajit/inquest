"""C08 vocabulary tests: grounded kinds, profile terms, replay stability."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import func, select

from inquest.code_intel.model import ColumnSchema, TableRef, TableSchema
from inquest.foundation.persistence import DatabaseName, EnginePool, InvestigationsBase
from inquest.intake.accept import IntakeService, IntakeValidationError
from inquest.intake.config import IntakeConfig
from inquest.intake.framing import extract_references, resolve_kind
from inquest.intake.model import IntakeRequest, JobDisposition, JobKind, ProblemFrame
from inquest.intake.persistence.models import IntakeFrameRow, IntakeJobRow
from inquest.intake.persistence.stores import DbFrameStore
from inquest.intake.proposal import derive_checkout_terms
from inquest.intake.services import build_intake_accept_service, build_vocabulary_service
from inquest.intake.vocabulary import (
    BIND_FLOOR,
    VocabularyPort,
    VocabularyService,
    VocabularySnapshot,
    alias_score,
    bind_term_name,
    build_snapshot,
    normalize_identifier,
)
from inquest.profiles.model import (
    ProfileStatus,
    SubjectRef,
    TenantProfile,
    VocabularyLocation,
    VocabularyTerm,
)
from inquest.runtime.db import DatabaseDialect, StoredCatalog
from tests.doubles import (
    AllowAllGrants,
    PresetProfiles,
    PresetSnapshots,
    ScriptedRunDispatch,
    assert_snapshot_port_contract,
)


def _columns(*names: str) -> tuple[ColumnSchema, ...]:
    return tuple(ColumnSchema(name=name, data_type="TEXT") for name in names)


def _snapshot(
    tenant: str = "t",
    datasource: str = "shop",
    fingerprint: str = "fp-1",
) -> StoredCatalog:
    now = datetime.now(UTC)
    return StoredCatalog(
        tenant_id=tenant,
        datasource_id=datasource,
        dialect=DatabaseDialect.POSTGRESQL,
        fingerprint=fingerprint,
        tables=(
            TableSchema(
                table_ref=TableRef(datasource_id=datasource, table_name="orders"),
                columns=_columns("id", "offer_id"),
            ),
            TableSchema(
                table_ref=TableRef(datasource_id=datasource, table_name="product"),
                columns=_columns("id", "name"),
            ),
        ),
        reflected_at=now,
        checked_at=now,
    )


def _profile(**overrides: object) -> TenantProfile:
    fields: dict[str, object] = {
        "tenant_id": "t",
        "name": "checkout",
        "subjects": (SubjectRef(datasource_id="shop", system="catalog"),),
        "revision": "rev-2",
        "status": ProfileStatus.ACTIVE,
    }
    fields.update(overrides)
    return TenantProfile(**fields)  # type: ignore[arg-type]


def _view(**overrides: object) -> VocabularySnapshot:
    service = VocabularyService(PresetSnapshots(_snapshot()))
    return service.snapshot("t", _profile(**overrides))


def _pool() -> EnginePool:
    return EnginePool(
        metadata_dsn="sqlite+aiosqlite:///:memory:",
        investigations_dsn="sqlite+aiosqlite:///:memory:",
    )


async def _setup(pool: EnginePool) -> None:
    async with pool.engine(DatabaseName.INVESTIGATIONS).begin() as conn:
        await conn.run_sync(InvestigationsBase.metadata.create_all)


def _service(
    pool: EnginePool,
    profile: TenantProfile,
    snapshots: PresetSnapshots | None = None,
    config: IntakeConfig | None = None,
) -> IntakeService:
    vocabulary = build_vocabulary_service(snapshots if snapshots is not None else PresetSnapshots())
    assert isinstance(vocabulary, VocabularyPort)
    return build_intake_accept_service(
        pool,
        PresetProfiles(profile),
        AllowAllGrants(),
        ScriptedRunDispatch(),
        config,
        vocabulary,
    )


def _run(coro: object) -> object:
    return asyncio.run(coro)  # type: ignore[arg-type]


def test_snapshot_port_contract_holds() -> None:
    """The snapshot fake obeys the seam shape."""
    assert_snapshot_port_contract(PresetSnapshots)


def test_normalize_identifier_folds_joints() -> None:
    """Camel, snake, and hyphen joints fold to one canonical form."""
    assert normalize_identifier("offerId") == "offer_id"
    assert normalize_identifier("offer-nbr") == "offer_nbr"
    assert normalize_identifier("  Offer_ID  ") == "offer_id"


def test_alias_score_exact_alias_normalized() -> None:
    """Exact and alias match 1.0, normalized match 0.8, miss 0.0."""
    term = VocabularyTerm(name="offer_id", aliases=("offerId", "offerNbr"))
    assert alias_score(term, "offer_id") == 1.0
    assert alias_score(term, "offerNbr") == 1.0
    assert alias_score(term, "OfferId") == 0.8
    assert alias_score(term, "service") == 0.0
    assert alias_score(term, "   ") == 0.0


def test_bind_term_name_takes_best_at_or_above_floor() -> None:
    """Best score wins; below the floor stays unbound."""
    terms = (
        VocabularyTerm(name="offer_id", aliases=("offerId",)),
        VocabularyTerm(name="session_id", aliases=()),
    )
    assert bind_term_name(terms, "offerId") == "offer_id"
    assert bind_term_name(terms, "OfferId") == "offer_id"
    assert bind_term_name(terms, "service") is None
    assert bind_term_name((), "offer_id") is None
    assert BIND_FLOOR == 0.55


def test_build_snapshot_sorts_for_determinism() -> None:
    """Tables, datasources, and fingerprints sort; union covers subjects."""
    first = _snapshot(tenant="t", datasource="zeta", fingerprint="fp-z")
    second = _snapshot(tenant="t", datasource="alpha", fingerprint="fp-a")
    profile = _profile(
        subjects=(
            SubjectRef(datasource_id="zeta", system="catalog"),
            SubjectRef(datasource_id="alpha", system="catalog"),
        )
    )
    view = build_snapshot(profile, [first, second])
    assert view.datasources == ("alpha", "zeta")
    assert [(entry.datasource_id, entry.table) for entry in view.tables] == [
        ("alpha", "orders"),
        ("alpha", "product"),
        ("zeta", "orders"),
        ("zeta", "product"),
    ]
    assert view.snapshot_fingerprints == ("fp-a", "fp-z")
    assert view.profile_revision == "rev-2"


def test_snapshot_service_assembles_terms_and_tables() -> None:
    """The service unions subject snapshots and carries profile terms."""
    profile = _profile(
        vocabulary=(VocabularyTerm(name="offer_id", aliases=("offerId",)),),
    )
    view = VocabularyService(PresetSnapshots(_snapshot())).snapshot("t", profile)
    assert [entry.table for entry in view.tables] == ["orders", "product"]
    assert view.terms == profile.vocabulary
    assert view.snapshot_fingerprints == ("fp-1",)


def test_snapshot_absent_means_absent_terms() -> None:
    """No stored snapshot yields no grounded tables, never an error."""
    view = VocabularyService(PresetSnapshots()).snapshot("t", _profile())
    assert view.tables == ()
    assert view.datasources == ("shop",)


def test_absent_vocabulary_path_is_byte_identical() -> None:
    """No vocabulary means today's shape-only extraction, unchanged."""
    refs = extract_references("orders:28000 is missing, check offer_id")
    assert [(ref.kind, ref.value) for ref in refs] == [
        ("term", "orders:28000"),
        ("term", "offer_id"),
    ]
    assert extract_references("orders missing") == ()


def test_bare_table_grounds_with_vocabulary() -> None:
    """A bare table name is a table ref with vocabulary, dropped without."""
    (ref,) = extract_references("orders missing", _view())
    assert (ref.kind, ref.value) == ("table", "orders")


def test_table_pk_and_qualified_column_ground() -> None:
    """table:pk grounds to table keeping the token; table:column grounds to column."""
    view = _view()
    assert extract_references("orders:28000 is missing", view)[0].kind == "table"
    assert extract_references("orders:28000 is missing", view)[0].value == "orders:28000"
    (ref,) = extract_references("check orders:offer_id please", view)
    assert (ref.kind, ref.value) == ("column", "orders:offer_id")


def test_datasource_and_profile_term_bind() -> None:
    """Subject datasource ids ground; frozen aliases canonicalize to term."""
    view = _view(
        vocabulary=(
            VocabularyTerm(
                name="offer_id",
                aliases=("offerId",),
                locations=(
                    VocabularyLocation(
                        location_kind="table_column",
                        ref="orders.offer_id",
                        datasource_id="shop",
                    ),
                ),
            ),
        )
    )
    assert ("datasource", "shop") in [
        (ref.kind, ref.value) for ref in extract_references("shop checkout down", view)
    ]
    assert ("term", "offer_id") in [
        (ref.kind, ref.value) for ref in extract_references("offerId missing", view)
    ]


def test_bare_column_and_unknown_table_stay_term() -> None:
    """Unqualified columns never ground; unknown tables stay shape-only."""
    view = _view()
    assert ("term", "offer_id") in [
        (ref.kind, ref.value) for ref in extract_references("offer_id missing", view)
    ]
    assert ("term", "ledger:9") in [
        (ref.kind, ref.value) for ref in extract_references("ledger:9 missing", view)
    ]


def test_investigation_still_first_and_lookup() -> None:
    """Vocabulary never outranks the investigation carve-out."""
    view = _view()
    refs = extract_references("i-abc123 said orders is missing", view)
    assert refs[0].kind == "investigation"
    assert resolve_kind("i-abc123 said orders is missing", refs) is JobKind.LOOKUP


def test_grounded_kinds_do_not_route() -> None:
    """Table, column, and datasource mentions alone stay incidents."""
    view = _view()
    text = "orders orders:offer_id shop are slow"
    assert resolve_kind(text, extract_references(text, view)) is JobKind.INCIDENT


def test_dedup_first_form_wins_across_case() -> None:
    """Repeats collapse case-insensitively on the grounded kind."""
    refs = extract_references("ORDERS orders ORDERS", _view())
    assert [(ref.kind, ref.value) for ref in refs] == [("table", "ORDERS")]


def test_accept_mints_v2_with_grounded_refs() -> None:
    """New frames pin v2 and carry grounded references."""

    async def scenario() -> None:
        pool = _pool()
        try:
            await _setup(pool)
            service = _service(pool, _profile(), PresetSnapshots(_snapshot()))
            job = await service.accept(
                IntakeRequest(tenant_id="t", problem="orders is missing, check offerId")
            )
            assert job.disposition is JobDisposition.ACCEPTED
            async with pool.session(DatabaseName.INVESTIGATIONS) as session:
                row = (
                    (
                        await session.execute(
                            select(IntakeFrameRow).where(
                                IntakeFrameRow.tenant_id == "t",
                                IntakeFrameRow.frame_id == job.frame_id,
                            )
                        )
                    )
                    .scalars()
                    .one()
                )
                assert row.version == "v2"
                kinds = {entry["kind"] for entry in row.references}
                assert "table" in kinds
        finally:
            await pool.dispose()

    _run(scenario())


def test_replay_preserves_recorded_v1_frame() -> None:
    """A frame recorded before vocabulary approval replays untouched."""

    async def scenario() -> None:
        from inquest.intake.framing import fingerprint_problem

        pool = _pool()
        try:
            await _setup(pool)
            problem = "orders is missing"
            frame_id, fingerprint = fingerprint_problem("t", problem)
            legacy = ProblemFrame(
                tenant_id="t",
                frame_id=frame_id,
                version="v1",
                fingerprint=fingerprint,
                kind=JobKind.INCIDENT,
                references=(),
            )
            await DbFrameStore(pool).create(legacy, problem)
            service = _service(pool, _profile(), PresetSnapshots(_snapshot()))
            await service.accept(IntakeRequest(tenant_id="t", problem=problem))
            async with pool.session(DatabaseName.INVESTIGATIONS) as session:
                rows = (await session.execute(select(IntakeFrameRow))).scalars().all()
                assert len(rows) == 1
                assert rows[0].version == "v1"
                assert rows[0].references == []
        finally:
            await pool.dispose()

    _run(scenario())


def test_cross_tenant_snapshot_isolation() -> None:
    """Tenant B with no snapshot gets no grounded tables."""

    async def scenario() -> None:
        pool = _pool()
        try:
            await _setup(pool)
            profiles = PresetProfiles(
                _profile(),
                _profile(
                    tenant_id="other",
                    subjects=(SubjectRef(datasource_id="shop", system="catalog"),),
                ),
            )
            vocabulary = build_vocabulary_service(PresetSnapshots(_snapshot()))
            service = build_intake_accept_service(
                pool, profiles, AllowAllGrants(), ScriptedRunDispatch(), None, vocabulary
            )
            job = await service.accept(
                IntakeRequest(tenant_id="other", problem="orders is missing")
            )
            async with pool.session(DatabaseName.INVESTIGATIONS) as session:
                row = (
                    (
                        await session.execute(
                            select(IntakeFrameRow).where(
                                IntakeFrameRow.tenant_id == "other",
                                IntakeFrameRow.frame_id == job.frame_id,
                            )
                        )
                    )
                    .scalars()
                    .one()
                )
                assert row.references == []
        finally:
            await pool.dispose()

    _run(scenario())


def test_vocabulary_over_ceiling_refuses_before_rows() -> None:
    """More frozen terms than the ceiling fails closed with nothing banked."""

    async def scenario() -> None:
        pool = _pool()
        try:
            await _setup(pool)
            profile = _profile(
                vocabulary=(
                    VocabularyTerm(name="offer_id", aliases=()),
                    VocabularyTerm(name="session_id", aliases=()),
                )
            )
            service = _service(
                pool,
                profile,
                PresetSnapshots(_snapshot()),
                IntakeConfig(max_vocabulary_terms=1),
            )
            try:
                await service.accept(IntakeRequest(tenant_id="t", problem="orders is missing"))
                raise AssertionError("expected IntakeValidationError")
            except IntakeValidationError:
                pass
            async with pool.session(DatabaseName.INVESTIGATIONS) as session:
                frames = (
                    await session.execute(select(func.count()).select_from(IntakeFrameRow))
                ).scalar_one()
                jobs = (
                    await session.execute(select(func.count()).select_from(IntakeJobRow))
                ).scalar_one()
                assert (frames, jobs) == (0, 0)
        finally:
            await pool.dispose()

    _run(scenario())


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_derive_checkout_terms_proposes_spread_terms(tmp_path: Path) -> None:
    """A token in two files proposes; a local and skips do not."""
    _write(tmp_path / "svc" / "a.py", "offerId = fetch()\n")
    _write(tmp_path / "svc" / "b.py", "offer_id = store()\n")
    _write(tmp_path / "svc" / "lonely.py", "lonelyId = 1\n")
    _write(tmp_path / "node_modules" / "skip.py", "skippedId = 1\n")
    _write(tmp_path / "svc" / "bundle.min.js", "minifiedId = 1\n")
    proposal = derive_checkout_terms(tmp_path, tenant_id="t", app_name="shop", run_id="run-1")
    names = [term.name for term in proposal.terms]
    assert "offer_id" in names
    assert "lonely_id" not in names
    assert all("skipped_id" != name for name in names)
    offer = next(term for term in proposal.terms if term.name == "offer_id")
    assert set(offer.aliases) == {"offerId", "offer_id"}
    assert offer.provenance.startswith("run-1 ")
    again = derive_checkout_terms(tmp_path, tenant_id="t", app_name="shop", run_id="run-1")
    assert again == proposal
