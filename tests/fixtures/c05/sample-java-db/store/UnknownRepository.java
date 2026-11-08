package com.example.orders.store;

import org.springframework.data.jpa.repository.JpaRepository;

public interface UnknownRepository extends JpaRepository<Ghost, Long> {
}
