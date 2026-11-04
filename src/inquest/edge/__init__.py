"""Edge: product HTTP surfaces. First slice is gateway routes only."""

from inquest.edge.app import create_app
from inquest.edge.config import EdgeConfig
from inquest.edge.deps import EdgeServices, require_services
from inquest.edge.errors import register_exception_handlers
from inquest.edge.models import CatalogCaptureBody, CodeSearchBody, DatasourceBody
from inquest.edge.routes_gateway import MAX_CHECKOUT_FILES, router

__all__ = [
    "MAX_CHECKOUT_FILES",
    "CodeSearchBody",
    "DatasourceBody",
    "EdgeConfig",
    "EdgeServices",
    "CatalogCaptureBody",
    "create_app",
    "register_exception_handlers",
    "require_services",
    "router",
]
