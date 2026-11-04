"""Frozen settings base. Every component config inherits this pattern."""

from __future__ import annotations

from typing import Self

from pydantic import ValidationError
from pydantic_settings import BaseSettings, SettingsConfigDict


class SettingsBootError(RuntimeError):
    """Raised at boot when settings are missing or malformed. No values carried."""

    def __init__(self, settings_name: str, reasons: tuple[str, ...]) -> None:
        super().__init__(f"{settings_name} failed boot validation: {'; '.join(reasons)}")
        self.settings_name = settings_name
        self.reasons = reasons


class InquestBaseSettings(BaseSettings):
    """Frozen base for all Inquest settings.

    Subclasses declare only their own ``INQUEST_<NAME>_*`` fields and set
    ``env_prefix`` accordingly. Instances are immutable and forbid extras
    so misspelled variables fail fast instead of silently ignored.
    """

    model_config = SettingsConfigDict(frozen=True, extra="forbid")

    @classmethod
    def from_env(cls) -> Self:
        """Load from the environment, failing fast with redacted reasons."""
        try:
            return cls()
        except ValidationError as exc:
            locs = (".".join(map(str, err["loc"])) or "<root>" for err in exc.errors())
            raise SettingsBootError(cls.__name__, tuple(sorted(set(locs)))) from None
