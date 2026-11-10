"""Runtime settings. Hosts and ceilings; secrets stay SecretStr."""

from pydantic import Field, SecretStr
from pydantic_settings import SettingsConfigDict

from inquest.foundation.config import InquestBaseSettings


class RuntimeConfig(InquestBaseSettings):
    """Frozen settings for runtime adapters. One env namespace only."""

    model_config = SettingsConfigDict(env_prefix="INQUEST_RUNTIME_", frozen=True, extra="forbid")

    hosts: str = Field(
        default="http://localhost:9200",
        min_length=1,
        description="Comma-separated search hosts, e.g. http://localhost:9200.",
    )
    api_key: SecretStr | None = Field(
        default=None, description="Search API key when the cluster requires one."
    )
    index_prefix: str = Field(
        default="logs-", min_length=1, description="Prefix before tenant-scoped log indices."
    )
    request_timeout_s: float = Field(
        default=5.0, gt=0.0, description="Per-request deadline for log searches."
    )
    max_limit: int = Field(default=200, ge=1, description="Ceiling for one log search page.")
    max_window: int = Field(
        default=1000, ge=1, description="Ceiling for offset plus limit per search."
    )
    db_timeout_s: float = Field(
        default=10.0, gt=0.0, description="Per-attempt deadline for catalog reflection."
    )
    max_tables: int = Field(default=2000, ge=1, description="Ceiling on captured tables.")
    catalog_max_age_s: float = Field(
        default=3600.0, ge=0.0, description="Reuse a snapshot newer than this."
    )
    count_timeout_s: float = Field(
        default=30.0, gt=0.0, description="Per-table budget for bounded counts and probes."
    )
    count_budget_s: float = Field(
        default=300.0, gt=0.0, description="Global budget for one capture's counts and probes."
    )
    count_partition_slices: int = Field(
        default=8, ge=1, description="Newest partitions counted per partitioned table."
    )


class DiagnosticQueryConfig(InquestBaseSettings):
    """Frozen settings for diagnostic SQL. Timeouts and attempt budgets only.

    No spend or cost gating lives here: the ledger records rows and elapsed
    time fail-open. Retries are bounded liveness guards, never a budget.
    """

    model_config = SettingsConfigDict(
        env_prefix="INQUEST_RUNTIME_QUERY_", frozen=True, extra="forbid"
    )

    timeout_s: float = Field(
        default=30.0, gt=0.0, description="Per-attempt deadline for one MCP query call."
    )
    max_attempts: int = Field(
        default=5, ge=1, description="Total tries per planned query, first attempt included."
    )
    row_limit: int = Field(
        default=100, ge=1, description="Ceiling on rows kept from one query result."
    )
    max_bytes: int = Field(
        default=262144, ge=1, description="Ceiling on the JSON payload kept from one result."
    )
    max_queries_per_pull: int = Field(
        default=4, ge=1, description="Ceiling on planned queries per evidence pull."
    )
    base_delay_s: float = Field(
        default=0.5, ge=0.0, description="First backoff step between attempts."
    )
    jitter_s: float = Field(
        default=0.5, ge=0.0, description="Uniform jitter added per backoff sleep."
    )
    retry_after_cap_s: float = Field(
        default=30.0, ge=0.0, description="Cap on honored Retry-After hints."
    )
