package com.example.shop.model;

public class Product {
    private final String sku;
    private final int priceCents;
    private ProductStatus status;

    public Product(String sku, int priceCents) {
        this.sku = sku;
        this.priceCents = priceCents;
        this.status = ProductStatus.IN_STOCK;
    }

    public String sku() {
        return sku;
    }

    public int priceCents() {
        return priceCents;
    }

    public ProductStatus status() {
        return status;
    }

    public void markOutOfStock() {
        this.status = ProductStatus.OUT_OF_STOCK;
    }

    public int total(int quantity) {
        if (quantity <= 0) {
            throw new IllegalArgumentException("quantity must be positive");
        }
        return priceCents * quantity;
    }

    public static Builder builder(String sku) {
        return new Builder(sku);
    }

    public static class Builder {
        private final String sku;
        private int priceCents;

        public Builder(String sku) {
            this.sku = sku;
        }

        public Builder priceCents(int priceCents) {
            this.priceCents = priceCents;
            return this;
        }

        public Product build() {
            return new Product(sku, priceCents);
        }
    }
}
