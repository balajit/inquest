"""Reasoning port fakes for consumer tests. Delegating, never diverging."""

from __future__ import annotations

import asyncio
from collections.abc import Callable

from inquest.reasoning.model import (
    ClaimVerificationPort,
    ClaimVerificationRequest,
    ClaimVerificationResult,
    CompiledContext,
    CompileRequest,
    ContextCompilerPort,
    MemoryEntry,
    MemoryPort,
    ProviderCompletion,
    ProviderPort,
    ProviderPrompt,
    VerificationVerdict,
)


class ScriptedProvider:
    """Provider port fake returning one canned completion or a scripted failure."""

    def __init__(
        self,
        content: str = "",
        tokens_used: int = 0,
        failure: BaseException | None = None,
    ) -> None:
        self._content = content
        self._tokens_used = tokens_used
        self._failure = failure
        self.executed: list[ProviderPrompt] = []

    async def complete(self, prompt: ProviderPrompt) -> ProviderCompletion:
        """Return the canned completion or raise the scripted failure."""
        self.executed.append(prompt)
        if self._failure is not None:
            raise self._failure
        return ProviderCompletion(
            content=self._content,
            tokens_used=self._tokens_used,
            stop_reason="stop",
            provider="scripted",
        )


class ScriptedCompiler:
    """Compiler port fake returning one canned context."""

    def __init__(self, context: CompiledContext) -> None:
        self._context = context
        self.executed: list[CompileRequest] = []

    async def compile(self, request: CompileRequest) -> CompiledContext:
        """Return the canned context for the requesting tenant."""
        self.executed.append(request)
        return self._context


class ScriptedMemory:
    """Memory port fake over a map. Tests only; never importable from src."""

    def __init__(self, *entries: MemoryEntry) -> None:
        self._entries: dict[tuple[str, str, str], MemoryEntry] = {}
        for entry in entries:
            self._entries[(entry.tenant_id, entry.investigation_id, entry.key)] = entry

    async def read(self, tenant_id: str, investigation_id: str) -> tuple[MemoryEntry, ...]:
        """Return stored entries for one investigation."""
        return tuple(
            entry
            for key, entry in sorted(self._entries.items())
            if key[0] == tenant_id and key[1] == investigation_id
        )

    async def write(self, entry: MemoryEntry) -> MemoryEntry:
        """Upsert one entry by (tenant, investigation, key)."""
        self._entries[(entry.tenant_id, entry.investigation_id, entry.key)] = entry
        return entry


class DeferredVerifier:
    """Verification port fake. Unverifiable until the proof path lands."""

    def __init__(self) -> None:
        self.executed: list[ClaimVerificationRequest] = []

    async def verify(self, request: ClaimVerificationRequest) -> ClaimVerificationResult:
        """Always unverifiable with the reason attached."""
        self.executed.append(request)
        return ClaimVerificationResult(
            verdict=VerificationVerdict.UNVERIFIABLE, reason="proof path deferred"
        )


def _prompt() -> ProviderPrompt:
    from inquest.reasoning.model import ProviderMessage

    return ProviderPrompt(
        tenant_id="t",
        messages=(ProviderMessage(role="user", content="what broke?"),),
    )


def assert_provider_port_contract(make: Callable[[], ProviderPort]) -> None:
    """Shared provider port shape: verbatim prompt in, typed completion out."""

    async def _check() -> None:
        port = make()
        assert isinstance(port, ProviderPort)
        done = await port.complete(_prompt())
        assert isinstance(done, ProviderCompletion)
        assert isinstance(done.tokens_used, int)

    asyncio.run(_check())


def assert_compiler_port_contract(make: Callable[[], ContextCompilerPort]) -> None:
    """Shared compiler port shape: deterministic context per request."""

    async def _check() -> None:
        from inquest.evidence.model import EvidenceResult
        from inquest.profiles.model import TenantProfile

        port = make()
        assert isinstance(port, ContextCompilerPort)
        request = CompileRequest(
            tenant_id="t",
            investigation_id="i",
            frame_id="f",
            frame_version="v1",
            evidence=EvidenceResult(),
            profile=TenantProfile(tenant_id="t", name="n", revision="r1"),
        )
        first = await port.compile(request)
        second = await port.compile(request)
        assert isinstance(first, CompiledContext)
        assert first.sections == second.sections

    asyncio.run(_check())


def assert_memory_port_contract(make: Callable[[], MemoryPort]) -> None:
    """Shared memory port shape: missing scope reads empty, writes round-trip."""

    async def _check() -> None:
        port = make()
        assert isinstance(port, MemoryPort)
        assert await port.read("t", "missing") == ()
        stored = MemoryEntry(tenant_id="t", investigation_id="i", key="k", payload="{}")
        assert await port.write(stored) == stored
        assert await port.read("t", "i") == (stored,)
        assert await port.read("other", "i") == ()

    asyncio.run(_check())


def assert_verification_port_contract(make: Callable[[], ClaimVerificationPort]) -> None:
    """Shared verification port shape: claims ascertain to a closed verdict."""

    async def _check() -> None:
        from inquest.reasoning.model import ClaimDraft

        port = make()
        assert isinstance(port, ClaimVerificationPort)
        claim = ClaimDraft(tenant_id="t", investigation_id="i", statement="x broke")
        result = await port.verify(ClaimVerificationRequest(claim=claim))
        assert isinstance(result, ClaimVerificationResult)
        assert result.verdict in tuple(VerificationVerdict)

    asyncio.run(_check())


__all__ = [
    "DeferredVerifier",
    "ScriptedCompiler",
    "ScriptedMemory",
    "ScriptedProvider",
    "assert_compiler_port_contract",
    "assert_memory_port_contract",
    "assert_provider_port_contract",
    "assert_verification_port_contract",
]
