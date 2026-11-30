-- Situational shop schema. Mirrors the shop domain: one parent table
-- (product) and one child table (orders) with a foreign key. offer_id keeps
-- the shared triage query term inside table snippets. The temporal columns on
-- orders exist for replay proofs: a fixed effective window plus a hierarchy
-- level, so window/max-effective/max-level plans execute against live rows.
CREATE TABLE product (
    id INT PRIMARY KEY,
    sku TEXT NOT NULL,
    offer_id INT NOT NULL
);

CREATE TABLE orders (
    id INT PRIMARY KEY,
    product_id INT NOT NULL REFERENCES product (id),
    offer_id INT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open',
    valid_from TIMESTAMPTZ NOT NULL DEFAULT '2024-05-01T00:00:00Z',
    valid_to TIMESTAMPTZ DEFAULT NULL,
    level INT NOT NULL DEFAULT 1
);

INSERT INTO product (id, sku, offer_id) VALUES (1, 'sku-1', 28000);
INSERT INTO orders (id, product_id, offer_id, status) VALUES (1, 1, 28000, 'open');
