"""Checkout rules. Fixture input for code-intelligence parsing."""

from shop.models import Product
from shop.store import ProductStore


class PricingService:
    """Tax and discount math, kept beside the catalog on purpose."""

    def __init__(self, tax_rate: float = 0.2) -> None:
        self.tax_rate = tax_rate

    def with_tax(self, net_cents: int) -> int:
        """Gross cents, rounded to the nearest cent."""
        return int(net_cents * (1.0 + self.tax_rate) + 0.5)

    @staticmethod
    def default_rate() -> float:
        """Fallback rate when no service is configured."""
        return 0.2


def checkout(store: ProductStore, sku: str, quantity: int) -> int:
    """Charge for quantity of sku; raises when unknown or unbuyable."""
    product: Product | None = store.find(sku)
    if product is None:
        raise KeyError(f"unknown sku: {sku}")
    if not product.status.is_buyable():
        raise ValueError(f"not buyable: {sku}")
    return PricingService().with_tax(product.total(quantity))
