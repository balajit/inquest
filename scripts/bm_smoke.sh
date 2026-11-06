#!/bin/bash
# Benchmark smoke: one question, deterministic router. Reads only, prints only.
# Usage: scripts/bm_smoke.sh --estate DIR --questions PATH --corpus PATH --out DIR [--env-file PATH]
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ENV_FILE="${INV_ENV_FILE:-}"
ESTATE=""
QUESTIONS=""
CORPUS=""
OUT=""

while [[ $# -gt 0 ]]; do
  case "$1" in
    --env-file) ENV_FILE="$2"; shift 2 ;;
    --estate) ESTATE="$2"; shift 2 ;;
    --questions) QUESTIONS="$2"; shift 2 ;;
    --corpus) CORPUS="$2"; shift 2 ;;
    --out) OUT="$2"; shift 2 ;;
    -h|--help)
      echo "Usage: scripts/bm_smoke.sh --estate DIR --questions PATH --corpus PATH --out DIR [--env-file PATH]"
      exit 0 ;;
    *) echo "unknown arg: $1" >&2; exit 2 ;;
  esac
done

if [[ -z "$ESTATE" ]]; then echo "missing --estate DIR" >&2; exit 2; fi
if [[ -z "$QUESTIONS" ]]; then echo "missing --questions PATH" >&2; exit 2; fi
if [[ -z "$CORPUS" ]]; then echo "missing --corpus PATH" >&2; exit 2; fi
if [[ -z "$OUT" ]]; then echo "missing --out DIR" >&2; exit 2; fi

if [[ -n "$ENV_FILE" ]]; then
  if [[ ! -f "$ENV_FILE" ]]; then echo "env file not found: $ENV_FILE" >&2; exit 2; fi
  set -a
  # shellcheck disable=SC1090
  source "$ENV_FILE"
  set +a
fi

exec uv run python -m tests.benchmark.cli run \
  --estate "$ESTATE" --questions "$QUESTIONS" --corpus "$CORPUS" --out "$OUT" \
  --only A01 --runs 1 --router deterministic
