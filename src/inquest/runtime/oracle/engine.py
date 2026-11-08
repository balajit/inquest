"""Oracle engine construction. TCPS translation lives with its dialect."""

from __future__ import annotations

from urllib.parse import parse_qsl, unquote, urlparse

from sqlalchemy import create_engine
from sqlalchemy.engine import Engine

_FALSE_STRINGS = frozenset({"0", "false", "no", "off"})
"""Closed falsy vocabulary for boolean DSN query flags. Anything else is true."""


def oracle_tcps_connect_args(dsn: str) -> dict[str, object] | None:
    """TCPS connect args for an Oracle DSN, or None for plain TCP.

    The SQLAlchemy oracle dialect builds a DESCRIPTION with PROTOCOL=TCP and
    ignores ?protocol=tcps beside it, so a TCPS listener resets the
    handshake. When the DSN query carries protocol=tcps, translate it into a
    real Easy Connect Plus TCPS descriptor plus driver kwargs: ssl_server_dn
    follows ssl_server_dn_match (default on; explicit falsy strings opt out
    for grid names whose certs never match the resolved address).
    Pure string work; never connects, never logs the password.
    """
    parts = urlparse(dsn)
    query = dict(parse_qsl(parts.query))
    if query.get("protocol", "tcp").lower() != "tcps":
        return None
    host = parts.hostname or ""
    port = parts.port or 1521
    service = parts.path.lstrip("/") or query.get("service_name", "")
    descriptor = f"tcps://{host}:{port}/{service}"
    args: dict[str, object] = {
        "dsn": descriptor,
        "user": unquote(parts.username or ""),
        "password": unquote(parts.password or ""),
    }
    if "ssl_server_dn_match" in query:
        args["ssl_server_dn_match"] = query["ssl_server_dn_match"].lower() not in _FALSE_STRINGS
    return args


def create_oracle_engine(dsn: str, **kwargs: object) -> Engine:
    """Create an Oracle sync engine, honoring ?protocol=tcps when present.

    Plain DSNs pass through to create_engine untouched. TCPS DSNs are
    rebuilt as oracle+oracledb:// with the descriptor and credentials as
    connect args, since the dialect cannot express TCPS from the URL alone.
    """
    tcps = oracle_tcps_connect_args(dsn)
    if tcps is None:
        return create_engine(dsn, **kwargs)
    existing = kwargs.get("connect_args")
    connect_args: dict[str, object] = dict(existing) if isinstance(existing, dict) else {}
    connect_args.update(tcps)
    kwargs["connect_args"] = connect_args
    return create_engine("oracle+oracledb://", **kwargs)


__all__ = ["create_oracle_engine", "oracle_tcps_connect_args"]
