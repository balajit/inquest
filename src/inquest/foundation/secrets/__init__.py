"""Secrets: resolution without persistence. Fail-closed, never logged."""

from inquest.foundation.secrets.config import SecretsConfig
from inquest.foundation.secrets.core.errors import SecretNotConfigured, SecretNotFound
from inquest.foundation.secrets.core.refs import SecretRef
from inquest.foundation.secrets.core.resolver import ChainResolver, resolve_secret
from inquest.foundation.secrets.core.stores import EnvStore, FileStore
from inquest.foundation.secrets.interface import SecretStore

__all__ = [
    "ChainResolver",
    "EnvStore",
    "FileStore",
    "SecretNotConfigured",
    "SecretNotFound",
    "SecretRef",
    "SecretStore",
    "SecretsConfig",
    "resolve_secret",
]
