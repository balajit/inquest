"""Operator implementation. Owned by component C00.

Tenant-scoped identity, membership, and onboarding records live in metadata
tables; this package holds shapes, ports, and builders.
"""

from inquest.operator.applications import (
    ApplicationProfile,
    ApplicationRepoResolver,
    DatasourceBinding,
    Finding,
    decode_binding,
    encode_binding,
    union_services,
    validate_application,
    validate_bindings,
)
from inquest.operator.changes import record_change
from inquest.operator.config import OperatorConfig
from inquest.operator.credentials import receive_token, verify_stored
from inquest.operator.github import (
    GitHubClient,
    GitHubError,
    GitHubIdentity,
    GitHubOrg,
    GitHubRepo,
)
from inquest.operator.model import (
    AccessReason,
    Membership,
    MembershipRole,
    Operator,
    OperatorAccessError,
    OperatorUser,
    ProfileChange,
    SessionContext,
    StandingStatus,
    Tenant,
    UserStanding,
    check_row_tenant,
    derive_standing,
    resolve_session,
)
from inquest.operator.onboarding import (
    OperatorRecord,
    RecordTransitionError,
    canonical_shape,
    mint_revision,
    review_record,
    transition_record,
)
from inquest.operator.services import build_operator_services

__all__ = [
    "AccessReason",
    "ApplicationProfile",
    "ApplicationRepoResolver",
    "DatasourceBinding",
    "Finding",
    "GitHubClient",
    "GitHubError",
    "GitHubIdentity",
    "GitHubOrg",
    "GitHubRepo",
    "Membership",
    "MembershipRole",
    "Operator",
    "OperatorAccessError",
    "OperatorConfig",
    "OperatorRecord",
    "OperatorUser",
    "ProfileChange",
    "RecordTransitionError",
    "SessionContext",
    "StandingStatus",
    "Tenant",
    "UserStanding",
    "build_operator_services",
    "canonical_shape",
    "check_row_tenant",
    "decode_binding",
    "derive_standing",
    "encode_binding",
    "mint_revision",
    "receive_token",
    "record_change",
    "resolve_session",
    "review_record",
    "transition_record",
    "union_services",
    "validate_application",
    "validate_bindings",
    "verify_stored",
]
