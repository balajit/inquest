"""C05 boundary manifest. Contract surface; logic lives in core_package."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ComponentManifest(BaseModel):
    """Frozen manifest. Verdicts and kinds change only with a plan note."""

    model_config = ConfigDict(frozen=True)

    id: str = Field(default="C05", description="Stable component id.")
    name: str = Field(default="code-intelligence", description="Kebab-case name.")
    kind: str = Field(default="A", description="Kind-A pure library.")
    owns_state: bool = Field(default=False, description="No owned tables.")
    core_package: str = Field(
        default="inquest.code_intel", description="Implementation package owned by C05."
    )
    ports: tuple[str, ...] = Field(
        default=(
            "CodeSearchPort",
            "CodeFactsPort",
            "CodeGraphPort",
            "CodeTableLinkPort",
            "CodeTraversalPort",
            "CodeBranchPort",
        ),
        description="Port names exposed in interface.py.",
    )
    builder: str = Field(
        default="build_code_intelligence_services",
        description="Builder name once services exist.",
    )


MANIFEST = ComponentManifest()
