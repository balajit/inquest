package com.example.shop.service;

public class PricingService {
    private final double taxRate;

    public PricingService(double taxRate) {
        this.taxRate = taxRate;
    }

    public int withTax(int netCents) {
        return (int) (netCents * (1.0 + taxRate) + 0.5);
    }

    public static double defaultRate() {
        return 0.2;
    }
}
