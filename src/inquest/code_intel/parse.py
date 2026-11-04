"""Parse entry point. Size-guarded, error-tolerant, deterministic."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from inquest.code_intel.config import CodeIntelligenceConfig
from inquest.code_intel.grammars import (
    UnsupportedLanguageError,
    get_parser,
    language_for_path,
)
from inquest.code_intel.model import CodeSymbol, RevisionScope
from inquest.code_intel.symbols import extract_symbols
from inquest.foundation.logging import get_logger

logger = get_logger(__name__)


class OversizedSource(ValueError):
    """Source exceeds the parse cap. Callers split or skip."""

    def __init__(self, path: str, size: int, cap: int) -> None:
        super().__init__(f"oversized source: {path} ({size} > {cap} bytes)")
        self.path = path
        self.size = size
        self.cap = cap


class ParseOutcome(BaseModel):
    """What one parse produced. Error nodes skip; clean descendants survive."""

    model_config = ConfigDict(frozen=True)

    symbols: list[CodeSymbol] = Field(default_factory=list, description="Recoverable symbols.")
    has_errors: bool = Field(default=False, description="Tree contained error nodes.")
    skipped_error_nodes: int = Field(default=0, description="Declarations dropped as erroneous.")


def parse_source(
    scope: RevisionScope,
    path: str,
    text: str,
    config: CodeIntelligenceConfig | None = None,
) -> ParseOutcome:
    """Parse one file into symbols. Pure except grammar loading; no I/O."""
    policy = config or CodeIntelligenceConfig()
    language = language_for_path(path)
    data = text.encode("utf-8")
    if len(data) > policy.max_file_bytes:
        logger.warning(
            "source oversized path=%s size=%d cap=%d",
            path,
            len(data),
            policy.max_file_bytes,
        )
        raise OversizedSource(path, len(data), policy.max_file_bytes)
    tree = get_parser(language).parse(data)
    symbols, skipped = extract_symbols(
        language, scope, path, data, tree.root_node, policy.max_ast_depth
    )
    logger.trace(
        "source parsed path=%s language=%s symbols=%d has_errors=%s skipped=%d",
        path,
        language.value,
        len(symbols),
        bool(tree.root_node.has_error),
        skipped,
    )
    return ParseOutcome(
        symbols=symbols,
        has_errors=bool(tree.root_node.has_error),
        skipped_error_nodes=skipped,
    )


__all__ = [
    "OversizedSource",
    "ParseOutcome",
    "UnsupportedLanguageError",
    "parse_source",
]
