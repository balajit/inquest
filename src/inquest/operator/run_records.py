"""Durable run records. Resume re-runs from what was already started.

Two handles, one pattern: a run row per attempt with a run_id natural
key, tenant_id predicate isolation (no new RLS), and forward-only state.
Sweep runs track estate reflection; clone runs track checkout builds.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class SweepRunRecord(BaseModel):
    """One datasource sweep attempt. Mutable state, immutable identity."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str = Field(min_length=1)
    datasource_id: str = Field(min_length=1)
    run_id: str = Field(min_length=1)
    configuration_key: str = Field(default="")
    state: str = Field(default="running")
    detail: str = Field(default="")
    owners_done: int = Field(default=0)
    owners_total: int = Field(default=0)
    tables_swept: int = Field(default=0)
    tables_refused: int = Field(default=0)
    failed_tables: int = Field(default=0)
    complete: bool = Field(default=False)
    truncated: bool = Field(default=False)
    idempotency_key: str = Field(default="")


class CloneRunRecord(BaseModel):
    """One repo clone attempt. Mutable state, immutable identity."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str = Field(min_length=1)
    repo_root: str = Field(min_length=1)
    branch: str = Field(default="")
    run_id: str = Field(min_length=1)
    remote_url: str = Field(default="")
    state: str = Field(default="queued")
    revision_sha: str = Field(default="")
    detail: str = Field(default="")
    attempt: int = Field(default=1)
    idempotency_key: str = Field(default="")


__all__ = ["CloneRunRecord", "SweepRunRecord"]
