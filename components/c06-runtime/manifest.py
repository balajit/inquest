"""C06 boundary manifest. Contract surface; logic lives in core_package."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ComponentManifest(BaseModel):
    """Frozen manifest. Verdicts and kinds change only with a plan note."""

    model_config = ConfigDict(frozen=True)

    id: str = Field(default="C06", description="Stable component id.")
    name: str = Field(default="runtime", description="Kebab-case name.")
    kind: str = Field(default="C", description="Kind-C gateway and facade.")
    owns_state: bool = Field(
        default=True,
        description="Owns exactly one table: the datasource catalog snapshot.",
    )
    core_package: str = Field(
        default="inquest.runtime", description="Implementation package owned by C06."
    )
    ports: tuple[str, ...] = Field(
        default=("LogSearchPort", "DatabaseCatalogPort"),
        description="Port names exposed in interface.py.",
    )
    builder: str = Field(
        default="build_runtime_services",
        description="Builder name once services exist.",
    )


MANIFEST = ComponentManifest()
