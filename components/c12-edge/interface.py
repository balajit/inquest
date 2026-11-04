"""C12 edge contract. First slice: gateway routes only (MCP/CLI/chat deferred)."""

from inquest.edge.app import create_app
from inquest.edge.deps import EdgeServices, require_services
from inquest.edge.models import CatalogCaptureBody, CodeSearchBody, DatasourceBody
from inquest.edge.routes_gateway import MAX_CHECKOUT_FILES, router

__all__ = [
    "MAX_CHECKOUT_FILES",
    "CodeSearchBody",
    "DatasourceBody",
    "EdgeServices",
    "CatalogCaptureBody",
    "create_app",
    "require_services",
    "router",
]
