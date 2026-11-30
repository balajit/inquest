"""Test doubles for cross-component work. Never importable from src."""

from tests.doubles.advisory_ports import PresetAdvisories, assert_advisory_port_contract
from tests.doubles.catalog_ports import (
    PresetSnapshots,
    ScriptedCatalog,
    ScriptedTableFailures,
    assert_catalog_port_contract,
    assert_failure_store_contract,
    assert_snapshot_port_contract,
)
from tests.doubles.config_ports import (
    ScriptedConfigSnapshots,
    assert_config_snapshot_port_contract,
)
from tests.doubles.dispatch_ports import RecordingDispatch, assert_dispatch_port_contract
from tests.doubles.evidence_ports import ScriptedEvidence, assert_evidence_port_contract
from tests.doubles.grant_ports import AllowAllGrants, DenyAllGrants, assert_grant_port_contract
from tests.doubles.intake_ports import (
    ScriptedClaimSource,
    ScriptedIntake,
    ScriptedRunDispatch,
    assert_batch_intake_port_contract,
    assert_claim_source_port_contract,
    assert_intake_port_contract,
    assert_run_dispatch_port_contract,
)
from tests.doubles.llm_ports import ScriptedLlmCompletion, assert_llm_completion_port_contract
from tests.doubles.log_ports import ScriptedLogSearch, assert_log_search_port_contract
from tests.doubles.mcp_ports import (
    DbErrorMcpQuery,
    FailingMcpQuery,
    ScriptedMcpQuery,
    assert_mcp_port_contract,
)
from tests.doubles.oracle_fakes import (
    ScriptedConnection,
    ScriptedInspector,
    ScriptedResult,
)
from tests.doubles.probe_ports import ScriptedProbePort, assert_probe_port_contract
from tests.doubles.profile_ports import PresetProfiles, assert_profile_port_contract
from tests.doubles.querybank_ports import ScriptedQueryBank, assert_query_bank_port_contract
from tests.doubles.reasoning_ports import (
    DeferredVerifier,
    ScriptedCompiler,
    ScriptedMemory,
    ScriptedProvider,
    assert_compiler_port_contract,
    assert_memory_port_contract,
    assert_provider_port_contract,
    assert_verification_port_contract,
)
from tests.doubles.routing_ports import (
    ScriptedDatasourceSignals,
    ScriptedRepoGuidingAgent,
    ScriptedRepoInventory,
    assert_repo_guiding_port_contract,
    assert_repo_inventory_port_contract,
    assert_signals_port_contract,
)

__all__ = [
    "AllowAllGrants",
    "DenyAllGrants",
    "PresetAdvisories",
    "PresetProfiles",
    "PresetSnapshots",
    "RecordingDispatch",
    "DbErrorMcpQuery",
    "DeferredVerifier",
    "FailingMcpQuery",
    "ScriptedClaimSource",
    "ScriptedCompiler",
    "ScriptedEvidence",
    "ScriptedIntake",
    "ScriptedLlmCompletion",
    "ScriptedMemory",
    "ScriptedLogSearch",
    "ScriptedMcpQuery",
    "ScriptedProbePort",
    "ScriptedProvider",
    "ScriptedQueryBank",
    "ScriptedRepoGuidingAgent",
    "ScriptedRepoInventory",
    "ScriptedCatalog",
    "ScriptedConfigSnapshots",
    "ScriptedConnection",
    "ScriptedTableFailures",
    "ScriptedDatasourceSignals",
    "ScriptedInspector",
    "ScriptedResult",
    "ScriptedRunDispatch",
    "assert_advisory_port_contract",
    "assert_batch_intake_port_contract",
    "assert_claim_source_port_contract",
    "assert_compiler_port_contract",
    "assert_dispatch_port_contract",
    "assert_evidence_port_contract",
    "assert_grant_port_contract",
    "assert_intake_port_contract",
    "assert_llm_completion_port_contract",
    "assert_log_search_port_contract",
    "assert_memory_port_contract",
    "assert_mcp_port_contract",
    "assert_probe_port_contract",
    "assert_provider_port_contract",
    "assert_profile_port_contract",
    "assert_query_bank_port_contract",
    "assert_repo_guiding_port_contract",
    "assert_repo_inventory_port_contract",
    "assert_signals_port_contract",
    "assert_catalog_port_contract",
    "assert_config_snapshot_port_contract",
    "assert_failure_store_contract",
    "assert_snapshot_port_contract",
    "assert_run_dispatch_port_contract",
    "assert_verification_port_contract",
]
