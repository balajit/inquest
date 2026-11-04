"""Outbox envelope. Write the row in-transaction, deliver out-of-transaction."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field


class OutboxEnvelope(BaseModel):
    """One durable side effect waiting for its consumer. Idempotent by tenant+key."""

    model_config = ConfigDict(frozen=True)

    id: UUID = Field(default_factory=uuid4, description="Row identity.")
    tenant_id: str = Field(min_length=1, description="Owning tenant scope.")
    outbox_key: str = Field(min_length=1, description="Replay key, unique per tenant.")
    topic: str = Field(min_length=1, description="Consumer routing topic.")
    payload: dict[str, object] = Field(default_factory=dict, description="JSON payload.")
    created_at: datetime | None = Field(default=None, description="Set by the database.")
