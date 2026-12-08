# Ingestion: three sources into a bronze Parquet landing zone

`f1sector-ingest` pulls raw data from three sources and lands it unchanged as immutable Parquet. It is the first layer of the medallion layout: bronze (as landed) here, then silver and gold built from it.

| Source | What it has | From | Access |
|---|---|---|---|
| [OpenF1](https://openf1.org) | Car telemetry (speed, throttle, brake, gear, RPM, DRS, about 3.7 Hz), car position on track (x, y, z), laps with sector times and mini-sector segments, stints, pit stops, gaps and intervals, weather, race control messages, drivers | 2023 | REST, 3 requests/s and 30/min free |
| [Jolpica](https://jolpi.ca) (Ergast successor) | Season schedules, race, sprint and qualifying results, lap times and positions | 1950 (results), 1996 (lap times) | REST, 100 rows per page; published 4 requests/s and 500/hour, about 20/minute in practice |
| FastF1 cache | The event schedule, and the laps, classification and race control messages the existing pipeline uses | 2018 | Local only: the live timing archive behind it refuses downloads (see [DATA_SOURCES.md](DATA_SOURCES.md)) |

```bash
f1sector-ingest fastf1  --year 2024                 # from the local cache, no network
f1sector-ingest jolpica --year 2024                 # or --year 1996-2024
f1sector-ingest openf1  --year 2024 -v              # Qualifying, Sprint, Race by default
f1sector-ingest stats                               # rows, sizes, requests, runs
```

Filters: `--endpoint`, `--session` (OpenF1 session names or FastF1 codes), `--session-key` (OpenF1), `--round` (Jolpica, FastF1), `--max-sessions`. `--root` sets the bronze folder (default `bronze/`, not committed).

## Layout

```
bronze/
  openf1/car_data/year=2024/session=9472/driver=1/part-3f9a0c1d2e4b5a6f.parquet
  openf1/laps/year=2024/session=9472/driver=44/part-....parquet
  openf1/weather/year=2024/session=9472/part-....parquet
  openf1/sessions/year=2024/part-....parquet
  jolpica/laps/year=2024/session=01_R/driver=max_verstappen/part-....parquet
  jolpica/results/year=2024/session=01_R/part-....parquet
  fastf1/laps/year=2024/session=01_R/driver=VER/part-....parquet
  _meta/ingest.duckdb
```

Partitions are Hive style (`key=value`), so DuckDB, Spark or dbt read the keys back as columns and skip whole folders when a query filters on them. The driver level exists only where the data is per driver; weather and race control stop at the session. OpenF1 sessions use OpenF1's `session_key`; Jolpica and FastF1 have no session ids, so both use the round and session code (`01_R`, `06_S`, `06_Q`), which keeps the two directly comparable. Linking the three is the job of the entity resolution in the dimensional model.

Rows are stored as the source sent them. The only changes are flattening (Jolpica's nested `Driver.driverId` becomes `Driver_driverId`) and, for FastF1, timedeltas as seconds. Dates stay strings; casting belongs to the silver layer.

**Data contracts.** Before landing, every row is checked against its endpoint's contract in [`contracts.py`](src/f1sector/ingest/contracts.py): required columns, types, and which may be null. A row that breaks it goes to `meta.quarantine` with the reason, and the rest of the batch lands. Every landed file has every contract column, cast to its declared type (a typed null when the source left the key out), so an endpoint has one schema across all its files, whatever a session or season happened to send. See [ORCHESTRATION.md](ORCHESTRATION.md).

## Metadata

`bronze/_meta/ingest.duckdb` holds five tables:

| Table | One row per | Columns |
|---|---|---|
| `meta.files` | landed file | path, source, endpoint, year, session, driver, mode, rows, json_bytes, parquet_bytes, sha256, fetched_at, run_id |
| `meta.watermarks` | fetch unit (endpoint + session, or + driver) | high_water, closed, rows, updated_at, run_id |
| `meta.requests` | HTTP attempt, including every retry | url, attempt, status, elapsed_ms, bytes, error, requested_at |
| `meta.quarantine` | row that broke its data contract | source, endpoint, partition, reason, row as JSON |
| `meta.runs` | command run | started_at, finished_at, units landed / skipped / failed, rows, status (`ok`, `partial`, `interrupted`) |

`json_bytes` is the size of the file's rows as compact JSON, and `sha256` is the hash of those same bytes. The file is named after the hash.

After every run, `meta.files` and `meta.quarantine` are also written to `bronze/_meta/files.parquet` and `quarantine.parquet`. Readers such as dbt and the data-quality checks use those, so they never need the DuckDB file, which a running ingest holds locked.

## Incremental, resumable loads

Every fetch is a *unit*: one endpoint for one session (or one driver in it, for telemetry and location). Each unit has a watermark row, and a unit is **closed** once its session is over and settled (1 day for OpenF1, 3 days for Jolpica results, whose penalties take longer). A rerun:

* skips closed units without making a request, so rerunning a finished backfill costs nothing;
* re-asks open units for new rows only: time series endpoints (`car_data`, `location`, `intervals`, `weather`, `race_control`) are queried with `date>` the high water mark;
* retries every unit that failed last time, since a failure never moves the watermark.

Endpoints land in one of two modes:

* **append** (time series): each fetch lands only the rows after the watermark, as a new file. A partition is the union of its files.
* **snapshot** (laps, stints, pit stops, drivers, results, schedules): each fetch returns the whole table, and a new file lands only when its hash differs from the partition's latest file. The latest file is current and the earlier ones are its history, which is what late corrections such as a post-race penalty need. `--refresh` refetches closed units to pick these up.

**Crash safety.** A file is written to a temporary name and renamed into place, and the manifest rows and watermark change in one transaction afterwards. A crash between the two leaves a file with no manifest row. The next run removes such files on start, and because files are named by content, refetching the same rows reproduces the same file. Nothing is ever duplicated or rewritten.

## Rate limiting, retries, error logging

* **Rate limits.** A sliding window limiter per source keeps under every limit at once: 3 a second and 30 a minute for OpenF1; for Jolpica 2 a second, 20 a minute and 500 an hour. Jolpica publishes 4 a second and 500 an hour, but its request log showed about 110 requests passing at once and then roughly 20 a minute, so the minute window was added from that measurement.
* **Adaptive throttling.** Each 429 doubles a minimum gap between requests (from 0.5 s up to 30 s), and each run of 20 successes halves it again, so a server that enforces less than it publishes is met at the rate it actually allows.
* **Retries.** Any 429 or 5xx, a timeout, or a dropped connection is retried up to 6 times with exponential backoff (1, 2, 4, 8 s and so on, capped at 120 s, with jitter). A `Retry-After` header is honoured when the server sends one. Jolpica sends none and its binding quota is hourly, so its backoff starts at 15 s and is capped at 10 minutes.
* **Errors.** A 4xx other than 429 fails at once, since retrying cannot fix it. OpenF1's 404 means "no rows match the filter" and is treated as an empty result.
* **Logging.** Every attempt, successful or not, is a row in `meta.requests`, so the retry and error rate of a run can be queried afterwards.

## 2024 backfill

Every 2024 qualifying, sprint and race session (24 events, 54 sessions) from all three sources, run on 26 October 2026 (`f1sector-ingest stats`):

| Source | Files | Rows | As JSON | As Parquet | Ratio | Requests | Runtime |
|---|---:|---:|---:|---:|---:|---:|---:|
| OpenF1 | 6,024 | 56,338,423 | 8,231 MB | 357 MB | 23× | 2,512 | 97.6 min |
| Jolpica | 520 | 27,676 | 3.3 MB | 1.5 MB | 2.2× | 314 | 18.5 min |
| FastF1 cache | 1,183 | 41,040 | 23.2 MB | 9.6 MB | 2.4× | none | 1.5 min |
| **Total** | **7,727** | **56,407,139** | **8,257 MB** | **368 MB** | **22×** | | |

* **Telemetry is most of it.** OpenF1's car data (27.5 million rows) and positions (28.2 million) are 99.7% of the rows. Their samples compress hard: car data is 29 times smaller as zstd Parquet than as JSON, positions 20 times. Small tables gain little, and the tiniest files (a driver's stints or pit stops) are larger as Parquet, since each file carries its own schema and footer.
* **OpenF1 ran at its rate limit.** 2,512 requests in 97.6 minutes is 26 a minute against a limit of 30, with no throttling, retries or errors.
* **Jolpica showed why resumable loads matter.** Its first run hit Jolpica's hourly quota (spent partly by an earlier run, stopped to fix a typing bug) and gave up on the last two rounds' lap times after 6 attempts each. Those two units were recorded as failed and their watermarks did not move. The next run, an hour later, fetched exactly those two (1,972 rows in one minute) and skipped the 26 finished units without a request.
* **No row broke its data contract**, so nothing was quarantined.
* **The three sources agree on lap counts** where they overlap. FastF1 has 36,612 laps and OpenF1 36,650, with the difference explained by laps one feed has and the other lacks; Jolpica has 26,574 (races only). Lap by lap, the three are reconciled in [ORCHESTRATION.md](ORCHESTRATION.md).

**Version note.** The metadata database (`_meta/ingest.duckdb`) uses DuckDB's own file format, which is versioned: a file written by DuckDB 2.0 cannot be opened by 1.x. The Parquet files and the manifest are not affected, which is one reason readers use `files.parquet` rather than the database.

## Tests

`tests/test_ingest.py` runs every extractor against fake HTTP servers and never touches the network. It covers:

* the partition paths;
* idempotent writes, plus the manifest's hash, row count and sizes;
* snapshot history: a file is written only when the content changed;
* cleanup of files a crash left without a manifest row;
* a full OpenF1 backfill layout;
* a rerun of a finished backfill making zero requests;
* a rerun after a failure fetching only the failed unit;
* an open session fetching only rows after its watermark;
* retry, backoff and `Retry-After` timings on a fake clock;
* no retry on a 4xx;
* the rate limiter never exceeding any of its windows, and slowing down after 429s;
* Jolpica paging and partitioning;
* contract violations going to quarantine while the rest of the batch lands;
* every file of an endpoint keeping the same column types, even when a column is null throughout one file;
* the manifest published as Parquet after every run.
