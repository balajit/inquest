"""C05 settings. Parse caps live here; search and fact tunables arrive later."""

from pydantic import Field
from pydantic_settings import SettingsConfigDict

from inquest.foundation.config import InquestBaseSettings


class CodeIntelligenceConfig(InquestBaseSettings):
    """Frozen settings for code intelligence."""

    model_config = SettingsConfigDict(env_prefix="INQUEST_CODE_INTEL_", frozen=True, extra="forbid")

    max_file_bytes: int = Field(default=524288, ge=1, description="Parse cap per file.")
    max_ast_depth: int = Field(default=100, ge=1, description="Descent cap per tree.")
