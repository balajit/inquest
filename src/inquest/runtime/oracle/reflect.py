"""Oracle catalog reflection. Oracle specifics; generic shapes live in db.

The shared seam (request/result models, ports, capture orchestration, the
error taxonomy, and the inspector helper) stays in ``inquest.runtime.db``.
This module owns only what is Oracle-specific: owner enumeration, the sync
reflection walk, dictionary reads (views, mviews, synonyms, partitions),
and per-call guard behavior. Parent types are imported for typing only; the
inspector helper is imported late because db dispatches to this module (same
precedent as the deferred db imports in diagnostics).

LONG handling: LONG and LONG RAW render as TEXT and BLOB. The dictionary
itself stores HIGH_VALUE as LONG, so partition reads try the full row first
and fall back to the slim row when the driver refuses it.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from time import monotonic
from typing import TYPE_CHECKING

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text
from sqlalchemy.engine.reflection import Inspector
from sqlalchemy.exc import NoSuchTableError

from inquest.code_intel.model import ForeignKeyRef
from inquest.foundation.logging import bounded, get_logger
from inquest.runtime.oracle.engine import create_oracle_engine
from inquest.runtime.oracle.errors import AUTH_ORACLE_CODES, oracle_code

if TYPE_CHECKING:
    from sqlalchemy.engine import Connection

    from inquest.runtime.db import (
        DatasourceRef,
        ReflectedColumn,
        ReflectedKind,
        ReflectedTable,
        TableOutcome,
        TablePartition,
    )

logger = get_logger(__name__)

_ORACLE_SYSTEM_OWNERS = frozenset(
    {
        "AUDSYS",
        "SYS",
        "SYSTEM",
        "OUTLN",
        "DIP",
        "DBSNMP",
        "APPQOSSYS",
        "WMSYS",
        "XDB",
        "ANONYMOUS",
        "CTXSYS",
        "EXFSYS",
        "MDSYS",
        "OLAPSYS",
        "ORDSYS",
        "SI_INFORMTN_SCHEMA",
    }
)


def _owners(inspector: Inspector, namespace: str | None) -> list[str]:
    """Visible owners: the requested one, else all non-system owners."""
    if namespace is not None:
        return [namespace]
    return sorted(o for o in inspector.get_schema_names() if o.upper() not in _ORACLE_SYSTEM_OWNERS)


class SynonymTarget(BaseModel):
    """One synonym and its base. Remote (db-link) bases stay unresolved."""

    model_config = ConfigDict(frozen=True)

    name: str = Field(min_length=1, description="Synonym name as reported.")
    target_owner: str | None = Field(default=None, description="Base owner, when local.")
    target_name: str | None = Field(default=None, description="Base table, when local.")
    db_link: str | None = Field(default=None, description="Remote link; set means unresolvable.")


def _is_auth_fatal(exc: BaseException) -> bool:
    """Auth deaths abort the run; everything else records and continues."""
    return oracle_code(exc) in AUTH_ORACLE_CODES


def _guarded[T](
    fn: Callable[[], T], default: T, *, owner: str, name: str, what: str
) -> tuple[T, bool]:
    """Run one reflection call. Auth deaths raise; other failures degrade.

    Returns (value, ok): False means the caller records a GUARDED outcome and
    carries on with the default. Vanished tables are the caller's call.
    """
    try:
        return fn(), True
    except Exception as exc:
        if _is_auth_fatal(exc) or isinstance(exc, NoSuchTableError):
            raise
        logger.warning("oracle %s guarded owner=%s name=%s", what, owner, name, exc_info=True)
        return default, False


def _try_call_timeout(conn: Connection, timeout_s: float) -> Callable[[], None]:
    """Set an oracledb call timeout when the driver exposes one. Never raises.

    Returns a restore closure; a no-op when the driver hides the knob.
    """
    raw: object = getattr(conn, "driver_connection", None)  # noqa: B009
    if raw is None:
        raw = getattr(getattr(conn, "connection", None), "connection", None)  # noqa: B009
    if raw is None or not hasattr(raw, "call_timeout"):
        return lambda: None
    try:
        previous = getattr(raw, "call_timeout")  # noqa: B009
        setattr(raw, "call_timeout", int(timeout_s * 1000))  # noqa: B010
    except Exception:
        return lambda: None

    def _restore() -> None:
        try:
            setattr(raw, "call_timeout", previous)  # noqa: B010
        except Exception:
            pass

    return _restore


def map_synonym_rows(rows: Sequence[Sequence[object]]) -> tuple[SynonymTarget, ...]:
    """Map ALL_SYNONYMS rows (name, owner, table, link) to targets."""
    targets = []
    for row in rows:
        cells = [str(cell) if cell is not None else "" for cell in list(row)[:4]]
        while len(cells) < 4:
            cells.append("")
        name, owner, table, link = cells
        targets.append(
            SynonymTarget(
                name=name,
                target_owner=owner or None,
                target_name=table or None,
                db_link=link or None,
            )
        )
    return tuple(targets)


def _to_int(value: object) -> int | None:
    """Dictionary numbers are ints, Decimals, or strings; unparseable means unknown."""
    if value is None:
        return None
    try:
        return int(str(value))
    except (TypeError, ValueError):
        return None


def map_partition_rows(rows: Sequence[Sequence[object]]) -> tuple[TablePartition, ...]:
    """Map ALL_TAB_PARTITIONS rows (name, position, rows[, high]) to partitions."""
    from inquest.runtime.db import TablePartition

    parts = []
    for row in rows:
        cells = list(row)
        name = str(cells[0])
        position = _to_int(cells[1]) if len(cells) > 1 else None
        num_rows = _to_int(cells[2]) if len(cells) > 2 else None
        high = str(cells[3]) if len(cells) > 3 and cells[3] is not None else None
        parts.append(
            TablePartition(name=name, position=position, high_value=high, num_rows=num_rows)
        )
    return tuple(parts)


def count_exact_table(
    run_count: Callable[[], object], timeout_s: float
) -> tuple[int | None, TableOutcome]:
    """Bounded exact count. Returns (rows, outcome); timeouts never raise.

    Other failures propagate to the caller's guard, which records GUARDED.
    """
    from inquest.runtime.db import TableOutcome, run_with_budget

    try:
        raw = run_with_budget(run_count, timeout_s, label="oracle-count")
        return int(str(raw)), TableOutcome.OK
    except TimeoutError:
        logger.warning("oracle count timed out timeout_s=%s", timeout_s, exc_info=True)
        return None, TableOutcome.TIMEOUT


def probe_event_time_max(
    run_probe: Callable[[], object], timeout_s: float
) -> tuple[str | None, TableOutcome]:
    """Bounded MAX(event-time) probe. Returns (text, outcome)."""
    from inquest.runtime.db import TableOutcome, run_with_budget

    try:
        value = run_with_budget(run_probe, timeout_s, label="oracle-event-probe")
    except TimeoutError:
        logger.warning("oracle event probe timed out timeout_s=%s", timeout_s, exc_info=True)
        return None, TableOutcome.TIMEOUT
    return (str(value), TableOutcome.OK) if value is not None else (None, TableOutcome.OK)


_VIEWS_SQL = "SELECT VIEW_NAME FROM ALL_VIEWS WHERE OWNER = :owner"
_MVIEWS_SQL = "SELECT MVIEW_NAME FROM ALL_MVIEWS WHERE OWNER = :owner"
_SYNONYMS_SQL = (
    "SELECT SYNONYM_NAME, TABLE_OWNER, TABLE_NAME, DB_LINK FROM ALL_SYNONYMS WHERE OWNER = :owner"
)
_PARTITIONS_SLIM_SQL = (
    "SELECT PARTITION_NAME, PARTITION_POSITION, NUM_ROWS FROM ALL_TAB_PARTITIONS "
    "WHERE TABLE_OWNER = :owner AND TABLE_NAME = :name ORDER BY PARTITION_POSITION"
)
_PARTITIONS_FULL_SQL = (
    "SELECT PARTITION_NAME, PARTITION_POSITION, NUM_ROWS, HIGH_VALUE "
    "FROM ALL_TAB_PARTITIONS WHERE TABLE_OWNER = :owner AND TABLE_NAME = :name "
    "ORDER BY PARTITION_POSITION"
)


def _coerce_long(data_type: str) -> str:
    """LONG and LONG RAW render as TEXT and BLOB. Downstream builders bind neither."""
    upper = data_type.strip().upper()
    if upper == "LONG RAW" or upper.startswith("LONG RAW("):
        return "BLOB"
    if upper == "LONG" or upper.startswith("LONG("):
        return "TEXT"
    return data_type


def _ident(identifier: str) -> str:
    """Unquoted Oracle identifier. Unquoted folds to upper-case in Oracle.

    No quotes by intent: the estate uses standard upper-case objects and
    quoted lower-case names caused ORA-00942 on COUNT/MAX probes while
    unquoted probes succeeded.
    """
    return identifier


def _read_names(conn: Connection, sql: str, owner: str, *, what: str) -> tuple[list[str], bool]:
    """Dictionary names for one owner. (names, ok): False means guarded."""
    try:
        rows = conn.execute(text(sql), {"owner": owner}).fetchall()
    except Exception as exc:
        if _is_auth_fatal(exc):
            raise
        logger.warning("oracle %s guarded owner=%s", what, owner, exc_info=True)
        return [], False
    return sorted(str(row[0]) for row in rows), True


def _read_synonyms(conn: Connection, owner: str) -> tuple[tuple[SynonymTarget, ...], bool]:
    """Synonym targets for one owner. (targets, ok): False means guarded."""
    try:
        rows = conn.execute(text(_SYNONYMS_SQL), {"owner": owner}).fetchall()
    except Exception as exc:
        if _is_auth_fatal(exc):
            raise
        logger.warning("oracle synonyms guarded owner=%s", owner, exc_info=True)
        return (), False
    return map_synonym_rows(rows), True


def _combine_outcomes(*outcomes: TableOutcome) -> TableOutcome:
    """Worst wins: OK < SKIPPED < GUARDED < TIMEOUT."""
    from inquest.runtime.db import TableOutcome

    rank = {
        TableOutcome.OK: 0,
        TableOutcome.SKIPPED: 1,
        TableOutcome.GUARDED: 2,
        TableOutcome.TIMEOUT: 3,
    }
    return max(outcomes, key=lambda outcome: rank[outcome])


def _read_partitions(
    conn: Connection, owner: str, name: str
) -> tuple[tuple[TablePartition, ...], bool]:
    """Partition rows, HIGH_VALUE with slim fallback. (parts, ok): False means guarded."""
    try:
        rows = conn.execute(text(_PARTITIONS_FULL_SQL), {"owner": owner, "name": name}).fetchall()
        return map_partition_rows(rows), True
    except Exception as exc:
        if _is_auth_fatal(exc):
            raise
        logger.debug(
            "oracle partitions full read refused owner=%s table=%s", owner, name, exc_info=True
        )
    try:
        rows = conn.execute(text(_PARTITIONS_SLIM_SQL), {"owner": owner, "name": name}).fetchall()
        return map_partition_rows(rows), True
    except Exception as exc:
        if _is_auth_fatal(exc):
            raise
        logger.warning("oracle partitions guarded owner=%s table=%s", owner, name, exc_info=True)
        return (), False


def _owner_objects(
    conn: Connection,
    inspector: Inspector,
    owner: str,
    table_allowlist: tuple[str, ...] | None,
) -> list[tuple[str, ReflectedKind, SynonymTarget | None]]:
    """(name, kind, synonym) rows for one owner, allowlist-filtered."""
    from inquest.runtime.db import ReflectedKind, allowlist_wants

    tables = sorted(inspector.get_table_names(schema=owner))
    views, _ = _read_names(conn, _VIEWS_SQL, owner, what="views")
    mviews, _ = _read_names(conn, _MVIEWS_SQL, owner, what="mviews")
    synonyms, _ = _read_synonyms(conn, owner)
    objects: list[tuple[str, ReflectedKind, SynonymTarget | None]] = [
        (name, ReflectedKind.TABLE, None) for name in tables
    ]
    objects.extend((name, ReflectedKind.VIEW, None) for name in views)
    objects.extend((name, ReflectedKind.MATERIALIZED_VIEW, None) for name in mviews)
    objects.extend((target.name, ReflectedKind.SYNONYM, target) for target in synonyms)
    if table_allowlist is None:
        return objects
    return [
        (name, kind, synonym)
        for name, kind, synonym in objects
        if allowlist_wants(table_allowlist, owner, name)
    ]


def _columns_for(
    inspector: Inspector, owner: str, name: str
) -> tuple[tuple[ReflectedColumn, ...], bool]:
    """Columns with LONG coerced. (columns, ok): False means guarded."""
    from inquest.runtime.db import ReflectedColumn

    def _read() -> tuple[ReflectedColumn, ...]:
        return tuple(
            ReflectedColumn(
                name=str(column["name"]),
                data_type=_coerce_long(str(column["type"])),
                nullable=bool(column.get("nullable", True)),
            )
            for column in inspector.get_columns(name, schema=owner)
        )

    empty: tuple[ReflectedColumn, ...] = ()
    columns, ok = _guarded(_read, empty, owner=owner, name=name, what="columns")
    return columns, ok


def _pk_for(inspector: Inspector, owner: str, name: str) -> tuple[tuple[str, ...], bool]:
    """Primary key. (key, ok): views often guard here; that is expected."""

    def _read() -> tuple[str, ...]:
        return tuple(inspector.get_pk_constraint(name, schema=owner).get("constrained_columns", ()))

    empty: tuple[str, ...] = ()
    return _guarded(_read, empty, owner=owner, name=name, what="pk")


def _fks_for(inspector: Inspector, owner: str, name: str) -> tuple[tuple[ForeignKeyRef, ...], bool]:
    """Foreign keys. (edges, ok): views often guard here; that is expected."""

    empty: tuple[ForeignKeyRef, ...] = ()

    def _read() -> tuple[ForeignKeyRef, ...]:
        return tuple(
            ForeignKeyRef(
                columns=tuple(fk.get("constrained_columns", ())),
                ref_table=str(fk.get("referred_table", "")),
                ref_columns=tuple(fk.get("referred_columns", ())),
            )
            for fk in inspector.get_foreign_keys(name, schema=owner)
        )

    return _guarded(_read, empty, owner=owner, name=name, what="fks")


def _reflect_one(
    conn: Connection,
    inspector: Inspector,
    owner: str,
    name: str,
    kind: ReflectedKind,
    synonym: SynonymTarget | None,
    count_timeout_s: float | None,
    counts_open: bool,
    deadline: float | None,
    partition_slice_limit: int,
) -> tuple[ReflectedTable | None, bool]:
    """Reflect one object. Never raises except on auth death or vanished tables.

    Returns (table, counts_open): None only when the table vanished mid-scan.
    counts_open flips False once the global budget is spent; later tables
    record TIMEOUT without attempting counts.
    """
    from inquest.runtime.db import (
        ORACLE_TEMPORAL_TYPES,
        FailureStage,
        ReflectedKind,
        ReflectedTable,
        TableOutcome,
        classify_event_time,
        select_recent_partitions,
    )

    if kind is ReflectedKind.SYNONYM:
        assert synonym is not None
        refers_to = None
        if synonym.target_owner and synonym.target_name and not synonym.db_link:
            refers_to = f"{synonym.target_owner}.{synonym.target_name}"
        return (
            ReflectedTable(name=name, schema_name=owner, kind=kind, refers_to=refers_to),
            counts_open,
        )

    countable_kinds = (ReflectedKind.TABLE, ReflectedKind.MATERIALIZED_VIEW)
    try:
        columns, columns_ok = _columns_for(inspector, owner, name)
        if kind in countable_kinds:
            pk, pk_ok = _pk_for(inspector, owner, name)
            fks, fks_ok = _fks_for(inspector, owner, name)
        else:
            # Views carry no key metadata to fetch; attempting the calls would
            # only record expected driver variance as degradation.
            pk, fks, pk_ok, fks_ok = (), (), True, True
    except NoSuchTableError:
        logger.warning(
            "oracle table vanished mid-scan table=%s",
            bounded(f"{owner}.{name}"),
            exc_info=True,
        )
        return None, counts_open
    degraded = not (columns_ok and pk_ok and fks_ok)
    event_time = classify_event_time(columns, ORACLE_TEMPORAL_TYPES)

    row_count: int | None = None
    event_max: str | None = None
    partitions: tuple[TablePartition, ...] = ()
    outcome = TableOutcome.GUARDED if degraded else TableOutcome.OK
    # First non-OK step wins: the retry replays from the earliest degradation.
    stage: FailureStage | None = FailureStage.STRUCTURE if degraded else None

    if count_timeout_s is None:
        return (
            ReflectedTable(
                name=name,
                schema_name=owner,
                kind=kind,
                columns=columns,
                primary_key=pk,
                foreign_keys=fks,
                event_time_column=event_time,
                outcome=outcome,
                failure_stage=stage,
            ),
            counts_open,
        )
    if kind not in countable_kinds:
        # Views skip counts by design; SKIPPED stays out of the failure ledger.
        outcome = _combine_outcomes(outcome, TableOutcome.SKIPPED)
        return (
            ReflectedTable(
                name=name,
                schema_name=owner,
                kind=kind,
                columns=columns,
                primary_key=pk,
                foreign_keys=fks,
                event_time_column=event_time,
                outcome=outcome,
                failure_stage=stage,
            ),
            counts_open,
        )
    eff: float | None = count_timeout_s
    if deadline is not None:
        remaining = deadline - monotonic()
        if remaining <= 0:
            counts_open = False
        else:
            eff = min(count_timeout_s, remaining)
    if not counts_open or eff is None or eff <= 0:
        counts_open = False
        outcome = _combine_outcomes(outcome, TableOutcome.TIMEOUT)
        if stage is None:
            stage = FailureStage.COUNTS
        return (
            ReflectedTable(
                name=name,
                schema_name=owner,
                kind=kind,
                columns=columns,
                primary_key=pk,
                foreign_keys=fks,
                event_time_column=event_time,
                outcome=outcome,
                failure_stage=stage,
            ),
            counts_open,
        )

    parts, parts_ok = _read_partitions(conn, owner, name)
    if not parts_ok:
        outcome = _combine_outcomes(outcome, TableOutcome.GUARDED)
        if stage is None:
            stage = FailureStage.PARTITIONS
    partitions = parts
    restore = _try_call_timeout(conn, eff)
    try:
        if parts and partition_slice_limit > 0:
            slices = select_recent_partitions(parts, partition_slice_limit)
            sub_deadline = monotonic() + eff
            total: int | None = 0
            for part in slices:
                slice_remaining = sub_deadline - monotonic()
                if slice_remaining <= 0:
                    outcome = _combine_outcomes(outcome, TableOutcome.TIMEOUT)
                    total = None
                    break

                def run_slice_count(p: TablePartition = part) -> object:
                    return conn.execute(
                        text(
                            f"SELECT COUNT(*) FROM {_ident(owner)}.{_ident(name)}"
                            f" PARTITION ({_ident(p.name)})"
                        )
                    ).scalar()

                slice_count, slice_outcome = count_exact_table(
                    run_slice_count, min(eff, slice_remaining)
                )
                outcome = _combine_outcomes(outcome, slice_outcome)
                if slice_outcome is not TableOutcome.OK and stage is None:
                    stage = FailureStage.COUNTS
                if slice_count is None or total is None:
                    total = None
                    break
                total += slice_count
            row_count = total
        else:

            def run_full_count() -> object:
                return conn.execute(
                    text(f"SELECT COUNT(*) FROM {_ident(owner)}.{_ident(name)}")
                ).scalar()

            row_count, count_outcome = count_exact_table(run_full_count, eff)
            outcome = _combine_outcomes(outcome, count_outcome)
            if count_outcome is not TableOutcome.OK and stage is None:
                stage = FailureStage.COUNTS
        if event_time is not None:

            def run_max_probe() -> object:
                return conn.execute(
                    text(f"SELECT MAX({_ident(event_time)}) FROM {_ident(owner)}.{_ident(name)}")
                ).scalar()

            probed, probe_outcome = probe_event_time_max(run_max_probe, eff)
            outcome = _combine_outcomes(outcome, probe_outcome)
            if probe_outcome is not TableOutcome.OK and stage is None:
                stage = FailureStage.EVENT_PROBE
            event_max = probed
    except Exception as exc:
        if _is_auth_fatal(exc):
            raise
        logger.error("oracle counts guarded owner=%s table=%s", owner, name, exc_info=True)
        outcome = _combine_outcomes(outcome, TableOutcome.GUARDED)
        if stage is None:
            stage = FailureStage.COUNTS
        row_count, event_max = None, None
    finally:
        restore()
    return (
        ReflectedTable(
            name=name,
            schema_name=owner,
            kind=kind,
            columns=columns,
            primary_key=pk,
            foreign_keys=fks,
            row_count=row_count,
            event_time_column=event_time,
            event_time_max=event_max,
            partitions=partitions,
            outcome=outcome,
            failure_stage=stage,
        ),
        counts_open,
    )


def _resolve_synonyms(tables: list[ReflectedTable]) -> None:
    """Point synonym nodes at their bases. Unresolved or remote bases stay GUARDED."""
    from inquest.runtime.db import FailureStage, ReflectedKind, TableOutcome

    index = {((t.schema_name or "").casefold(), t.name.casefold()) for t in tables}
    for position, table in enumerate(tables):
        if table.kind is not ReflectedKind.SYNONYM:
            continue
        resolved = False
        if table.refers_to is not None:
            parts = table.refers_to.split(".")
            if len(parts) == 2:
                resolved = (parts[0].casefold(), parts[1].casefold()) in index
        if not resolved:
            tables[position] = table.model_copy(
                update={
                    "outcome": TableOutcome.GUARDED,
                    "failure_stage": FailureStage.SYNONYM_RESOLVE,
                }
            )


def reflect_oracle_sync(
    source: DatasourceRef,
    table_allowlist: tuple[str, ...] | None = None,
    *,
    count_timeout_s: float | None = None,
    count_budget_s: float | None = None,
    partition_slice_limit: int = 8,
) -> list[ReflectedTable]:
    """Reflect an Oracle catalog. Sync driver; always runs on the blocking bridge.

    Counts, event probes, and partition reads run only when count_timeout_s is
    set; without it the walk is structure-only. Tables and materialized views
    count; views and synonyms never do.
    """
    from inquest.runtime.db import _inspector

    engine = create_oracle_engine(source.dsn.get_secret_value())
    try:
        with engine.connect() as conn:
            inspector = _inspector(conn)
            owners = _owners(inspector, source.namespace)
            deadline = (
                monotonic() + count_budget_s
                if count_timeout_s is not None and count_budget_s is not None
                else None
            )
            counts_open = count_timeout_s is not None
            tables: list[ReflectedTable] = []
            for owner in owners:
                for name, kind, synonym in _owner_objects(conn, inspector, owner, table_allowlist):
                    table, counts_open = _reflect_one(
                        conn,
                        inspector,
                        owner,
                        name,
                        kind,
                        synonym,
                        count_timeout_s,
                        counts_open,
                        deadline,
                        partition_slice_limit,
                    )
                    if table is not None:
                        tables.append(table)
            _resolve_synonyms(tables)
            return tables
    finally:
        engine.dispose()


__all__ = ["reflect_oracle_sync"]
