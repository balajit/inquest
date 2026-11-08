package com.example.orders.dao;

import jakarta.persistence.EntityManager;

public class OrderLookup {
    private final EntityManager entities;

    public OrderLookup(EntityManager entities) {
        this.entities = entities;
    }

    public Object openOrder(Long id) {
        return entities.createQuery("SELECT o FROM Order o WHERE o.orderId = :id").getSingleResult();
    }
}
