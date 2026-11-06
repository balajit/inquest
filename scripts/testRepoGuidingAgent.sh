#!/bin/bash
# Diagnose RepoGuidingAgent against external question files. Reads only, prints only.
# Usage: scripts/testRepoGuidingAgent.sh --questions PATH [--questions PATH]... --corpus PATH [--env-file PATH] [--only ID]... [--band BAND] [--router deterministic|llm]
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ENV_FILE="${INV_ENV_FILE:-}"
QUESTIONS_ARGS=()
CORPUS=""
ONLY_ARGS=()
BAND=""
ROUTER="deterministic"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --env-file) ENV_FILE="$2"; shift 2 ;;
    --questions) QUESTIONS_ARGS+=(--questions "$2"); shift 2 ;;
    --corpus) CORPUS="$2"; shift 2 ;;
    --only) ONLY_ARGS+=(--only "$2"); shift 2 ;;
    --band) BAND="$2"; shift 2 ;;
    --router) ROUTER="$2"; shift 2 ;;
    -h|--help)
      echo "Usage: scripts/testRepoGuidingAgent.sh --questions PATH [--questions PATH]... --corpus PATH [--env-file PATH] [--only ID]... [--band BAND] [--router deterministic|llm]"
      exit 0 ;;
    *) echo "unknown arg: $1" >&2; exit 2 ;;
  esac
done

if ((${#QUESTIONS_ARGS[@]} == 0)); then echo "missing --questions PATH" >&2; exit 2; fi
if [[ -z "$CORPUS" ]]; then echo "missing --corpus PATH" >&2; exit 2; fi

if [[ -n "$ENV_FILE" ]]; then
  if [[ ! -f "$ENV_FILE" ]]; then echo "env file not found: $ENV_FILE" >&2; exit 2; fi
  set -a
  # shellcheck disable=SC1090
  source "$ENV_FILE"
  set +a
fi

CMD=(
  uv run python "$ROOT/drivers/diagnose_repo_agent.py"
  "${QUESTIONS_ARGS[@]}"
  --corpus "$CORPUS"
  --router "$ROUTER"
)
if ((${#ONLY_ARGS[@]})); then CMD+=("${ONLY_ARGS[@]}"); fi
if [[ -n "$BAND" ]]; then CMD+=(--band "$BAND"); fi
exec "${CMD[@]}"
