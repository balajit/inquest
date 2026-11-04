# Architecture — Inquest

## Component rule

One component is an independent unit with an explicit inside/outside boundary and a library/service/embedded verdict. Every component ships the same template:

```text
components/<cNN>-<name>/
  README.md        # boundary contract: owns, does-not-own, ships-as, interfaces
  manifest.py      # ComponentManifest: id, owns_state, ports, config_model, builder
  interface.py     # runtime_checkable Protocols + frozen Pydantic envelopes only
  config.py        # frozen settings + from_env() on INQUEST_<NAME>_* only
  core/            # domain + application service; no infra imports
  persistence/     # repository impl + migration pointer; stateful components only
  tests/           # unit + contract + golden, named in ComponentTestManifest
```

Component READMEs are the boundary contracts. Directories in `src/` are navigation only; ownership is by component.

## Extraction order (risk-first)

```text
C03 proof kernel → C05 analyzers → C04 gateway → C02 reasoning → C08 intake →
C11 profiles/onboarding → C09 knowledge/reference → C10 findings/reporting →
C07 correlation/topology → C01 orchestration → C12 thin edge
```

C13 foundations grow on demand; the shared `Base`, session plumbing, and RLS stay put while aggregates move with their components.

## Data split

Metadata DB: profiles, onboarding, reference corpora. Investigations DB: runs, evidence, hypotheses, findings, timeline, continuations, jobs, knowledge sessions and artifacts. One Alembic chain per database. No cross-DB joins. See ADR-002.

## Decision records

ADRs live in this directory as `ADR-<NNN>-<slug>.md`. Record: context, decision, alternatives rejected, consequences. Anything affecting a component boundary requires an ADR before code.
