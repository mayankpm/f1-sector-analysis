# dbt transformation layer

The warehouse as a [dbt](https://www.getdbt.com) project on [DuckDB](https://duckdb.org) (dbt-duckdb), reading the bronze Parquet that `f1sector-ingest` lands ([INGESTION.md](INGESTION.md)). It replaces the hand-run SQL files of the first warehouse ([WAREHOUSE.md](WAREHOUSE.md)): the same cleaning and summaries, now with dependencies, incremental builds, tests and lineage, plus the dimensional model ([DATA_MODEL.md](DATA_MODEL.md)), the telemetry layer ([TELEMETRY.md](TELEMETRY.md)) and the quality models ([ORCHESTRATION.md](ORCHESTRATION.md)).

```bash
pip install -e ".[dbt]"
f1sector-dbt build                    # replay new rounds into the snapshot, then dbt build
f1sector-dbt build --full-refresh     # rebuild every incremental model from bronze
f1sector-dbt docs generate            # dbt docs site, with the lineage graph (dbt docs serve)
f1sector-dbt lineage                  # the same graph as a Mermaid flowchart
f1sector-parity --year 2024 --event 1 ... --event 24 --session Q --session S --session R \
    --dbt warehouse/f1_dbt.duckdb --warehouse warehouse/f1.duckdb
```

`f1sector-dbt` runs dbt from [`dbt/`](dbt) with absolute paths to `bronze/` and `warehouse/f1_dbt.duckdb` (override with `--bronze` and `--warehouse`), so the views it creates work from any directory. Any arguments it does not know go to dbt.

## Layers

```mermaid
flowchart LR
    B[(bronze Parquet<br/>+ manifest)] --> S[staging<br/>16 views]
    S --> I[intermediate<br/>cleaning, versions,<br/>entity resolution]
    I --> SN[snapshot<br/>snap_driver_team]
    I --> M[marts<br/>summaries, star schema,<br/>telemetry]
    SN --> M
    M --> Q[quality<br/>three-way reconciliation]
```

| Folder | What is in it | Materialized |
|---|---|---|
| `models/staging` | One view per bronze endpoint: types, UTC timestamps, session ids shared by all sources. FastF1 staging reproduces `load.laps_to_frame` and `load.results_to_frame` exactly. | view |
| `models/intermediate` | `int_laps_imputed` and `int_laps_cleaned` (ports of `01_staging.sql` and `02_clean.sql`), session versions, `int_driver_xref` (entity resolution), driver-team rounds | view, incremental |
| `snapshots` | `snap_driver_team`, the Type 2 history of each driver's seat | snapshot |
| `models/marts/core` | `sector_summary`, `driver_summary` (ports of `03_marts.sql`), `fct_cleaning_reasons` and `fct_imputations` (the old `cleaning_log` split by grain) | incremental |
| `models/marts/dims`, `facts` | The star schema: `dim_event`, `dim_session`, `dim_driver`, `dim_team`, `dim_driver_team`, `fact_lap`, `fact_lap_sector`, `fact_result` | table, incremental |
| `models/marts/telemetry` | `fact_telemetry`, `fct_lap_telemetry`, `fct_mini_sectors`, `mini_sector_dominance` | incremental |
| `models/quality` | `recon_laps_three_way`, `recon_sessions` | table |

## Reading bronze

Each bronze endpoint is a dbt source (`models/sources.yml`) read with `read_parquet(... union_by_name = true)`. Staging joins every file to the manifest (`bronze/_meta/files.parquet`) for its partition keys and fetch time: snapshot endpoints keep only each partition's latest file, append endpoints keep every file. Telemetry is the exception: its 60 million rows are read with Hive partitioning instead, so a filter on the `session=` folder skips other sessions' files entirely (see [TELEMETRY.md](TELEMETRY.md)), and its version comes from the manifest alone.

Every column a model reads is in the endpoint's data contract, and the ingest writes every contract column into every file, so no file of an endpoint lacks one even when the source left a key out.

## Incremental models and late-arriving data

Every model that holds facts (`int_laps_cleaned`, the summaries, the facts, telemetry) is incremental **by session**. Each session has an input version: the latest fetch time of any bronze file feeding it (`int_session_versions`, `int_result_versions`, `int_telemetry_versions`). A build rebuilds exactly the sessions whose version is newer than the one the model last built (`macros/incremental.sql`):

* a pre-hook deletes those sessions from the model, so a session that now yields fewer rows (or none) keeps no stale ones;
* the model's query selects only those sessions, and `delete+insert` on `session_id` writes them back;
* a session's rows carry `_version` and `_loaded_at`, so what was rebuilt when can be queried.

Every rule in the cleaning is local to one session (the 107% rule and outliers are per driver and session), so rebuilding sessions independently gives the same result as a full rebuild. The parity check below is run on full and incremental builds.

**Late corrections.** Bronze keeps snapshot endpoints as history: when Jolpica re-publishes a race classification after a post-race penalty, or FastF1's classification changes, `f1sector-ingest --refresh` lands a new file for that session only if its content changed. That moves the session's version, so the next build rebuilds that session alone: `fact_result` gets the new positions, and in qualifying the `not_counted` rule is re-applied against the new official times. `tests/test_dbt.py` lands both kinds of correction and checks that only the affected sessions are rebuilt.

## Tests

`f1sector-dbt build` runs every test after the model it covers; a failure stops the models downstream of it.

* **Generic tests** in the `_*.yml` files: `unique` and `not_null` on every key, `relationships` from every fact to its dimensions and from the SCD2 to driver and team, `accepted_values` on every coded column (exclusion reasons, session codes, match methods, statuses), and `unique_combination` (a small generic test in `tests/generic`) on every multi-column grain.
* **The six data tests of the first warehouse**, ported as singular tests: `raw_laps_unique`, `raw_classification_unique`, `no_laps_lost` (now checked against bronze), `exclude_reason_accepted`, `included_laps_complete`, `summary_values_consistent`.
* **`driver_team_snapshot_matches_rounds`**: recomputes every driver's seat at the start of every round straight from the classifications and compares it with the replayed snapshot.
* **`driver_xref_acronyms_agree`** (warning): a resolved driver whose acronym differs between sources.

CI builds a small fixture bronze store (`tests/bronze_fixture.py`) and runs `f1sector-dbt build` on it, and `tests/test_dbt.py` checks the dbt output against the pandas pipeline on it, lap by lap.

## Parity with pandas and the first warehouse

_Full 2024 numbers are filled in once the backfill completes._

## Lineage

`f1sector-dbt docs generate` and `dbt docs serve` (from `dbt/`) give the interactive lineage graph; `f1sector-dbt lineage` prints it as Mermaid. The full graph:

<details>
<summary>Every source, model and snapshot</summary>

_Generated after the full build._

</details>
