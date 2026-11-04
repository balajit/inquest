-- Shop schema fixture for integration tests.
-- Mirrors the tables referenced by the inline SQL corpus used across
-- C05 unit tests and the integration gateway tests: one parent table
-- (product) and one child table (orders) with a foreign key.

CREATE TABLE product (
    id INT PRIMARY KEY,
    sku TEXT NOT NULL,
    price NUMERIC(10, 2) NOT NULL
);

CREATE TABLE orders (
    id INT PRIMARY KEY,
    product_id INT NOT NULL REFERENCES product (id),
    status TEXT NOT NULL DEFAULT 'open'
);
