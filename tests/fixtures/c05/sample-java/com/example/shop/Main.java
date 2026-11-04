package com.example.shop;

import com.example.shop.model.Product;
import com.example.shop.model.ProductStatus;
import com.example.shop.service.PricingService;
import com.example.shop.store.InMemoryProductRepository;
import com.example.shop.store.ProductRepository;

public class Main {
    public static void main(String[] args) {
        ProductRepository store = new InMemoryProductRepository();
        Product coffee = new Product("coffee-1", 499);
        store.save(coffee);
        int net = coffee.total(2);
        int gross = new PricingService(0.2).withTax(net);
        System.out.println(gross + " " + ProductStatus.IN_STOCK.isBuyable());
    }
}
