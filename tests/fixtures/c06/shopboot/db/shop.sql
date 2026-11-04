-- Situational shop schema. Mirrors the shop domain: one parent table
-- (product) and one child table (orders) with a foreign key. offer_id keeps
-- the shared triage query term inside table snippets.
CREATE TABLE product (
    id INT PRIMARY KEY,
    sku TEXT NOT NULL,
    offer_id INT NOT NULL
);

CREATE TABLE orders (
    id INT PRIMARY KEY,
    product_id INT NOT NULL REFERENCES product (id),
    offer_id INT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open'
);

INSERT INTO product (id, sku, offer_id) VALUES (1, 'sku-1', 28000);
INSERT INTO orders (id, product_id, offer_id, status) VALUES (1, 1, 28000, 'open');
