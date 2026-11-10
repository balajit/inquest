"""Repository registry values. Tenant-owned onboarding capture, frozen.

A RepositoryDetails row is the onboarding-captured source of truth for one
repo: curated identity (name, services, datasources, owns, aliases,
summary, responsibilities, workflows) plus mined connections (external
services with evidence). Secrets never belong here; callers redact before
constructing.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

_MAX_SUMMARY_WORDS = 50
"""Word cap on summary, whitespace-split. Responsibilities and workflows are
unbounded at the model: the 100-token-per-repo prompt budget truncates them
at render time, never here."""


class ServiceConnection(BaseModel):
    """One outbound dependency edge. Unresolved stays explicit, never guessed."""

    model_config = ConfigDict(frozen=True)

    from_repo_root: str = Field(min_length=1, description="Owning repo anchor.")
    to_qualified: str | None = Field(
        default=None, description="Fully-qualified callee when the corpus proves it."
    )
    to_logical: str = Field(min_length=1, description="Client, bean, or config-key name.")
    via: str = Field(min_length=1, description="How the edge was found.")
    paths: tuple[str, ...] = Field(default=(), description="Invoked paths, if any.")
    status: Literal["RESOLVED", "UNRESOLVED"] = Field(
        description="RESOLVED only when the target repo is proven."
    )
    reason: str = Field(default="", description="Why unresolved, or resolution note.")
    evidence: dict[str, object] = Field(
        default_factory=dict, description="Config keys, spans, redacted values."
    )

    @field_validator("from_repo_root", "to_logical", "via", mode="before")
    @classmethod
    def _strip_required(cls, value: object) -> object:
        """Strip identity strings so blank-ish inputs fail min_length honestly."""
        if isinstance(value, str):
            return value.strip()
        return value


class RepositoryDetails(BaseModel):
    """Onboarding capture for one repo. Curated identity plus mined connections."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str = Field(min_length=1, description="Owning tenant, always enforced.")
    repo_root: str = Field(min_length=1, description="Checkout anchor.")
    name: str = Field(min_length=1, description="Display name.")
    kind: Literal["service", "library"] = Field(
        default="library",
        description="Library unless routes prove a hosted service.",
    )
    services: tuple[str, ...] = Field(
        default=(), description="Services hosted here; empty is proven-empty, never missing."
    )
    provides: tuple[str, ...] = Field(
        default=(), description="Library coordinates (group:artifact, npm name, module path)."
    )
    external_services: tuple[ServiceConnection, ...] = Field(
        default=(), description="Outbound edges, resolved or explicitly unresolved."
    )
    datasources: tuple[str, ...] = Field(
        default=(), description="Gateway scope keys for those services; empty is proven-empty."
    )
    datasource_schemas: dict[str, list[str]] = Field(
        default_factory=dict,
        description="Datasource id to repo-touched schemas. Mined provisional, adopted curated.",
    )
    ignored_findings: tuple[str, ...] = Field(
        default=(),
        description="Finding codes the author explicitly ignored for this repo.",
    )
    owns: tuple[str, ...] = Field(
        default=(), description="Owned nouns: tables, queues, API prefixes."
    )
    exposed_paths: tuple[str, ...] = Field(
        default=(), description="Served route templates captured from boundary extraction."
    )
    aliases: tuple[str, ...] = Field(
        default=(), description="Curated alternate names; asserted, never mined."
    )
    summary: str = Field(
        default="",
        description="What the repo does, max 50 words; the router ranks on this.",
    )
    responsibilities: str = Field(
        default="", description="What the repo owns operationally, curated, never mined."
    )
    workflows: str = Field(
        default="", description="Key transactional flows it handles, curated, never mined."
    )
    inventory_digest: str = Field(default="", description="Digest of the router-facing projection.")
    registry_digest: str = Field(
        default="", description="Digest of the full details including connections."
    )
    source_revision: str = Field(default="", description="Pinned revision captured.")
    evidence: dict[str, object] = Field(
        default_factory=dict, description="Capture provenance, redacted."
    )

    @field_validator("repo_root", mode="before")
    @classmethod
    def _normalize_repo_root(cls, value: object) -> object:
        """Normalize the natural-key anchor: trim, drop ./ prefix, drop trailing slash."""
        if not isinstance(value, str):
            return value
        text = value.strip()
        while text.startswith("./"):
            text = text[2:].strip()
        while len(text) > 1 and text.endswith("/"):
            text = text[:-1].strip()
        return text

    @field_validator("name", mode="before")
    @classmethod
    def _strip_name(cls, value: object) -> object:
        """Strip display names so whitespace-only names fail min_length honestly."""
        if isinstance(value, str):
            return value.strip()
        return value

    @field_validator(
        "services", "datasources", "provides", "owns", "aliases", "exposed_paths", mode="before"
    )
    @classmethod
    def _reject_blank_entries(cls, value: object) -> object:
        """Reject blank service, datasource, provides, owns, and alias entries."""
        if isinstance(value, (list, tuple)):
            cleaned = [item.strip() if isinstance(item, str) else item for item in value]
            if any(isinstance(item, str) and not item for item in cleaned):
                raise ValueError("blank entry")
            return cleaned
        return value

    @field_validator("datasource_schemas", mode="before")
    @classmethod
    def _normalize_datasource_schemas(cls, value: object) -> object:
        """Strip datasource ids and schemas. Blank ids or schemas fail closed."""
        if not isinstance(value, dict):
            return value
        normalized: dict[str, list[str]] = {}
        for raw_id, raw_schemas in value.items():
            datasource_id = raw_id.strip() if isinstance(raw_id, str) else ""
            if not datasource_id:
                raise ValueError("blank datasource id")
            schemas = raw_schemas if isinstance(raw_schemas, (list, tuple)) else [raw_schemas]
            cleaned = [str(item).strip() for item in schemas]
            if any(not item for item in cleaned):
                raise ValueError("blank schema entry")
            normalized[datasource_id] = sorted(set(cleaned))
        return normalized

    @field_validator("ignored_findings", mode="before")
    @classmethod
    def _normalize_ignored_findings(cls, value: object) -> object:
        """Strip ignored finding codes. Blank codes fail closed."""
        if isinstance(value, (list, tuple)):
            cleaned = [item.strip() if isinstance(item, str) else item for item in value]
            if any(isinstance(item, str) and not item for item in cleaned):
                raise ValueError("blank entry")
            return cleaned
        return value

    @field_validator("summary", mode="before")
    @classmethod
    def _cap_summary_words(cls, value: object) -> object:
        """Strip and fail closed over 50 whitespace-split words."""
        if not isinstance(value, str):
            return value
        text = value.strip()
        word_count = len(text.split())
        if word_count > _MAX_SUMMARY_WORDS:
            raise ValueError(f"summary exceeds {_MAX_SUMMARY_WORDS} words (got {word_count})")
        return text


class RepositoryRegistry(BaseModel):
    """Tenant-owned registry. One entry per repo_root, digest-pinned."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str = Field(min_length=1, description="Owning tenant, always enforced.")
    repositories: tuple[RepositoryDetails, ...] = Field(
        default=(), description="One entry per repo, in repo_root order."
    )
    digest: str = Field(default="", description="Digest over the ordered entries.")


class TransientTypeObservation(BaseModel):
    """One discovered custom type, pinned to the corpus digest that produced it."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str = Field(min_length=1, description="Owning tenant, always enforced.")
    repo_root: str = Field(min_length=1, description="Checkout anchor.")
    corpus_digest: str = Field(min_length=1, description="Corpus that produced this.")
    type_name: str = Field(min_length=1, description="Fully-qualified custom type.")
    kind: Literal["endpoint_wired", "subtype", "delegating_wrapper"] = Field(
        description="How the type was promoted."
    )
    delegate_target: str | None = Field(
        default=None, description="Single client target, wrappers only."
    )
    evidence: dict[str, object] = Field(
        default_factory=dict, description="Declaring file, line, keys; redacted."
    )
    discovered_pass: int = Field(ge=0, description="Fixpoint pass that promoted it.")


__all__ = [
    "RepositoryDetails",
    "RepositoryRegistry",
    "ServiceConnection",
    "TransientTypeObservation",
]
