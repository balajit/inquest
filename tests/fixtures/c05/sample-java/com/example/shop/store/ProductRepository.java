package com.example.shop.store;

import com.example.shop.model.Product;
import java.util.List;

public interface ProductRepository {
    void save(Product product);

    Product find(String sku);

    List<Product> all();
}
