#!/bin/bash
# Dev-only seed: one database per Inquest chain. Runs once, on first init.
set -e
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname postgres <<-EOSQL
  CREATE DATABASE metadata;
  CREATE DATABASE investigations;
EOSQL
