"""Envelope primitives. Bytes in, bytes out; keys never logged, never stored here."""

from __future__ import annotations

from cryptography.fernet import Fernet, InvalidToken

from inquest.foundation.logging import get_logger

logger = get_logger(__name__)


class SealedBoxError(ValueError):
    """Decryption failed. Carries no key material and no plaintext."""


def new_key() -> bytes:
    """Mint one data key. Caller owns storage; this function only mints."""
    return Fernet.generate_key()


def seal(plaintext: bytes, key: bytes) -> bytes:
    """Encrypt with the given key. Empty plaintext refuses, never stores."""
    if not plaintext:
        raise ValueError("refusing to seal empty plaintext")
    return Fernet(key).encrypt(plaintext)


def unseal(ciphertext: bytes, key: bytes) -> bytes:
    """Decrypt with the given key. Failures are typed, never partial."""
    try:
        return Fernet(key).decrypt(ciphertext)
    except InvalidToken as exc:
        logger.warning("sealed box open failed", exc_info=True)
        raise SealedBoxError("sealed box open failed") from exc


__all__ = ["SealedBoxError", "new_key", "seal", "unseal"]
