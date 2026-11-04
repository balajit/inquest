package com.example.shopboot;

import java.util.List;
import java.util.Map;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.dao.DataAccessException;
import org.springframework.http.ResponseEntity;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.web.bind.annotation.ExceptionHandler;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.RestController;

/**
 * Situational order reads. Raw SQL strings keep table names visible to static
 * analysis. {@code /orders-buggy} carries the trailing-s typo on purpose:
 * the query fails, the DB error is logged, and the evidence pull joins code,
 * catalog, and logs on the bad name.
 */
@RestController
public class OrderController {
    private static final Logger log = LoggerFactory.getLogger(OrderController.class);

    private final JdbcTemplate jdbc;

    public OrderController(JdbcTemplate jdbc) {
        this.jdbc = jdbc;
    }

    @GetMapping("/orders")
    public List<Map<String, Object>> orders() {
        return jdbc.queryForList("SELECT id, offer_id FROM orders");
    }

    @GetMapping("/orders-buggy")
    public List<Map<String, Object>> ordersBuggy() {
        return jdbc.queryForList("SELECT id, offer_id FROM orderss");
    }

    @ExceptionHandler(DataAccessException.class)
    public ResponseEntity<Map<String, String>> failedLookup(DataAccessException e) {
        // Root cause carries the Postgres verdict; the Spring wrapper does not.
        // The offer-query context keeps the shared triage term in the line.
        log.error(
                "order lookup failed for offer query: {}",
                e.getMostSpecificCause().getMessage());
        return ResponseEntity.internalServerError().body(Map.of("error", "order lookup failed"));
    }
}
