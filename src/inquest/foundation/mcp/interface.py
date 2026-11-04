"""Defines the MCP transport pattern. Server-agnostic JSON-RPC, no SDK.

Transports move bytes between one client and one server: stdio subprocesses,
legacy SSE streams, or streamable HTTP sessions. Callers are seams so tests
script them; the query domain (adapters, registry, retry policy) lives with
its owners and is not part of this pattern.
"""

__all__: list[str] = []
