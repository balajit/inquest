"""Evidence gateway value types. Requests in, qualified rows out, never shared.

An evidence row is a citable fact: which tenant it belongs to, which provider
family produced it, which datasource it came from, and a stable reference the
consumer can resolve. Qualification at this phase means tenant isolation plus
a grant check per row; per-provider verdict mapping is Wave C work.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field

from inquest.routing.model import ScopeHint
from inquest.runtime.config_store import ConfigDiff


class EvidenceSource(StrEnum):
    """Closed provider-family vocabulary. Adapters implement these per family."""

    CODE = "code"
    TABLE = "table"
    CATALOG = "catalog"
    CONFIG = "config"
    LOG = "log"
    ROW = "row"


class EvidenceRow(BaseModel):
    """One qualified row. Frozen; consumers cite ref, never the snippet."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str = Field(min_length=1, description="Owning tenant, always enforced.")
    source: EvidenceSource = Field(description="Provider family that produced the row.")
    datasource_id: str = Field(min_length=1, description="Owning datasource or repo scope.")
    ref: str = Field(min_length=1, description="Stable reference: path, index id, or table name.")
    snippet: str = Field(default="", description="Human-readable excerpt, never a secret.")
    score: float | None = Field(default=None, description="Rank score when the provider ranks.")


class MissedSource(BaseModel):
    """One provider family that yielded nothing, or a limitation on what it yielded.

    `partial` is a limitation marker, not an absence: rows were served but a
    pull postdated the incident timestamp, so currency is unproven.
    """

    model_config = ConfigDict(frozen=True)

    source: EvidenceSource = Field(description="Provider family that yielded nothing.")
    datasource_id: str = Field(default="", description="Datasource scoped out, if any.")
    reason: str = Field(
        default="empty",
        description="Closed vocab: empty, ungranted:<grant-reason>, unconfigured, "
        "truncated, partial (rows served but stale).",
    )


class EvidenceRequest(BaseModel):
    """One evidence pull. Owned by the gateway port, never shared across ports."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str = Field(min_length=1, description="Owning tenant, always enforced.")
    query: str = Field(default="", description="Free-text filter on ref and snippet.")
    sources: tuple[EvidenceSource, ...] | None = Field(
        default=None, description="Subset to consult. None means the gateway default order."
    )
    datasource_ids: tuple[str, ...] | None = Field(
        default=None, description="Scope to these datasources. None means all granted."
    )
    scope_hints: tuple[ScopeHint, ...] = Field(
        default=(), description="Preference order for fan-out. Never admissibility."
    )
    limit: int = Field(default=50, ge=1, description="Max rows kept after ranking.")


class EvidenceResult(BaseModel):
    """Ranked rows plus the misses, plus the config diff when computed.

    The compiler reads entries plus misses and ignores the diff; the loop
    hands the diff to the classifier. A missing diff means no golden, no
    store, or no configs — never an error.
    """

    model_config = ConfigDict(frozen=True)

    entries: tuple[EvidenceRow, ...] = Field(default=(), description="Best first.")
    total: int = Field(default=0, ge=0, description="Matches before paging.")
    truncated: bool = Field(default=False, description="True when ceilings cut the page.")
    limitation_code: str = Field(
        default="", description="Closed vocab: '' ok, 'truncated' when ceilings cut."
    )
    misses: tuple[MissedSource, ...] = Field(
        default=(), description="Per-family absence reasons, in consult order."
    )
    config_diff: ConfigDiff | None = Field(
        default=None, description="Golden-vs-current config flips, if computed."
    )

    @property
    def rows(self) -> int:
        """Rows in this page. Lets the retrieval ledger account cost."""
        return len(self.entries)

    @property
    def tokens(self) -> int:
        """Evidence rows cost no tokens. Present for ledger shape compatibility."""
        return 0


@runtime_checkable
class EvidenceGatewayPort(Protocol):
    """Pull qualified evidence rows. One page per call, grants enforced per row."""

    async def retrieve(self, request: EvidenceRequest) -> EvidenceResult:
        """Return ranked rows plus misses; empty scope yields empty rows, never an error."""
        ...


__all__ = [
    "EvidenceGatewayPort",
    "EvidenceRequest",
    "EvidenceResult",
    "EvidenceRow",
    "EvidenceSource",
    "MissedSource",
]
