"""In-memory catalog storage. Fixture input for code-intelligence parsing."""

import json

from shop.models import Product, ProductStatus


class ProductStore:
    """Map-backed store; persistence arrives with the real service."""

    def __init__(self) -> None:
        self._rows: dict[str, Product] = {}

    def save(self, product: Product) -> None:
        """Upsert one product by SKU."""
        self._rows[product.sku] = product

    def find(self, sku: str) -> Product | None:
        """Return the product for a SKU, or None when unknown."""
        return self._rows.get(sku)

    def out_of_stock(self) -> list[Product]:
        """Every product that cannot be bought right now."""
        return [p for p in self._rows.values() if p.status is not ProductStatus.IN_STOCK]

    def dump(self) -> str:
        """Snapshot the catalog as JSON for the fixture loader."""
        return json.dumps({sku: p.price_cents for sku, p in self._rows.items()})


def load_catalog(raw: str) -> ProductStore:
    """Rebuild a store from a dumped snapshot."""
    store = ProductStore()
    for sku, price_cents in json.loads(raw).items():
        store.save(Product(sku=sku, price_cents=price_cents))
    return store
