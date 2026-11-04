"""C04 boundary manifest. Contract surface; logic lives in core_package."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ComponentManifest(BaseModel):
    """Frozen manifest. Verdicts and kinds change only with a plan note."""

    model_config = ConfigDict(frozen=True)

    id: str = Field(default="C04", description="Stable component id.")
    name: str = Field(default="evidence-gateway", description="Kebab-case name.")
    kind: str = Field(default="C", description="Kind-C gateway and facade.")
    owns_state: bool = Field(default=False, description="No owned tables.")
    core_package: str = Field(
        default="inquest.evidence", description="Implementation package owned by C04."
    )
    ports: tuple[str, ...] = Field(
        default=("EvidenceGatewayPort",),
        description="Port names exposed in interface.py.",
    )
    builder: str = Field(
        default="build_evidence_gateway_services",
        description="Builder name once services exist.",
    )


MANIFEST = ComponentManifest()
