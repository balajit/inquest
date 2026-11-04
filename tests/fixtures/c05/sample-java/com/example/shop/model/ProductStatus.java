package com.example.shop.model;

public enum ProductStatus {
    IN_STOCK,
    OUT_OF_STOCK;

    public boolean isBuyable() {
        return this == IN_STOCK;
    }
}
