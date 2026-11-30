"""Database chain upgrades. Both chains to head, explicit and logged.

Serve calls upgrade_chains_to_head() at boot before create_all: fresh
estates build entirely through migrations, stamped estates no-op on the
version check. Failures raise; the caller decides whether boot continues.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from alembic import command
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.engine import Connection
from sqlalchemy.engine.reflection import Inspector

from inquest.foundation.logging import get_logger
from inquest.foundation.persistence import DatabaseName, EnginePool
from inquest.foundation.telemetry import timed, traced

logger = get_logger(__name__)

_CHAINS: tuple[tuple[str, str], ...] = (
    ("metadata", "INQUEST_PERSISTENCE_METADATA_DSN"),
    ("investigations", "INQUEST_PERSISTENCE_INVESTIGATIONS_DSN"),
)
"""Chain name plus the env var its env.py reads the DSN from."""


def chain_config(chain: str) -> Config:
    """Alembic config for one chain. Unknown chains fail closed."""
    from pathlib import Path

    root = Path(__file__).resolve().parent / "migrations" / chain
    if chain not in {name for name, _ in _CHAINS} or not (root / "env.py").is_file():
        raise ValueError(f"unknown migration chain: {chain}")
    cfg = Config()
    cfg.set_main_option("script_location", str(root))
    return cfg


def upgrade_chains_to_head() -> None:
    """Upgrade every chain to its head. One logged landmark per chain."""
    logger.debug("database upgrade requested chains=%d", len(_CHAINS))
    for chain, _ in _CHAINS:
        cfg = chain_config(chain)
        heads = ScriptDirectory.from_config(cfg).get_heads()
        command.upgrade(cfg, "head")
        logger.info(
            "database chain upgraded chain=%s head=%s",
            chain,
            ",".join(heads),
        )


def _pending_revisions(
    script: ScriptDirectory, current: tuple[str, ...], heads: tuple[str, ...]
) -> list[str]:
    """Revisions between the stamp and each head, oldest first.

    walk_revisions yields head-first including the base bound, so the walk
    stops at the first stamped revision and the collected tail reverses.
    Single-head chains are the norm; multi-head merges dedupe by revision.
    """
    stamped = set(current)
    ordered: list[str] = []
    for head in heads:
        for revision in script.walk_revisions(base="base", head=head):
            if revision.revision in stamped:
                break
            if revision.revision not in ordered:
                ordered.append(revision.revision)
    ordered.reverse()
    return ordered


def compare_metadata(
    tables: Mapping[str, Sequence[str]], model_tables: Mapping[str, Sequence[str]]
) -> list[str]:
    """Model tables/columns absent in the database. Pure; no I/O.

    One direction only: tables or columns the models declare but the
    database lacks. Extra database tables are legacy, never drift.
    """
    findings: list[str] = []
    for name, columns in model_tables.items():
        have = tables.get(name)
        if have is None:
            findings.append(f"table {name} absent in database")
            continue
        have_set = set(have)
        missing = [column for column in columns if column not in have_set]
        if missing:
            findings.append(f"table {name} missing column(s) {', '.join(missing)} in database")
    return findings


def _chain_drift(chain: str, sync_conn: Connection) -> list[str]:
    """Drift lines for one chain: pending revisions plus model gaps.

    Fresh estates (no version table, no model tables) stay silent: the
    upgrade plus create_all that follows owns them. Anything else names
    the stamp, the pending revisions, and every model table or column
    the database lacks.
    """
    from inquest.foundation.persistence.core.base import InvestigationsBase, MetadataBase

    bases = {"metadata": MetadataBase, "investigations": InvestigationsBase}
    cfg = chain_config(chain)
    script = ScriptDirectory.from_config(cfg)
    heads = tuple(script.get_heads())
    inspector = sa_inspect(sync_conn)
    # Alembic's default version table; env.py files do not rename it.
    if not inspector.has_table("alembic_version"):
        model_tables = {
            name: [column.name for column in table.columns]
            for name, table in bases[chain].metadata.tables.items()
        }
        present = [name for name in model_tables if inspector.has_table(name)]
        if not present:
            return []
        lines = [f"chain {chain} has tables but no version stamp"]
        lines.extend(compare_metadata(_live_tables(inspector), model_tables))
        return lines
    current = tuple(MigrationContext.configure(sync_conn).get_current_heads())
    pending = _pending_revisions(script, current, heads)
    lines = []
    if pending:
        stamped = ",".join(current) if current else "unstamped"
        lines.append(
            f"chain {chain} stamped at {stamped}, "
            f"{len(pending)} revision(s) pending to head {','.join(heads)}: "
            f"{', '.join(pending)}"
        )
    model_tables = {
        name: [column.name for column in table.columns]
        for name, table in bases[chain].metadata.tables.items()
    }
    lines.extend(compare_metadata(_live_tables(inspector), model_tables))
    return lines


def _live_tables(inspector: Inspector) -> dict[str, list[str]]:
    """Table-to-columns mapping from an inspector. Kept separate for testing."""
    tables: dict[str, list[str]] = {}
    for name in inspector.get_table_names():
        tables[name] = [column["name"] for column in inspector.get_columns(name)]
    return tables


@traced("foundation.persistence.migration.describe_drift")
@timed("foundation.persistence.migration.describe_drift")
async def describe_drift(pool: EnginePool) -> list[str]:
    """Drift lines across both chains. Best effort; never raises.

    Dev boot calls this before upgrading (loud warning when the stamp has
    fallen behind the models) and after an upgrade failure (the report rides
    the boot error instead of a bare traceback). Inspection failures degrade
    to a single unavailable line rather than masking the original error.
    """
    try:
        lines: list[str] = []
        for chain, _ in _CHAINS:
            engine = pool.engine(DatabaseName(chain))
            async with engine.begin() as conn:
                lines.extend(await conn.run_sync(_collect_chain, chain))
        return lines
    except Exception as exc:
        logger.debug("drift check unavailable: %s", type(exc).__name__, exc_info=True)
        return [f"drift check unavailable: {type(exc).__name__}"]


def _collect_chain(sync_conn: Connection, chain: str) -> list[str]:
    """run_sync adapter: one chain's drift lines on a sync connection."""
    return _chain_drift(chain, sync_conn)


__all__ = ["chain_config", "compare_metadata", "describe_drift", "upgrade_chains_to_head"]
