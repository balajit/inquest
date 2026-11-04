"""Code intelligence implementation. Owned by component C05; navigation only.

Layout: generic pipeline at this level (grammars, parse, symbols, search,
facts, services); language specifics live in java/ and python/, each with
grammar.py (loader), symbols.py (prepare plus visit), and facts.py (resolve).
Generic modules dispatch to language modules with lazy imports; language
modules import shared scaffolding from generic modules.
"""

from inquest.code_intel.config import CodeIntelligenceConfig
from inquest.code_intel.facts import (
    CallEdge,
    CodeFactsDocument,
    CodeFactsPort,
    CodeFactsRequest,
    CodeFactsResult,
    CodeFactsService,
    FieldAccess,
    resolve_facts,
)
from inquest.code_intel.grammars import LanguageName, UnsupportedLanguageError
from inquest.code_intel.graph import (
    CodeGraphEdge,
    CodeGraphNode,
    CodeGraphPort,
    CodeGraphRequest,
    CodeGraphResult,
    CodeGraphService,
    CodeSidecarDocument,
    CodeSidecarEdge,
    CodeSidecarSymbol,
    GraphEdgeKind,
    assemble_graph,
)
from inquest.code_intel.lines import count_lines, split_lines
from inquest.code_intel.model import (
    CodeHit,
    CodeSymbol,
    ColumnSchema,
    DbOperation,
    DbOperationRef,
    ForeignKeyRef,
    OutcomeStatus,
    RevisionScope,
    SymbolKind,
    SymbolRef,
    TableRef,
    TableSchema,
    content_key_for,
)
from inquest.code_intel.parse import OversizedSource, ParseOutcome, parse_source
from inquest.code_intel.search import (
    CodeSearchDocument,
    CodeSearchPort,
    CodeSearchRequest,
    CodeSearchResult,
    CodeSearchService,
    search_documents,
)
from inquest.code_intel.services import build_code_intelligence_services
from inquest.code_intel.tables import (
    CodeDdlDocument,
    CodeHubScore,
    CodeTableLinkPort,
    CodeTableLinkRequest,
    CodeTableLinkResult,
    CodeTableLinkService,
    is_link_table,
    link_tables,
    parse_ddl,
    rank_hubs,
)
from inquest.code_intel.tokenizer import query_terms, split_identifiers
from inquest.code_intel.traversal import (
    CodeTraversalPort,
    CodeTraversalRequest,
    CodeTraversalResult,
    CodeTraversalService,
    TraversalDirection,
    traverse_graph,
)

__all__ = [
    "CallEdge",
    "CodeFactsDocument",
    "CodeFactsPort",
    "CodeFactsRequest",
    "CodeFactsResult",
    "CodeFactsService",
    "CodeGraphEdge",
    "CodeGraphNode",
    "CodeGraphPort",
    "CodeGraphRequest",
    "CodeGraphResult",
    "CodeGraphService",
    "CodeDdlDocument",
    "CodeHit",
    "CodeIntelligenceConfig",
    "CodeSearchDocument",
    "CodeSearchPort",
    "CodeSearchRequest",
    "CodeSearchResult",
    "CodeSearchService",
    "CodeSidecarDocument",
    "CodeSidecarEdge",
    "CodeSidecarSymbol",
    "CodeSymbol",
    "CodeTableLinkPort",
    "CodeHubScore",
    "CodeTableLinkRequest",
    "CodeTableLinkResult",
    "CodeTableLinkService",
    "CodeTraversalPort",
    "CodeTraversalRequest",
    "CodeTraversalResult",
    "CodeTraversalService",
    "ColumnSchema",
    "DbOperation",
    "DbOperationRef",
    "FieldAccess",
    "ForeignKeyRef",
    "GraphEdgeKind",
    "LanguageName",
    "OutcomeStatus",
    "OversizedSource",
    "ParseOutcome",
    "RevisionScope",
    "SymbolKind",
    "SymbolRef",
    "TableRef",
    "TableSchema",
    "TraversalDirection",
    "UnsupportedLanguageError",
    "build_code_intelligence_services",
    "content_key_for",
    "count_lines",
    "is_link_table",
    "link_tables",
    "parse_ddl",
    "parse_source",
    "assemble_graph",
    "query_terms",
    "rank_hubs",
    "resolve_facts",
    "search_documents",
    "split_identifiers",
    "split_lines",
    "traverse_graph",
]
