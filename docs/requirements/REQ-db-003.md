## REQ-db-003: Datasource analyzer graph with velocity and freshness

Status: draft

Behavior: Once a datasource connection exists, a sweep reads every visible schema, table, view, synonym, column, key, and foreign key into a graph, records one outcome per object (captured, refused with reason, or missing-never-guessed), and tracks row-count velocity plus write freshness over time. Until the connection exists, key-table ranking behaves exactly as today. When the snapshot exists, ranking consumes it whole — metadata and counts together, never one without the other. Counts and outcomes never enter the structure hash used for drift detection, so banked query templates survive every refresh. Structural signals (keys, graph centrality, synonyms) combine with activity signals (write velocity, freshness) to rank the transactional core per schema and globally. The structure hash is audit history only: it records which structure served a run and never admits or refuses an investigation — admission is evaluated against live grants and live table membership on every pull.

Acceptance:

- [ ] A sweep over an estate with mixed grants records one outcome per object with a named reason; no object is silently dropped, and unresolved foreign-key targets and dangling synonyms are listed as missing, never guessed.
- [ ] An authorization death during the sweep aborts the run closed; every other per-object failure records and continues.
- [ ] A table created at zero rows ranks listed-but-dampened; after later count refreshes show growth, the same table promotes without any re-sweep of structure.
- [ ] A launch-day table carrying a created-timestamp column reports write freshness from a single sweep with no prior history.
- [ ] A range-partitioned table refreshes its daily velocity by counting recent partitions only, never a full-table scan.
- [ ] A second sweep with unchanged structure but changed outcomes (e.g. a revoked grant) persists the new outcomes; a count-only refresh never marks structure as changed.
- [ ] The propose surface lists visible tables plus refused tables with reasons; approved scopes stay bare names matched case-insensitively against qualified catalog names.
- [ ] Read-hot and update-hot claims never derive from row counts; the design states the observable source for each hot type.
- [ ] A banked template planned against an older structure still runs when every referenced table resolves under current grants; hash mismatch alone never refuses a pull, and every execution records the structure hash it ran against.
- [ ] A passing verify returns `verified=true` with no sweep started; a separate sweep submit returns the run key at once with 202 and a second submit while it runs returns the same run; a failed sweep leaves `verified` true with the run marked failed and reasoned.
- [ ] The poller captures one raw sample per table per hourly tick into the stats table and folds the snapshot windows in the same transaction; unenrolled, disabled, and running-sweep datasources are skipped; samples older than the retention window are janitor-deleted.
- [ ] Routing grounds frame references on live-verified table presence and flags repos whose claimed owns are absent from the sweep; activity breaks name-overlap ties, and cold tables are consulted later, never excluded.
- [ ] A time-bounded question plans against recent partitions rather than full tables where a partition scheme exists.
- [ ] Refused tables surface to the investigation with named reasons so no-access is distinguishable from no-data; every activity claim carries its as-of timestamp and stale activity is flagged, never load-bearing.

Non-requirements: New database dialects; read-hot inference from counts (explicitly excluded — reads leave no trace in levels); raw per-sample history retention (windows are folded, O(1) per table); Oracle dictionary depth (`DBA_TAB_MODIFICATIONS`, segment statistics) which is a Phase-2 ambition gated on a monitoring credential, not this requirement; automatic refresh scheduling (cadence is caller-driven via staleness).

Traces to: `docs/design/datasource-analyzer.md`, `docs/architecture/ADR-006-datasource-analyzer-graph.md`, components `c06-runtime`, `c12-edge`, `c05-code-intelligence`.
