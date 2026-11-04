package com.example.shop.store;

import com.example.shop.model.Product;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Map;

public class InMemoryProductRepository implements ProductRepository {
    private final Map<String, Product> rows = new HashMap<>();

    @Override
    public void save(Product product) {
        rows.put(product.sku(), product);
    }

    @Override
    public Product find(String sku) {
        return rows.get(sku);
    }

    @Override
    public List<Product> all() {
        return new ArrayList<>(rows.values());
    }
}
