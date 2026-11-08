"""Oracle dialect surface. Engine, reflection, and error codes in one home.

Postgres reflection stays in ``inquest.runtime.db`` until it earns its own
``postgres/`` sibling; each dialect module owns its inspector helper so the
future split is a move, never an untangle.
"""

from inquest.runtime.oracle.engine import create_oracle_engine, oracle_tcps_connect_args
from inquest.runtime.oracle.errors import AUTH_ORACLE_CODES, oracle_code
from inquest.runtime.oracle.probe import select_one_sync
from inquest.runtime.oracle.reflect import reflect_oracle_sync

__all__ = [
    "AUTH_ORACLE_CODES",
    "create_oracle_engine",
    "oracle_code",
    "oracle_tcps_connect_args",
    "reflect_oracle_sync",
    "select_one_sync",
]
