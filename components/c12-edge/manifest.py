"""C12 boundary manifest. Contract surface; logic lives in core_package."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ComponentManifest(BaseModel):
    """Frozen manifest. Verdicts and kinds change only with a plan note."""

    model_config = ConfigDict(frozen=True)

    id: str = Field(default="C12", description="Stable component id.")
    name: str = Field(default="edge", description="Kebab-case name.")
    kind: str = Field(default="D", description="Kind-D edge and surfaces.")
    owns_state: bool = Field(default=False, description="No owned tables.")
    core_package: str = Field(
        default="inquest.edge", description="Implementation package owned by C12."
    )
    ports: tuple[str, ...] = Field(
        default=(),
        description="Port names exposed in interface.py. None yet; edge consumes ports.",
    )
    builder: str = Field(
        default="create_app",
        description="Builder name: assembles the FastAPI app from port implementations.",
    )


MANIFEST = ComponentManifest()
