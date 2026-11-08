package com.example.orders.dao;

import org.springframework.jdbc.core.JdbcTemplate;

public class OrderDao {
    private final JdbcTemplate jdbc;

    public OrderDao(JdbcTemplate jdbc) {
        this.jdbc = jdbc;
    }

    public int countOpen() {
        return jdbc.queryForObject("SELECT count(*) FROM orders WHERE status = 'open'", Integer.class);
    }

    public int countBy(String statusColumn) {
        return jdbc.queryForObject("SELECT count(*) FROM orders WHERE " + statusColumn + " = 'open'", Integer.class);
    }
}
