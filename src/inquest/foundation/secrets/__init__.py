"""Secrets: resolution without persistence. Fail-closed, never logged."""

from inquest.foundation.secrets.bao import (
    BaoAuthFailed,
    BaoConfig,
    BaoError,
    BaoKvClient,
    BaoNotConfigured,
    BaoUnavailable,
)
from inquest.foundation.secrets.config import SecretsConfig
from inquest.foundation.secrets.core.crypto import SealedBoxError, new_key, seal, unseal
from inquest.foundation.secrets.core.db_store import DbSecretStore, StoredSecret
from inquest.foundation.secrets.core.errors import SecretNotConfigured, SecretNotFound
from inquest.foundation.secrets.core.refs import SecretRef
from inquest.foundation.secrets.core.resolver import ChainResolver, resolve_secret
from inquest.foundation.secrets.core.stores import EnvStore, FileStore
from inquest.foundation.secrets.interface import SecretStore

__all__ = [
    "BaoAuthFailed",
    "BaoConfig",
    "BaoError",
    "BaoKvClient",
    "BaoNotConfigured",
    "BaoUnavailable",
    "ChainResolver",
    "DbSecretStore",
    "EnvStore",
    "FileStore",
    "SealedBoxError",
    "SecretNotConfigured",
    "SecretNotFound",
    "SecretRef",
    "SecretStore",
    "SecretsConfig",
    "StoredSecret",
    "new_key",
    "resolve_secret",
    "seal",
    "unseal",
]
