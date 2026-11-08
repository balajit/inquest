## REQ-db-001: Static database-touchpoint identification for Java and Python

Status: accepted

Behavior: An operator observes every captured checkout report which database systems the checkout declares, which tables and columns the code names, and which framework mappings declare them, without connecting to any live database. Static results are explicitly partial by design: unresolvable and dynamic touchpoints report as unknowns and gaps, and completion against live truth arrives under REQ-db-002. Scan proposes declared touchpoints; a human approves them into the registry and vocabulary before they steer any investigation.

Acceptance:

- [ ] A Java checkout using annotation-mapped entities plus a repository interface plus configuration datasource keys yields declared datasource kinds, entity-to-table bindings, and repository-to-table links with file and line provenance, and no connection value leaves the checkout.
- [ ] A Python checkout using declarative models plus a migration directory plus configuration database URLs yields declared datasource kinds, model-to-table bindings, and migration table mentions with file and line provenance, and no secret value leaves the checkout.
- [ ] Dynamic, concatenated, and otherwise unresolvable touchpoints report as explicit unknowns with the declaring symbol preserved, never as guessed tables.
- [ ] A checkout with no declared database touchpoints reports an explicit empty database section rather than an absent section.
- [ ] An unrecognized database scheme on a datasource-shaped key reports as a visible gap naming the scheme token, never as a supported kind.
- [ ] Every secret-shaped value stays redacted at detection time; findings carry kind plus key plus framework signal only.
- [ ] Static results never claim completeness: the proposal carries its unknown plus gap lists, and live catalog completion is the stated completion path under REQ-db-002.

Non-requirements: Live connection, credential storage, catalog reflection, diagnostic row retrieval, and verification verdicts are explicitly out; the establishing live work arrives under REQ-db-002.

Traces to: `docs/design/db-static-identification.md`, component `c05-code-intelligence`, `components/c05-code-intelligence/tests/test_c05_db_identification.py`.
