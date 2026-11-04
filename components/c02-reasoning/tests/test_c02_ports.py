"""C02 slice-1 tests: value shapes, closed vocabularies, port contracts."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from inquest.evidence.model import EvidenceResult, EvidenceSource
from inquest.profiles.model import TenantProfile
from inquest.reasoning.model import (
    AgentAction,
    ClaimCitation,
    ClaimDraft,
    CompiledContext,
    CompileRequest,
    ContextSection,
    MemoryEntry,
    ProvabilityStatus,
    ProviderMessage,
    TurnRequest,
    TurnResult,
    VerificationVerdict,
)
from tests.doubles import (
    DeferredVerifier,
    ScriptedCompiler,
    ScriptedMemory,
    ScriptedProvider,
    assert_compiler_port_contract,
    assert_memory_port_contract,
    assert_provider_port_contract,
    assert_verification_port_contract,
)


def _profile() -> TenantProfile:
    return TenantProfile(tenant_id="t", name="n", revision="r1")


def _compile_request() -> CompileRequest:
    return CompileRequest(
        tenant_id="t",
        investigation_id="i",
        frame_id="f",
        frame_version="v1",
        evidence=EvidenceResult(),
        profile=_profile(),
    )


def test_action_vocab_is_closed() -> None:
    """Four actions, no more: pull, remember, claim, or abstain."""
    assert {action.value for action in AgentAction} == {
        "pull_evidence",
        "write_memory",
        "draft_claim",
        "abstain",
    }


def test_provability_vocab_covers_all_three() -> None:
    """Cited, partial, and uncited are all first-class outcomes."""
    assert {status.value for status in ProvabilityStatus} == {
        "cited",
        "partial",
        "uncited",
    }


def test_claim_defaults_uncited_never_by_accident() -> None:
    """A claim with no citations is uncited, forcing abstention downstream."""
    claim = ClaimDraft(tenant_id="t", investigation_id="i", statement="x broke")
    assert claim.citations == () and claim.provability is ProvabilityStatus.UNCITED
    assert claim.orientation_only is False


def test_turn_and_prompt_reject_empty_identity() -> None:
    """Tenant, investigation, frame, and message content are load-bearing."""
    with pytest.raises(ValidationError):
        TurnRequest(tenant_id="", investigation_id="i", frame_id="f", frame_version="v")
    with pytest.raises(ValidationError):
        ProviderMessage(role="user", content="")


def test_turn_result_carries_claim_only_on_draft() -> None:
    """Draft action without a claim is a shape error caught in review, not here."""
    abstained = TurnResult(
        tenant_id="t", investigation_id="i", turn_index=0, action=AgentAction.ABSTAIN
    )
    assert abstained.claim is None and abstained.done is False


def test_contract_holds_for_provider() -> None:
    """Shared provider port shape passes for the scripted fake."""
    assert_provider_port_contract(lambda: ScriptedProvider("done", tokens_used=3))


def test_contract_holds_for_compiler() -> None:
    """Shared compiler port shape passes and is deterministic."""
    context = CompiledContext(
        tenant_id="t",
        frame_id="f",
        frame_version="v1",
        sections=(
            ContextSection(
                label="profile",
                provenance="profile:t",
                citable=False,
                excerpt="scope",
            ),
        ),
    )
    assert_compiler_port_contract(lambda: ScriptedCompiler(context))


def test_contract_holds_for_memory() -> None:
    """Shared memory port shape passes for the scripted map fake."""
    assert_memory_port_contract(lambda: ScriptedMemory())


def test_contract_holds_for_verifier() -> None:
    """Shared verification port shape passes; the stub stays unverifiable."""
    import asyncio

    from inquest.reasoning.model import ClaimVerificationRequest

    assert_verification_port_contract(lambda: DeferredVerifier())

    async def _check() -> None:
        verifier = DeferredVerifier()
        claim = ClaimDraft(tenant_id="t", investigation_id="i", statement="x broke")
        result = await verifier.verify(ClaimVerificationRequest(claim=claim))
        assert result.verdict is VerificationVerdict.UNVERIFIABLE

    asyncio.run(_check())


def test_citation_names_banked_row() -> None:
    """Citations point at rows, never at orientation context."""
    citation = ClaimCitation(source=EvidenceSource.ROW, datasource_id="shop", ref="orders:28000")
    assert citation.ref == "orders:28000"


def test_compile_request_rejects_empty_frame_pin() -> None:
    """An unpinned frame cannot compile context."""
    base = _compile_request().model_dump()
    base["frame_version"] = ""
    with pytest.raises(ValidationError):
        CompileRequest(**base)


def test_memory_entry_defaults_empty_payload() -> None:
    """Memory entries carry JSON text, defaulting to an empty object."""
    entry = MemoryEntry(tenant_id="t", investigation_id="i", key="plan")
    assert entry.payload == "{}"
