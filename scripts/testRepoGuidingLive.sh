#!/bin/bash
# Diagnose RepoGuidingAgent against LIVE registry and snapshots. Reads only, prints only.
# Usage: scripts/testRepoGuidingLive.sh --tenant TENANT --questions PATH [--questions PATH]... [--env-file PATH] [--only ID]... [--band BAND] [--router deterministic|llm] [--evidence on|off|both] [--export-inventory PATH]
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ENV_FILE="${INV_ENV_FILE:-}"
TENANT=""
QUESTIONS_ARGS=()
ONLY_ARGS=()
BAND=""
ROUTER="deterministic"
EVIDENCE="both"
EXPORT_INVENTORY=""

while [[ $# -gt 0 ]]; do
  case "$1" in
    --env-file) ENV_FILE="$2"; shift 2 ;;
    --tenant) TENANT="$2"; shift 2 ;;
    --questions) QUESTIONS_ARGS+=(--questions "$2"); shift 2 ;;
    --only) ONLY_ARGS+=(--only "$2"); shift 2 ;;
    --band) BAND="$2"; shift 2 ;;
    --router) ROUTER="$2"; shift 2 ;;
    --evidence) EVIDENCE="$2"; shift 2 ;;
    --export-inventory) EXPORT_INVENTORY="$2"; shift 2 ;;
    -h|--help)
      echo "Usage: scripts/testRepoGuidingLive.sh --tenant TENANT --questions PATH [--questions PATH]... [--env-file PATH] [--only ID]... [--band BAND] [--router deterministic|llm] [--evidence on|off|both] [--export-inventory PATH]"
      exit 0 ;;
    *) echo "unknown arg: $1" >&2; exit 2 ;;
  esac
done

if [[ -z "$TENANT" ]]; then echo "missing --tenant TENANT" >&2; exit 2; fi
if [[ -z "$EXPORT_INVENTORY" ]] && ((${#QUESTIONS_ARGS[@]} == 0)); then echo "missing --questions PATH" >&2; exit 2; fi

if [[ -n "$ENV_FILE" ]]; then
  if [[ ! -f "$ENV_FILE" ]]; then echo "env file not found: $ENV_FILE" >&2; exit 2; fi
  set -a
  # shellcheck disable=SC1090
  source "$ENV_FILE"
  set +a
fi

CMD=(
  uv run python "$ROOT/drivers/diagnose_repo_agent_live.py"
  --tenant "$TENANT"
  "${QUESTIONS_ARGS[@]}"
  --router "$ROUTER"
  --evidence "$EVIDENCE"
)
if ((${#ONLY_ARGS[@]})); then CMD+=("${ONLY_ARGS[@]}"); fi
if [[ -n "$BAND" ]]; then CMD+=(--band "$BAND"); fi
if [[ -n "$EXPORT_INVENTORY" ]]; then CMD+=(--export-inventory "$EXPORT_INVENTORY"); fi
exec "${CMD[@]}"
