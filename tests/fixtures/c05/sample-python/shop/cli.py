"""Tiny CLI over the shop. Fixture input for code-intelligence parsing."""

import argparse

from shop.service import checkout
from shop.store import ProductStore, load_catalog


def main(argv: list[str] | None = None) -> int:
    """Parse args, rebuild the catalog, print the charge."""
    parser = argparse.ArgumentParser(prog="shop")
    parser.add_argument("--catalog", required=True)
    parser.add_argument("--sku", required=True)
    parser.add_argument("--quantity", type=int, default=1)
    args = parser.parse_args(argv)
    store: ProductStore = load_catalog(args.catalog)
    print(checkout(store, args.sku, args.quantity))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
