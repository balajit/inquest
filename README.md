# Inquest

Composable investigation platform, rebuilt ground-up. Same goal as its predecessor: investigate system issues, bank evidence, verify claims, reach defensible conclusions. Clean component boundaries, testable units, adoptable composition.

## Component map

| Component | Responsibility |
|---|---|
| C01-Orchestration | Investigation lifecycle, Temporal workflows and activities, S7 continuations, replay |
| C02-Reasoning | Coordinator, context compiler, memory, planner, LLM adapters |
| C03-Verification-Proof | VerificationEngine, ConclusionGate, closed proof rules (pure library) |
| C04-Evidence-Gateway | Sanctioned evidence facade, selector, retrieval ledger |
| C05-Code-Intelligence | Parsers, graph, BM25, Java/Python fact resolvers |
| C06-Runtime-State | Elastic, Oracle, Postgres, logs, API probe, MCP broker |
| C07-Correlation-Topology | Correlation engine, timeline, journey, topology |
| C08-Intake-Triage | Fingerprinting, batch, disposition, collection frontier |
| C09-Knowledge-Reference | Capture, retrieval, janitor, reference docs |
| C10-Findings-Reporting | Clusters, aggregate reports, verdict rendering |
| C11-Profile-Onboarding | Profiles, generator, tenant onboarding and dispatch |
| C12-Edge | REST, MCP, CLI, chat |
| C13-Foundations | Persistence, messaging, scheduling, secrets, security, config, telemetry, artifacts |

Full per-file donor inventory: `docs/architecture/` (to be ported from the predecessor inventory during extraction).

## Data split

- **Metadata DB:** profiles, onboarding, reference corpora, knowledge session descriptors.
- **Investigations DB:** runs, evidence, hypotheses, findings, timeline, continuations, jobs.
- No cross-DB joins. One Alembic chain per database.

## Layout (target)

```text
src/inquest/
components/<cNN>-<name>/  # manifest.py interface.py config.py core/ persistence/ tests/
bootstrap/                # thin assembler over per-component builders
docs/
  architecture/ design/ requirements/ plans/
```

## Start here

1. Read `AGENTS.md` — the operating contract (standards, naming, best practices, restrictions).
2. Read `docs/architecture/README.md` — how components are defined and extracted.
3. Read `docs/plans/README.md` — phase order and per-component adopt/adapt/defer gates.
4. Role prompts live in `docs/plans/prompts/` (architect, developer, devops).

## Status

Scaffold phase. No components extracted yet. First extractions: C03 proof kernel, then C05 analyzers.
