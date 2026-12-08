# Orchestration and data quality

[Dagster](https://dagster.io) runs the pipeline: one partition per session, retries on failing sources, season backfills, and a schedule for the Monday after each race weekend. Data contracts guard the landing, and data-quality checks run after every build, with their results kept over time.

```bash
pip install -e ".[orchestration]"
dagster dev -m f1sector.orchestration.definitions     # UI at http://localhost:3000
f1sector-dq                                           # the data-quality checks on their own
```

## Assets

```mermaid
flowchart LR
    CAL[season_calendar] -.registers partitions.-> P((session<br/>partitions))
    P --> O[openf1_session<br/>11 endpoint assets]
    P --> J[jolpica_round<br/>5 endpoint assets]
    P --> F[fastf1_session<br/>4 endpoint assets]
    O --> D[dbt models<br/>one asset each]
    J --> D
    F --> D
    D --> Q[data_quality<br/>5 asset checks]
```

| Asset | Partitioned | What it does |
|---|---|---|
| `season_calendar` | no (config: year) | Lands the season's Jolpica schedule and registers a partition for every qualifying, sprint and race session that has started. |
| `openf1_session` | by session | Every OpenF1 endpoint for one session, as eleven assets (`bronze/openf1/car_data`, ...), so the lineage runs from each endpoint to the dbt model that reads it. |
| `jolpica_round` | by session | The season schedule and classifications, and that round's lap times for a race. |
| `fastf1_session` | by session | One session from the local FastF1 cache. The archive behind it no longer serves sessions, so one missing from the cache is reported in the metadata, not failed. |
| dbt models | no | One asset per model (dagster-dbt). The run first replays the driver-team snapshot for any new rounds, then runs `dbt build`; the models are incremental by session, so only new or corrected sessions are rebuilt. |
| `data_quality` | no | Runs the checks below and reports each kind as an asset check. |

Partitions are dynamic and named like everything else downstream: `2024_05_S` is the 2024 round 5 sprint.

## Automation, retries and backfills

* **Schedule.** `monday_after_race_weekend` runs at 06:00 UTC every Monday. It reads the season's calendar from bronze, registers the qualifying, sprint and race sessions of the previous 8 days as partitions, and launches one ingest run per session. A week without a race is skipped, with the reason.
* **Sensor.** `warehouse_after_ingest` builds the warehouse (dbt and data quality) once an ingest run succeeds and no other ingest run is still queued or running, so a weekend's three sessions produce one build.
* **Retries.** The OpenF1 and Jolpica assets have a retry policy: 3 retries, starting at 2 minutes, doubling, with jitter. These sit on top of the HTTP retries inside each request ([INGESTION.md](INGESTION.md)). An asset run fails only when a fetch unit is still failing after those, and its retry then resumes from the watermarks, so it refetches only the failed units.
* **Backfills.** To load a season, materialize `season_calendar` with `year: 2024` (job `register_season`), then launch a backfill of the `ingest_session` job over all partitions from the UI. Each partition is an independent run that Dagster can run in parallel, retry, and re-run. Rate limits are per process, so keep the backfill's run concurrency at 1 for OpenF1.

## Data contracts and quarantine

Every endpoint has a contract in [`contracts.py`](src/f1sector/ingest/contracts.py): the columns it must send, each with a type and whether it may be null. Every column the dbt models read is in it. At landing:

* a row with a required column missing or a value of the wrong type (a number sent as text, say) is not landed. It goes to `meta.quarantine` with the reason and the row as JSON, and the rest of the batch lands as usual;
* every landed file has every contract column, cast to its declared type, as a typed null when the source left it out. So the schema of an endpoint is the same in every file, and a model never meets a missing column;
* columns a contract does not list are allowed through, since sources add fields over time.

The quarantine is published to `bronze/_meta/quarantine.parquet` after every run, and the `contract` check reports it.

## Data-quality checks

`f1sector-dq` (and the `data_quality` asset) runs these, and **appends every result to `quality.dq_results`** in the warehouse with the run's id and time, so each check's history is kept; `quality.dq_latest` is the latest result of each.

| Check | Scope | Fails or warns when |
|---|---|---|
| `freshness` | per source | A qualifying, sprint or race session that ended more than a day ago (three for Jolpica, whose results take longer to settle) has nothing landed, for any year the source covers. |
| `row_count_anomaly` | per source, endpoint and kind of session | A session's row count is more than 3.5 robust standard deviations (median and MAD) from the other sessions of the same kind: warn, with the z score. |
| `contract` | per source and endpoint | Any row was quarantined (warn), or more than 1% of the endpoint's rows (fail). |
| `reconciliation` | per session | Fewer than 99% of laps compared agree to the millisecond across FastF1, OpenF1 and Jolpica (warn), or fewer than 95% (fail). |
| `dbt_test` | per dbt test | The test failed or warned in the last build. |

### Three-way reconciliation

`quality.recon_laps_three_way` lines up every lap as each source has it: FastF1 and OpenF1 both record F1's live timing feed, independently, and Jolpica's lap times come from the official results service (races only). Laps are matched on session, the driver resolved across sources (see [DATA_MODEL.md](DATA_MODEL.md)), and lap number, and each gets a result: `match` (to the millisecond), `explained`, `MISMATCH` or `single_source`.

**What it found.** On the first race checked, Bahrain 2024, 1,109 of 1,129 laps matched across all three. All 20 others were lap 1, where FastF1 equals Jolpica exactly and OpenF1 is about 0.4 s longer: the live feed has no lap 1 time in a race, so FastF1 copies Jolpica's official one ([DATA_SOURCES.md](DATA_SOURCES.md)), while OpenF1 times lap 1 itself from a different start reference. Those laps are classed `explained`, with that note. Two laps had no time in FastF1 but agreed between OpenF1 and Jolpica.

_Full season results are filled in once the backfill completes._

## CI

GitHub Actions on Python 3.10 and 3.12, on every push:

* `pytest`: the unit tests, plus `tests/test_dbt.py` (dbt on fixture data against pandas, the SCD2, entity resolution, telemetry features, incremental rebuilds and late corrections) and `tests/test_orchestration.py` (the Dagster definitions, the Monday schedule, a partition run against a fake OpenF1, and the dbt and data-quality assets);
* `f1sector-dbt build` on the fixture bronze store (`tests/bronze_fixture.py`): every model, the snapshot replay and every dbt test;
* `f1sector-dq` on the result, which reports only: the fixture's second round has no laps by design, so freshness fails.
