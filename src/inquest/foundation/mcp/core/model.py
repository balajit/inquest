"""MCP transport values. Frozen; requests and results never shared across ports."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class McpTransport(StrEnum):
    """Closed transport vocabulary. SSE is legacy; stdio and HTTP carry v1."""

    STDIO = "stdio"
    SSE = "sse"
    STREAMABLE_HTTP = "streamable_http"


class McpToolResult(BaseModel):
    """One tools/call outcome. Text stays opaque until the adapter maps it."""

    model_config = ConfigDict(frozen=True)

    content_text: str = Field(default="", description="Concatenated text content.")
    is_error: bool = Field(default=False, description="Protocol-level error flag.")


__all__ = ["McpToolResult", "McpTransport"]
