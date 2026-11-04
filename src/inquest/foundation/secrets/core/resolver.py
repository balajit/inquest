"""Ordered resolution. First hit wins; absence raises; miswiring raises."""

from __future__ import annotations

from collections.abc import Mapping

from pydantic import SecretStr

from inquest.foundation.logging import get_logger
from inquest.foundation.secrets.config import SecretsConfig
from inquest.foundation.secrets.core.errors import SecretNotConfigured, SecretNotFound
from inquest.foundation.secrets.core.refs import SecretRef
from inquest.foundation.secrets.interface import SecretStore

logger = get_logger(__name__)


class ChainResolver:
    """Try stores in order. Fail-closed on unknown names and total absence."""

    def __init__(
        self, config: SecretsConfig, stores: Mapping[str, SecretStore] | None = None
    ) -> None:
        ordered: list[SecretStore] = []
        available = dict(stores or {})
        for name in config.chain:
            store = available.get(name)
            if store is None:
                logger.error("secret store miswired name=%s", name)
                raise SecretNotConfigured(f"unknown secret store in chain: {name}")
            ordered.append(store)
        self._stores = tuple(ordered)

    @property
    def stores(self) -> tuple[SecretStore, ...]:
        """The ordered stores. Introspection only."""
        return self._stores

    def resolve(self, ref: SecretRef) -> SecretStr:
        """Return the first hit or raise SecretNotFound. Values never logged."""
        for store in self._stores:
            found = store.fetch(ref)
            if found is not None:
                return found
        logger.warning("secret not found key=%s stores=%d", ref.key, len(self._stores))
        raise SecretNotFound(ref.key)


def resolve_secret(ref: SecretRef, resolver: ChainResolver) -> SecretStr:
    """Functional alias for one-shot resolution."""
    return resolver.resolve(ref)
