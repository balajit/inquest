# C00 — Operator and Tenancy

Kind-B stateful service. Operators, tenants, users, memberships, and the
session gate; operator records, application profiles, and credential
references land in later phases. Persistence lives in metadata tables.

## Boundary contract

- **Owns:** operator identity, tenant lifecycle (create/archive, no rename),
  user identity (including SSO subjects), membership grants/revocations with
  reasons, derived standing (active iff memberships exist), session
  resolution (exactly one tenant per session), row-level tenant gate.
- **Does-not-own:** profiles and grants (C11 — consumed, never defined),
  intake and runs (C08/C01), evidence and knowledge, secrets storage
  backends (foundation `SecretStore` port).
- **Ships-as:** ports over frozen values; DB-backed stores over one shared
  engine pool; no in-memory stores in `src/`.
- **Interfaces:** `interface.py` gains one port per build step. Requests and
  results are never shared across ports.

## Build order (narrow slice to completion)

```text
component scaffold: manifest, interface, config, README, tests (landed)
identity: operator/tenant/user/membership shapes, standing derivation,
  session gate, sqlite stores (landed)
operator record lifecycle: requested to archived with guards (landed)
application profiles: records, repo resolvability, union checks (landed)
credentials: intake orchestration, GitHub probe, DbSecretStore (landed)
review surfaces: approve/reject, change records, stuck-record sweep (landed)
metadata migrations 0005/0006 with per-table RLS (landed)
deferred: pull API routes, chat session, review-queue UI (later phases)
```

Each build step gates on template conformance, pure-core unit tests, and
clean ruff, mypy strict, and pytest with the coverage floor held.

## Data Storage

`operator`, `tenant`, `inquest_user`, `tenant_membership` on the metadata
chain (migration `0005`), row-level isolation enforced and tested. Later
tables (`operator_record`, `application_profile`, `tenant_credential`,
`profile_change`) arrive with migration `0006`.
