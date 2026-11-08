# Oracle live verification — next step

Goal: turn the verified `catalog` datasource into a scoped live catalog plus
key tables for the target tables. Everything below is sequenced; no step
starts until the previous one is green.

## Step 0 — read-only investigation login (operator action, outside the repo)

Use the individual's read-only login as the datasource credential through the
Edit modal, then press Test. Required signal: `SELECT USER FROM DUAL` returns
the investigator's own login — the login investigations run under. The
database service opens for read under this login; individuals never receive
service accounts (those plug in only in production via the secrets manager).
Met 2026-11-08. Do not proceed on red.

## Step 1 — /tmp-only synonym plus COUNT proof (no repo changes)

Against the Step-0 login, from operator scratch only: resolve each target
through `all_synonyms` case-insensitively, then exact `COUNT(*)` with a 30s
`call_timeout` per table. Record output in the operator directory, never the
repo. proof bar: all targets resolve and count. A miss here stops the plan —
do not implement on hope.

## Step 2 — implement synonym resolve plus row counts (repo change)

Only on a Step-1 proof. In `src/inquest/runtime/oracle/` (reflection in `reflect.py`, behind the `DatabaseCatalogPort` seam in `db.py` — consumers never import the dialect child): always-on Oracle synonym resolution in the reflector plus `ReflectedTable.row_count` from the bounded exact count, threaded through the capture path. Unit tests with fakes; no live backend in unit tests. Gates: `uv run ruff check .`, `uv run ruff format --check .`, `uv run mypy src/`, `uv run pytest -q`.

## Step 3 — verify and scoped capture (live, UI-driven)

Test the datasource in the Edit modal, then run catalog capture scoped to
the approved schemas. Expect the targets present with row counts.
Any 4xx/5xx or empty result is a finding, never a weakened assertion.

## Step 4 — key tables over the approved scope

`POST …/repos/{root}/key-tables` against the captured catalog; confirm ranks
in the workspace UI. This closes the loop the Edit-modal work opened:
define → verify → capture → rank.

## Out of scope

Prod Bao seal/TLS, the sync-bridge pool migration, and the DB analyzer
future item stay on their own ledger lines.
