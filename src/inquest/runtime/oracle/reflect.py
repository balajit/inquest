"""Oracle catalog reflection. Oracle specifics; generic shapes live in db.

The shared seam (request/result models, ports, capture orchestration, the
error taxonomy, and the inspector helper) stays in ``inquest.runtime.db``.
This module owns only what is Oracle-specific: owner enumeration, the sync
reflection walk, and per-call guard behavior. Parent types are imported for
typing only; the inspector helper is imported late because db dispatches to
this module (same precedent as the deferred db imports in diagnostics).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy.engine.reflection import Inspector
from sqlalchemy.exc import NoSuchTableError

from inquest.code_intel.model import ForeignKeyRef
from inquest.foundation.logging import bounded, get_logger
from inquest.runtime.oracle.engine import create_oracle_engine

if TYPE_CHECKING:
    from inquest.runtime.db import DatasourceRef, ReflectedTable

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


def reflect_oracle_sync(
    source: DatasourceRef, table_allowlist: tuple[str, ...] | None = None
) -> list[ReflectedTable]:
    """Reflect an Oracle catalog. Sync driver; always runs on the blocking bridge."""
    from inquest.runtime.db import (
        ReflectedColumn,
        ReflectedTable,
        _inspector,
        allowlist_wants,
    )

    engine = create_oracle_engine(source.dsn.get_secret_value())
    try:
        with engine.connect() as conn:
            inspector = _inspector(conn)
            owners = _owners(inspector, source.namespace)
            tables: list[ReflectedTable] = []
            for owner in owners:
                names = sorted(inspector.get_table_names(schema=owner))
                if table_allowlist is not None:
                    names = [
                        name for name in names if allowlist_wants(table_allowlist, owner, name)
                    ]
                for name in names:
                    try:
                        columns = tuple(
                            ReflectedColumn(
                                name=str(column["name"]),
                                data_type=str(column["type"]),
                                nullable=bool(column.get("nullable", True)),
                            )
                            for column in inspector.get_columns(name, schema=owner)
                        )
                        pk = tuple(
                            inspector.get_pk_constraint(name, schema=owner).get(
                                "constrained_columns", ()
                            )
                        )
                        fks = tuple(
                            ForeignKeyRef(
                                columns=tuple(fk.get("constrained_columns", ())),
                                ref_table=str(fk.get("referred_table", "")),
                                ref_columns=tuple(fk.get("referred_columns", ())),
                            )
                            for fk in inspector.get_foreign_keys(name, schema=owner)
                        )
                    except NoSuchTableError:
                        logger.warning(
                            "oracle table vanished mid-scan table=%s",
                            bounded(f"{owner}.{name}"),
                            exc_info=True,
                        )
                        continue
                    tables.append(
                        ReflectedTable(
                            name=name,
                            schema_name=owner,
                            columns=columns,
                            primary_key=pk,
                            foreign_keys=fks,
                        )
                    )
            return tables
    finally:
        engine.dispose()


__all__ = ["reflect_oracle_sync"]
