"""C08 boundary manifest. Contract surface; logic lives in core_package."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ComponentManifest(BaseModel):
    """Frozen manifest. Verdicts and kinds change only with a plan note."""

    model_config = ConfigDict(frozen=True)

    id: str = Field(default="C08", description="Stable component id.")
    name: str = Field(default="intake", description="Kebab-case name.")
    kind: str = Field(default="B", description="Kind-B stateful service.")
    owns_state: bool = Field(
        default=True, description="Investigations-chain tables land with the pipeline."
    )
    core_package: str = Field(
        default="inquest.intake", description="Implementation package owned by C08."
    )
    ports: tuple[str, ...] = Field(
        default=("IntakePort", "RunDispatchPort"),
        description="Port names exposed in interface.py.",
    )
    builder: str = Field(
        default="build_intake_services",
        description="Builder name once services exist.",
    )


MANIFEST = ComponentManifest()
