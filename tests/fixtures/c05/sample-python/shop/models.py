"""Catalog value types. Fixture input for code-intelligence parsing."""

import dataclasses
import enum


class ProductStatus(str, enum.Enum):
    """Availability of one product."""

    IN_STOCK = "in_stock"
    OUT_OF_STOCK = "out_of_stock"

    def is_buyable(self) -> bool:
        """Only stocked products can be checked out."""
        return self is ProductStatus.IN_STOCK


@dataclasses.dataclass
class Product:
    """One sellable item."""

    sku: str
    price_cents: int
    status: ProductStatus = ProductStatus.IN_STOCK

    def total(self, quantity: int) -> int:
        """Line total before tax."""
        if quantity <= 0:
            raise ValueError("quantity must be positive")
        return self.price_cents * quantity
