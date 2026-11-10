"""Database chain upgrades. Both chains to head, explicit and logged.

Serve calls upgrade_chains_to_head() at boot before create_all: fresh
estates build entirely through migrations, stamped estates no-op on the
version check. Failures raise; the caller decides whether boot continues.
"""

from __future__ import annotations

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory

from inquest.foundation.logging import get_logger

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


__all__ = ["chain_config", "upgrade_chains_to_head"]
