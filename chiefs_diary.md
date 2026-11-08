# Chief's diary — Inquest continuity

Date: 2026-11-02. Purpose: everything needed to re-incarnate as chief architect on next open of this directory.

## Naming (locked)

**Inquest** — formal inquiry into causes; investigates issues, banks evidence, reaches verdicts. CLI `inquest`, package `src/inquest`, components `inquest-proof`, `inquest-trace`. Runner-up Baskerville (distinctive), then Ravel. Rejected: Watson (IBM), Sleuth (Spring Cloud Sleuth), Ferret (FerretDB), Verity (prior enterprise mark, highest clearance risk), and **crush-it** (wrong job — promises force where the product promises care; adjacent collision with Charm's Crush agent; hyphen ergonomics; does not compose — kept as internal codename at most). Collision checks for Inquest (PyPI, import root, trademark sanity) are PENDING — run before publishing anything.

## Donor and inventory

Donor: `/Users/rthumm200/workspace/apps/investigation-agent-platform` (547 files: application 167, infrastructure 135, domain 98, ports 48, api 47, integrations 20, mcp 16, harness 9, bootstrap 3, cli 2, root 2). Per-file grounded inventory exists; component assignment validated by parallel deep reads recording actual symbols. Component ids C01–C13 are stable — reuse them in every doc.

## Component triage (per-component gate: adopt / adapt / defer)

- Adopt near-verbatim: C03 proof kernel (`domain/proof/*`), C05 analyzers (Java/Python resolvers, BM25, sidecar v1).
- Adopt logic, rewrite shell: C04 gateway, C02 reasoning core, C08 intake.
- Rebuild to template: C01 orchestration, C11 profiles/onboarding, C09 knowledge/reference, C07 correlation/topology, C13 on demand.
- Defer: full C12 parity, spare C13 adapters (Cognee/Graphiti/Mem0/Neo4j stay optional, never core deps).

Known donor messes to not carry over: 1,360-line `bootstrap/__init__.py`, 2,736-line `api/dependencies.py` with in-memory doubles in `src`, 2,291-line god ORM `persistence/models.py`. Template precedent worth copying: `application/investigation/composition.py` builder-plus-dataclass.

## Structural decisions already taken

- Template: `components/<cNN>-<name>/` with `manifest.py`, `interface.py`, `config.py`, `core/`, `persistence/`, `tests/`. Ports are `runtime_checkable` Protocols with frozen Pydantic envelopes; requests and results never shared.
- Config: frozen models, one `from_env()` per component on `INQUEST_<NAME>_*`, `SecretStr` secrets, nothing else reads the environment.
- Temporal activities stay in C01 and call other components through ports.
- Two databases: metadata (profiles, onboarding, reference, session descriptors) and investigations (runs, evidence, hypotheses, findings, timeline, continuations, jobs). One Alembic chain each, no cross-DB joins.
- OPEN loose end: knowledge sessions straddle the split — current proposal is descriptors in metadata, per-run captures in investigations, joined by fingerprint. Confirm before D1.
- Cross-cutting ships as decorators: `@traced`, `@tenant_scoped`, `@retry_typed`, `@quota_guarded`, `@redacted`, `@budgeted`.
- Fakes live in `tests/doubles/`, never in `src`.

## Session ledger state

IAP ledger (`docs/IAP_Arch_Eng_Recommendations.log` in the donor repo) holds: grounded 547-file inventory (OPEN), build-test-assemble blueprint (OPEN), and this kickoff. Inquest-local ledger convention is defined in `AGENTS.md` as `docs/plans/recommendations.log`, to be created on first entry — it does not exist yet.

## Next actions

1. Run Inquest collision checks (PyPI, trademark sanity).
2. Resolve the knowledge-session home question.
3. Confirm Temporal stays the durable engine.
4. Write the implementer-ready design doc (component verdicts, DB table assignment, golden coverage map).
5. Scaffold `src/inquest` + `components/` and extract C03 first.

## Session overrides (analyzed-repository rule)

- [2026-11-04] Per-instance user direction to analyze an external estate read-only for C04 agent-side scoping (source-code onboarding run). Reason: measure and scope code-retrieval, router, and gateway work against a real multi-service codebase. Identifying strings withheld per the documentation rule — direction, date, scope, and reason recorded here, literals nowhere.
- [2026-11-08] Per-instance owner direction for Phase-0 operator work (docs/plans/oracle-live-verification.md Steps 0-1): target the pre-existing operator catalog datasource rather than provisioning a new one. Scope: Phase-0 live proof only (Edit-modal login, /tmp-only synonym plus COUNT proof); no repo changes. Reason: reuse the established catalog. Identifying strings withheld per the repo-hygiene rule — date, scope, and reason recorded here, literals nowhere.
