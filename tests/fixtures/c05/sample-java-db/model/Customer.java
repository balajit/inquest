package com.example.orders.model;

import jakarta.persistence.Column;
import jakarta.persistence.Entity;
import jakarta.persistence.Id;

@Entity
public class Customer {
    @Id
    @Column(name = "customer_id")
    private Long customerId;

    @Column(name = "full_name")
    private String fullName;
}
