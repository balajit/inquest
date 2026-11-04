# shopboot — situational shop service for Inquest integration tests

Small Spring Boot service (Java 21) that manufactures the exact situation the
triage cross-check needs: a healthy order read plus a misspelled-table read
whose Postgres error is logged and shipped to Elasticsearch.

## What it proves

- `GET /orders` runs `SELECT id, offer_id FROM orders` (healthy control).
- `GET /orders-buggy` runs `SELECT id, offer_id FROM orderss` (trailing-`s`
  typo on purpose) → HTTP 500; the `relation "orderss" does not exist`
  error is logged with the `X-Tenant` header value (`tenant_id`, default `t`).
- Raw `JdbcTemplate` SQL keeps table names visible to static analysis; JPA
  derived queries would hide them.

## Shipping

Logs go straight to Elasticsearch over REST (`EsShipperAppender`, no
Logstash/Beats hop while the suite is small) into index `logs-t-shopboot`
(`ES_INDEX` overrides). Every doc carries `tenant_id`, `message`,
`@timestamp`, plus `exception`/`stack_trace` on errors.

## Run standalone

```bash
docker network create shopboot
docker run -d --name shopboot-pg --network shopboot \
  -e POSTGRES_USER=shop -e POSTGRES_PASSWORD=shop -e POSTGRES_DB=shop \
  -v "$PWD/db/shop.sql:/docker-entrypoint-initdb.d/shop.sql:ro" \
  postgres:16
docker run -d --name shopboot-es --network shopboot \
  -e discovery.type=single-node -e xpack.security.enabled=false \
  docker.elastic.co/elasticsearch/elasticsearch:8.12.1
docker build -t shopboot .
docker run --name shopboot-app --network shopboot -p 8080:8080 \
  -e SPRING_DATASOURCE_URL=jdbc:postgresql://shopboot-pg:5432/shop \
  -e SPRING_DATASOURCE_USERNAME=shop -e SPRING_DATASOURCE_PASSWORD=shop \
  -e ES_URL=http://shopboot-es:9200 shopboot
curl localhost:8080/orders
curl -H 'X-Tenant: t' localhost:8080/orders-buggy
```

## Expand later

Add a write path (`POST /orders`) for richer log volume, or a second
misspelled join, as Inquest's needs grow. Keep endpoints raw-SQL so table
names stay visible to the static passes.
