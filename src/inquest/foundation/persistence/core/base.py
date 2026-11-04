"""One Base per database. Tables never cross chains by construction."""

from __future__ import annotations

from sqlalchemy.orm import DeclarativeBase


class MetadataBase(DeclarativeBase):
    """Metadata DB models: profiles, onboarding, reference corpora."""


class InvestigationsBase(DeclarativeBase):
    """Investigations DB models: runs, evidence, knowledge, findings, outbox."""
