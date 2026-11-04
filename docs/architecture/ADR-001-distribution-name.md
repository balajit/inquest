# ADR-001 — Distribution Name `inquest-platform`, Import Root `inquest`

Status: accepted. Date: 2026-11-02.

## Context

The project uses `uv add` for all dependencies, so the PyPI distribution name must install cleanly without colliding with an existing release. A PyPI lookup for `inquest` returns an existing distribution (version 0.4.4, released 2020, inactive since) occupying the bare name. A bare `uv add inquest` from a teammate machine would resolve to that unrelated artifact when local path configuration is absent. The import root `inquest` (`src/inquest`, CLI `inquest`) is already fixed in the operating contract and docs.

## Decision

Publish as distribution `inquest-platform`. Keep the import root `inquest` and the CLI name `inquest`. Distribution name and import name intentionally differ, which the packaging toolchain supports.

## Alternatives Rejected

Keeping distribution name `inquest` — rejected, occupied on PyPI and would misresolve under plain `uv add`.
Renaming the import root to match the distribution — rejected, churn across `src/`, components, docs, and CLI with no packaging benefit.
Unverified namespace variants without a check — rejected, no selection without a registry lookup.

## Consequences

`pyproject.toml` names the distribution `inquest-platform` while the package directory remains `src/inquest`. Install is `uv add inquest-platform`; code imports `inquest`. Docs and runbooks use the distribution name for install commands and the import root for code references. A publish dry-run is required before the first release. Trademark review for the retained word mark remains with the owner.
