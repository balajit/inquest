"""Foundation MCP tests: config defaults and package export surface."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from inquest.foundation.mcp import (
    McpCaller,
    McpConfig,
    McpExecutionError,
    McpToolResult,
    McpTransport,
    SseMcpCaller,
    StdioMcpCaller,
    StreamableHttpMcpCaller,
    map_mcp_error,
)


def test_config_defaults_frozen() -> None:
    """Timeouts ship with safe defaults; unknown keys and mutation refuse."""
    config = McpConfig()
    assert config.default_timeout_s == 60.0
    with pytest.raises(ValidationError):
        McpConfig(timeout_s=-1.0)  # type: ignore[call-arg]
    with pytest.raises(ValidationError):
        config.default_timeout_s = -1.0  # type: ignore[misc]


def test_package_exports_moved_transports() -> None:
    """Foundation owns the callers, the seam, the error map, and the result."""
    assert McpTransport.STDIO.value == "stdio"
    assert McpTransport.SSE.value == "sse"
    assert McpTransport.STREAMABLE_HTTP.value == "streamable_http"
    result = McpToolResult(content_text="ok")
    assert result.is_error is False
    assert isinstance(map_mcp_error("Error: 401", "s"), Exception)
    assert isinstance(McpExecutionError("x"), ValueError)
    for name in (
        McpCaller,
        SseMcpCaller,
        StdioMcpCaller,
        StreamableHttpMcpCaller,
    ):
        assert name is not None
