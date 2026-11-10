"""Kettle ETL connection mining. Names and hosts, never credentials.

.ktr/.kjb files declare shared database connections with name, type,
server, and database fields alongside credentials. Only the routing facts
come out: usernames, passwords, and attributes stay unread.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from inquest.foundation.logging import get_logger
from inquest.foundation.telemetry import timed, traced

logger = get_logger(__name__)

_MAX_KETTLE_BYTES = 131072
"""Per-file read cap. Larger jobs are skipped, not truncated."""

_MAX_KETTLE_FILES = 32
"""Job files per checkout. Counted, never all of them."""


class KettleConnection(BaseModel):
    """One shared connection in a Kettle job. Routing facts only."""

    model_config = ConfigDict(frozen=True)

    name: str = Field(min_length=1, description="Connection name jobs reference.")
    type: str = Field(default="", description="Database type: Oracle, PostgreSQL, ...")
    server: str = Field(default="", description="Host; never a credential.")
    database: str = Field(default="", description="Database or service name.")
    source_path: str = Field(min_length=1, description="Repo-relative job path.")


def _text(element: ET.Element | None) -> str:
    """Child text stripped, or empty when absent."""
    if element is None or element.text is None:
        return ""
    return element.text.strip()


@traced("code.kettle.connections")
@timed("code.kettle.connections")
def parse_kettle_connections(root: Path) -> tuple[KettleConnection, ...]:
    """Collect shared connections from Kettle jobs under root."""
    logger.debug("kettle connection discovery requested root=%s", root.name)
    connections: list[KettleConnection] = []
    files_read = 0
    try:
        candidates = sorted(root.rglob("*"))
    except OSError:
        logger.debug("kettle walk failed root=%s", root.name, exc_info=True)
        return ()
    for path in candidates:
        if not path.is_file() or path.suffix.lower() not in (".ktr", ".kjb"):
            continue
        if files_read >= _MAX_KETTLE_FILES:
            break
        try:
            if path.stat().st_size > _MAX_KETTLE_BYTES:
                continue
            tree = ET.parse(path)
            files_read += 1
        except (OSError, ET.ParseError):
            continue
        try:
            relative = str(path.relative_to(root))
        except ValueError:
            continue
        for element in tree.getroot().iter("connection"):
            try:
                name = _text(element.find("name"))
                if not name:
                    continue
                connections.append(
                    KettleConnection(
                        name=name,
                        type=_text(element.find("type")),
                        server=_text(element.find("server")),
                        database=_text(element.find("database")),
                        source_path=relative,
                    )
                )
            except (ValueError, AttributeError):
                continue
    logger.debug("kettle connections parsed root=%s connections=%d", root.name, len(connections))
    return tuple(connections)


__all__ = ["KettleConnection", "parse_kettle_connections"]
