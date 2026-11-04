"""Sample shop package. Fixture input for code-intelligence parsing."""

from shop.models import Product, ProductStatus
from shop.service import checkout
from shop.store import ProductStore

__all__ = ["Product", "ProductStatus", "ProductStore", "checkout"]
