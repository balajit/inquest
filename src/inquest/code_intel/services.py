"""C05 service builders. One builder per component; services grow per step."""

from __future__ import annotations

from inquest.code_intel.branches import CodeBranchService
from inquest.code_intel.facts import CodeFactsService
from inquest.code_intel.graph import CodeGraphService
from inquest.code_intel.search import CodeSearchService
from inquest.code_intel.tables import CodeTableLinkService
from inquest.code_intel.traversal import CodeTraversalService
from inquest.foundation.logging import get_logger

logger = get_logger(__name__)


def build_code_intelligence_services() -> tuple[
    CodeSearchService,
    CodeFactsService,
    CodeGraphService,
    CodeTableLinkService,
    CodeTraversalService,
    CodeBranchService,
]:
    """Build the C05 services. Search, facts, graph, links, traversal, branches."""
    logger.info("code services built services=search,facts,graph,table_links,traversal,branches")
    return (
        CodeSearchService(),
        CodeFactsService(),
        CodeGraphService(),
        CodeTableLinkService(),
        CodeTraversalService(),
        CodeBranchService(),
    )
