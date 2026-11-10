# Org capture: one-shot concurrent run with listed failures

Status: implemented. Adversarial review passed with findings resolved in the build; gates below are green.

Locked decisions (operator, 2026-11-07):

- Registry keeps one branch per repo (the default). An investigation naming another branch gets an ephemeral on-demand checkout, TTL-pruned, never a registry row.
- One-shot full-org run at concurrency 4. The UI polls progress and stages; no batching, no resume table.
- Failed repos are listed in a separate group with a platform indicator (`auth_failed`, `not_found`, `timeout`, `failed`). No token-retry cycle; the operator acts outside the system.

## D1 — Canonical identity is lowercase; display form is kept

`_canonical_root` lowercases `org/repo` for keys, dest dirs, and registry lookups. The typed form rides along in `evidence.display_root` so the UI still renders `Acme/Shop`.

Every seam lowercases or the repo splits in two: capture (`_canonical_root`), checkout path (`_checkout_dir`), scan, validate org expansion, registry `get`/`record`. One missed seam is a silent fork — the unit gate pins all five.

Existing rows with uppercase roots need a backfill migration before this lands, or old and new rows for the same repo coexist. Backfill first, code second.

## D2 — One branch stored; overrides are ephemeral

Canonical checkout: `$INQUEST_CLONE_BASE/<operator>/<tenant>/<org>/<repo>` (single-segment anchors collapse to `$INQUEST_CLONE_BASE/<operator>/<tenant>/<repo>`), default branch only, refresh resets to remote head. `INQUEST_CLONE_BASE` sets the home and the system tempdir is the last resort — checkouts are persistent, never temp-scoped.

An investigation carrying `branch_overrides: {repo_root: branch}` resolves each to a sibling dir `<repo>@<branch>`, cloned on demand with the active application profile credential. Sibling dirs are never registry rows, never move the stored revision, and die by TTL.

Janitor: no daemon exists, so pruning is opportunistic — every capture/scan act sweeps expired sibling dirs, plus a startup sweep in serve lifespan. Neglect here is disk exhaustion; the sweep logs what it drops with digests, never contents.

## D3 — Run shape: detached task, polled status, fail fast on auth

`POST .../orgs/capture` verifies the token first (existing `GitHubClient.verify`-shaped probe: dead token fails in seconds, not after 500 failures), then returns `run_id` and works in a detached `asyncio.Task`. `GET .../orgs/captures/{run_id}` reports stage counts plus the good list plus the failure group. Restart or reload loses the run; re-running is cheap because pinned revisions make captured repos no-ops.

Concurrency 4 rides a **dedicated clone executor**, not the shared 4-worker blocking bridge — four clones would otherwise saturate the bridge the whole data plane shares (Oracle reflect, sync C05 search in fan-out) and stall live investigations behind a bulk import. Separate pool, same `run_blocking` shape.

Circuit breaker inside the run: 3 consecutive `auth_failed` aborts the run and marks the remainder `skipped-auth`. Same signal, fraction of the time.

## D4 — Failures listed, not re-processed

Each repo lands in exactly one bucket: `captured` (with pinned revision), `auth_failed`, `not_found`, `timeout`, `failed`, `skipped-auth`. The status read carries the credential name tried per bucket — the audit trail for which token saw what. The failure panel is a separate UI group so misses are never buried in the success list. Truncation (1000-repo provider cap) surfaces as a bucket-level indicator, same as validate's `org-truncated` warning.

## D5 — Transfer detection needs a provider id

A renamed org leaves a stale row plus a fresh row claiming the same services. The fix is a `remote_id` recorded at capture: a second root claiming an already-recorded id under the same tenant returns `transferred` naming the surviving root instead of duplicating.

Cost: `GitHubRepo` and `InventoryRepo` carry no provider id today — the list parser must read it from the API response, and the registry needs a nullable `remote_id` column plus lookup. Small, but it is a migration plus two model changes, not a free check.

## D6 — Per-dest lockfile with timeout

Second writer to the same dest fails closed `capture-in-progress`. Markers carry owner plus timestamp; stale markers expire by timeout (crash-safe) rather than living forever. Same discipline covers ephemeral sibling dirs when two investigations pull one branch at once.

## D7 — Scan stays out of the run

Cloning is cheap; scanning is what burns time (tree-sitter over full checkouts). The run does enumerate, clone, record. Scan stays the existing per-repo act, invoked on demand. A 500-repo org run finishes in minutes, not hours, and scan load spreads across operator sessions instead of one request.

## D8 — Org rows have no asserted services

`RepositoryDetails` requires `services` and `datasources` (min_length=1); org auto-capture has nobody asserting them. Mining services then recording them as asserted breaks the scan-slice contract (services asserted, proposals never write).

Resolution: org rows record mined services flagged `evidence.provisional: true`, and validate surfaces a `provisional-services` warning until a human adopts via the existing PATCH route. Provisional rows route and serve evidence — they are honest about being unreviewed, not blocked waiting for review.

## D9 — Chained per-profile pipeline with persisted candidates
D7 excluded analysis from the bulk org run. The per-profile path chains
further: read org → list repos → save candidates → clone → analyze, one
selected root at a time.

- `profile_repo_candidate` persists the enumeration: one row per
  (profile, repo) with the denormalized org, admin `selected` flag, and a
  `known → stale → queued → cloning → analyzing → done` stage plus the
  closed outcome vocabulary. Enumeration upserts (new rows enter known and
  unselected, vanished repos flip stale); only the admin flips selection;
  only the worker advances stages; select-all skips captured-done unless
  roots are named explicitly, so reprocessing stays opt-in.
- Saving a profile with orgs enumerates inline: store the claim, list each
  org, persist the snapshots, return the profile plus per-org
  `{known, new, stale}` reports. Enumeration is best effort per org and
  never fails the save. Orgs normalize to bare logins on write; disclaiming
  an org drops its snapshots; deleting the profile cascades candidates
  while registry evidence stays.
- The selected run clones on the dedicated clone pool (concurrency 4,
  lockfile, transfer check, probe-first token verify, 3-strike auth abort —
  same discipline as D3/D4), then analyzes each finished checkout on a
  separate 2-worker pool (services, datasource kinds, owned tables, with
  per-part fallbacks to slug/root scope, never failing the capture),
  records with `evidence.analyzed: true` plus `provisional: true`, and
  stamps the candidate `done` with its outcome.
- Stage advancement is the durable progress record: polling reads candidate
  stages, so a lost run process resumes from persisted state instead of
  amnesia. Stage writes validate against the vocabulary and fail fast;
  an unvalidatable stage must never reach the row.
- The UI renders persisted candidates under claimed orgs with status pills,
  per-row Select/Capture-now/Reprocess, Select-all, Process-selected with
  count, two-step Process-all with an include-captured flag, and roster
  refresh; while any candidate is pre-done it polls the run status every
  2s and writes the returned candidate snapshot straight into the table.

## D10 — Single capture inherits the bound profile's credential

Credentials are captured once at definition, never re-asked per click.
`POST .../repos/capture` resolves its token as: explicit body credential
wins; empty body inherits the first profile (by name) binding the repo
whose stored credential still exists; no binding means anonymous (public
remotes keep working, private ones fail at clone with the typed auth
error). A bound profile naming a gone credential fails closed naming it,
matching the org flow's unknown-credential refusal. The chosen source is
DEBUG-logged (explicit, profile name, or anonymous); secret material never
is. Scan's branch-override path keeps requiring its explicit credential —
a branch checkout is a deliberate admin act, not a re-capture.

## D11 — Missing checkouts self-heal for admins

Scan and key-tables re-clone a registered repo whose checkout is gone
instead of failing it: remote from the recorded `display_root` (canonical
fallback), token via the capture inheritance chain (profile-bound, else
anonymous), same lock and typed errors as capture. Members never trigger
clones — the clone act stays admin-only — and keep the actionable 404
`next=capture`. Auth failures surface as 400 naming the token, never a
misleading 404.

## Adversarial findings

| # | Finding | Severity | Resolution |
|---|---|---|---|
| 1 | Concurrency 4 on the shared 4-worker bridge starves the data plane | High | Dedicated clone executor (D3) |
| 2 | One-shot 500-repo run outlives HTTP/proxy timeouts | High | Detached task plus polled status (D3) |
| 3 | No asserted services for org rows vs min_length=1 model | High | Provisional flag plus warning (D8) |
| 4 | Lowercase split-brain if one seam misses; legacy uppercase rows | High | All-five-seams gate plus backfill-first (D1) |
| 5 | Crash-stale lockfile blocks a dest forever | Medium | Timeout expiry (D6) |
| 6 | Ephemeral dirs grow without a janitor | Medium | Opportunistic sweep plus startup sweep (D2) |
| 7 | Whole-org `auth_failed` wastes hundreds of attempts | Medium | Probe-first plus 3-strike abort (D3, D4) |
| 8 | Transfer detection has no id to key on | Low | `remote_id` through inventory to registry (D5) |
| 9 | Dev `--reload` kills in-flight runs | Low | Documented; re-run is cheap via revision no-ops |
| 10 | 1000-repo provider cap silently drops the tail | Low | Truncation indicator on the run (D4) |

## Routes

- `POST .../applications/{name}/orgs/capture` — `{org, credential}` → `{run_id}` immediately; work proceeds detached.
- `GET .../orgs/captures/{run_id}` — stage counts, good list with revisions, failure group with indicators, credential name per bucket.
- Unchanged: `capture_inventory` (enumerate only), single `repos/capture` (the primitive the run calls per repo), scan, validate, PATCH adopt.

## UI contract

Org picker from inventory, credential select, start. Run view with stage progress, good list, and a separate failure panel — own group, typed indicator per repo, credential named. No token field on the failure path; nothing to retry inside the system.

## Gates

Unit: lowercase at all five seams, transfer naming, 3-strike abort, provisional warning, ephemeral TTL sweep. Fixture: org-shaped fake (good plus auth-failed plus missing plus timeout members). `ruff`, `mypy`, `pytest` clean (899 passed, 7 skipped units-only); real-git integration proof in `tests/integration/test_org_capture_run.py` green; integration run per repo rule at component completion.

## Future: datasource (DB) analyzer

Code mining only sometimes finds schemas — they are often undeclared in
source and bound to database users/roles instead. Once a datasource's
physical connection is defined and verified, a datasource-side analyzer
should kick in: reflect live schemas and tables through the verified
credential, map user-to-schema bindings, and fill the gaps code analysis
cannot see. Mined code claims and reflected catalog facts meet in the
repo's datasource mapping, with the author resolving conflicts. Not
started; the chained path above is unchanged.
