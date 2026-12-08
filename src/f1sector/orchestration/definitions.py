"""Dagster definitions: one partition per session, retries, backfills, a Monday schedule.

    dagster dev -m f1sector.orchestration.definitions

Assets:

* ``season_calendar``  lands the season's Jolpica schedule and registers a partition for every
                       qualifying, sprint and race session that has started. Materialize it with
                       ``year: 2024`` and then backfill the ingest job over all partitions to
                       load a whole season.
* ``openf1_session``, ``jolpica_round``, ``fastf1_session``
                       partitioned by session (``2024_05_S``): each lands that session from one
                       source, retried with exponential backoff when a source fails.
* the dbt models       one asset per model (dagster-dbt), downstream of the three sources; the
                       build replays the driver-team snapshot first (see dbt_build.py).
* ``data_quality``     runs f1sector.dq after each build and reports each check as an asset check.

Automation: ``monday_after_race_weekend`` (06:00 UTC every Monday) registers the weekend's
sessions and launches one ingest run per session; ``warehouse_after_ingest`` builds the
warehouse once the last of those runs succeeds.
"""

# No "from __future__ import annotations": Dagster reads Config and resource types from the
# annotations at runtime.
import os
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path

import duckdb
import pandas as pd
from dagster import (
    AssetCheckResult, AssetCheckSeverity, AssetCheckSpec, AssetExecutionContext, AssetKey,
    AssetSelection, Backoff, Config, ConfigurableResource, DagsterRunStatus, Definitions,
    DynamicPartitionsDefinition, Failure, Jitter, MaterializeResult, RetryPolicy, RunRequest,
    RunsFilter, ScheduleEvaluationContext, SkipReason, AssetSpec, asset, define_asset_job, multi_asset,
    run_status_sensor, schedule,
)
from dagster_dbt import DagsterDbtTranslator, DbtCliResource, DbtProject, dbt_assets

from f1sector import dbt_build, dq
from f1sector.ingest import fastf1_cache, jolpica, openf1
from f1sector.ingest.bronze import Bronze
from f1sector.ingest.runner import Runner

SESSIONS = DynamicPartitionsDefinition(name="session")
CODES = ("Q", "S", "R")
INGEST_RETRY = RetryPolicy(max_retries=3, delay=120, backoff=Backoff.EXPONENTIAL, jitter=Jitter.PLUS_MINUS)
WEEKEND_WINDOW = timedelta(days=8)


# Orchestration resource: where bronze, the warehouse and the FastF1 cache live.
class Paths(ConfigurableResource):
    bronze: str = "bronze"
    warehouse: str = "warehouse/f1_dbt.duckdb"
    fastf1_cache: str = "cache"

    def set_dbt_env(self) -> None:
        os.environ["F1_BRONZE"] = str(Path(self.bronze).resolve()).replace("\\", "/")
        os.environ["F1_WAREHOUSE"] = str(Path(self.warehouse).resolve()).replace("\\", "/")


# Orchestration helper: "2024_05_S" -> (2024, 5, "S").
def parse_session(key: str) -> tuple[int, int, str]:
    year, rnd, code = key.split("_")
    return int(year), int(rnd), code


# Orchestration helper: the season's Q, S and R sessions and their start times, from the Jolpica
# schedule in bronze.
def season_sessions(bronze: str | Path, year: int) -> pd.DataFrame:
    manifest = Path(bronze) / "_meta" / "files.parquet"
    if not manifest.exists():
        return pd.DataFrame(columns=["session_id", "start_utc"])
    latest = duckdb.sql(f"""
        SELECT path FROM '{manifest.as_posix()}'
        WHERE source = 'jolpica' AND endpoint = 'races' AND year = {int(year)}
        ORDER BY fetched_at DESC LIMIT 1""").fetchall()
    if not latest:
        return pd.DataFrame(columns=["session_id", "start_utc"])
    races = duckdb.sql(f"SELECT * FROM '{(Path(bronze) / latest[0][0]).as_posix()}'").df()
    rows = []
    for r in races.itertuples():
        for code, col in (("Q", "Qualifying"), ("S", "Sprint"), ("R", None)):
            d = getattr(r, f"{col}_date", None) if col else r.date
            t = getattr(r, f"{col}_time", None) if col else getattr(r, "time", None)
            if isinstance(d, str) and d:
                start = pd.Timestamp(f"{d} {(t or '00:00:00Z').rstrip('Z')}", tz="UTC")
                rows.append({"session_id": f"{year}_{int(r.round):02d}_{code}", "start_utc": start})
    return pd.DataFrame(rows)


# Orchestration helper: the sessions of the race weekend just gone, as of ``now``.
def weekend_sessions(bronze: str | Path, now: datetime) -> list[str]:
    s = season_sessions(bronze, now.year)
    recent = s[(s["start_utc"] <= now) & (s["start_utc"] > now - WEEKEND_WINDOW)]
    return sorted(recent["session_id"])


# Orchestration helper: one ingest run of one source, failing (so RetryPolicy retries) if any unit failed.
def _ingest(context, paths: Paths, source: str, work, allow_missing: bool = False) -> dict:
    bronze = Bronze(paths.bronze)
    run_id = bronze.start_run(source, f"dagster {context.run_id} {context.partition_key if context.has_partition_key else ''}")
    runner = Runner(bronze, run_id)
    try:
        work(runner, lambda a: bronze.log_attempt(run_id, a))
    finally:
        runner.finish()
        bronze.close()
    meta = {"units_landed": runner.landed, "units_final": runner.skipped, "units_failed": runner.failed,
            "rows": runner.rows, "quarantined": runner.quarantined, "ingest_run_id": run_id}
    if runner.failed and not allow_missing:
        raise Failure(f"{source}: {runner.failed} unit(s) failed: {runner.failures[:5]}", metadata=meta)
    return meta


# Orchestration helper: one asset per endpoint of a source, so lineage runs endpoint -> staging model.
def _endpoint_specs(source: str, endpoints) -> list[AssetSpec]:
    return [AssetSpec(["bronze", source, e], group_name="bronze", partitions_def=SESSIONS, kinds={"parquet"})
            for e in endpoints]


class CalendarConfig(Config):
    year: int = datetime.now(timezone.utc).year


@asset(group_name="bronze", kinds={"python"})
def season_calendar(context: AssetExecutionContext, config: CalendarConfig, paths: Paths) -> MaterializeResult:
    """Land the season's Jolpica schedule and register every started Q, S and R session as a partition."""
    def work(runner, log):
        jolpica.Jolpica(jolpica.make_client(log), runner, endpoints=["races"]).run(config.year)

    meta = _ingest(context, paths, "jolpica", work)
    s = season_sessions(paths.bronze, config.year)
    started = sorted(s[s["start_utc"] <= datetime.now(timezone.utc)]["session_id"])
    new = [k for k in started if not context.instance.has_dynamic_partition(SESSIONS.name, k)]
    context.instance.add_dynamic_partitions(SESSIONS.name, new)
    return MaterializeResult(metadata={**meta, "sessions": len(started), "new_partitions": len(new)})


OPENF1_ENDPOINTS = ("meetings", "sessions", *openf1.ENDPOINTS)


@multi_asset(name="openf1_session", specs=_endpoint_specs("openf1", OPENF1_ENDPOINTS), retry_policy=INGEST_RETRY)
def openf1_session(context: AssetExecutionContext, paths: Paths):
    """Every OpenF1 endpoint for one session: telemetry, location, laps, stints, pit stops, intervals, weather, race control."""
    year, _, _ = parse_session(context.partition_key)

    def work(runner, log):
        openf1.OpenF1(openf1.make_client(log), runner).run(year, only_ids=[context.partition_key])

    meta = _ingest(context, paths, "openf1", work)
    for e in OPENF1_ENDPOINTS:
        yield MaterializeResult(asset_key=["bronze", "openf1", e], metadata=meta)


@multi_asset(name="jolpica_round", specs=_endpoint_specs("jolpica", jolpica.ENDPOINTS), retry_policy=INGEST_RETRY)
def jolpica_round(context: AssetExecutionContext, paths: Paths):
    """Jolpica for one session's round: the season schedule and classifications, and the round's lap times."""
    year, rnd, code = parse_session(context.partition_key)
    endpoints = ["races", "results", "sprint", "qualifying"] + (["laps"] if code == "R" else [])

    def work(runner, log):
        jolpica.Jolpica(jolpica.make_client(log), runner, endpoints=endpoints).run(year, rounds=[rnd])

    meta = _ingest(context, paths, "jolpica", work)
    for e in jolpica.ENDPOINTS:
        yield MaterializeResult(asset_key=["bronze", "jolpica", e], metadata=meta)


@multi_asset(name="fastf1_session", specs=_endpoint_specs("fastf1", fastf1_cache.ENDPOINTS))
def fastf1_session(context: AssetExecutionContext, paths: Paths):
    """One session from the local FastF1 cache. The archive behind it no longer serves new
    sessions, so a session missing from the cache is reported, not failed."""
    year, rnd, code = parse_session(context.partition_key)

    def work(runner, log):
        fastf1_cache.FastF1Cache(runner, paths.fastf1_cache).run(year, sessions=(code,), rounds=[rnd])

    meta = _ingest(context, paths, "fastf1", work, allow_missing=True)
    for e in fastf1_cache.ENDPOINTS:
        yield MaterializeResult(asset_key=["bronze", "fastf1", e], metadata=meta)


# The manifest is written by every ingest run, so it is an external asset rather than one's output.
MANIFEST = AssetSpec(["bronze", "meta", "files"], group_name="bronze",
                     description="bronze/_meta/files.parquet, republished by every ingest run.")


class F1Translator(DagsterDbtTranslator):
    """dbt sources map onto the bronze endpoint assets; the telemetry source reads OpenF1's."""

    def get_asset_key(self, dbt_resource_props):
        if dbt_resource_props["resource_type"] == "source":
            source = {"openf1_telemetry": "openf1", "bronze_meta": "meta"}.get(
                dbt_resource_props["source_name"], dbt_resource_props["source_name"])
            return AssetKey(["bronze", source, dbt_resource_props["name"]])
        return super().get_asset_key(dbt_resource_props)

    def get_group_name(self, dbt_resource_props):
        return "warehouse"


dbt_project = DbtProject(project_dir=dbt_build.PROJECT, profiles_dir=dbt_build.PROJECT)
if not dbt_project.manifest_path.exists():  # first load: dbt parse writes target/manifest.json
    dbt_build.dbt("parse")


@dbt_assets(manifest=dbt_project.manifest_path, project=dbt_project, dagster_dbt_translator=F1Translator(),
            exclude="resource_type:snapshot")
def warehouse_models(context: AssetExecutionContext, dbt: DbtCliResource, paths: Paths):
    """Replay the driver-team snapshot for new rounds, then dbt build (incremental by session)."""
    paths.set_dbt_env()
    replayed = dbt_build.replay_snapshot(Path(paths.warehouse).resolve())
    context.log.info(f"snapshot replayed for rounds {replayed}")
    invocation = dbt.cli(["build", "--exclude", "resource_type:snapshot"], context=context)
    yield from invocation.stream()
    # Each Dagster run gets its own target folder; the dbt_test check reads the usual place.
    shutil.copy(invocation.target_path / "run_results.json", dq.RUN_RESULTS)


DQ_CHECKS = ("freshness", "row_count_anomaly", "telemetry_density", "contract", "reconciliation", "dbt_test")


@asset(deps=[warehouse_models], group_name="quality", kinds={"duckdb"},
       check_specs=[AssetCheckSpec(c, asset="data_quality") for c in DQ_CHECKS])
def data_quality(context: AssetExecutionContext, paths: Paths) -> MaterializeResult:
    """Run every data-quality check, append the results to quality.dq_results, report each kind as a check."""
    results = dq.run_all(Path(paths.bronze), Path(paths.warehouse))
    checks = []
    for name in DQ_CHECKS:
        rows = results[results["check"] == name]
        failed, warned = (rows["status"] == "fail").sum(), (rows["status"] == "warn").sum()
        checks.append(AssetCheckResult(
            check_name=name, passed=bool(failed == 0 and warned == 0),
            severity=AssetCheckSeverity.ERROR if failed else AssetCheckSeverity.WARN,
            metadata={"checks": len(rows), "failed": int(failed), "warned": int(warned)}))
    return MaterializeResult(metadata={"checks": len(results)}, check_results=checks)


ingest_job = define_asset_job("ingest_session", selection=[openf1_session, jolpica_round, fastf1_session])
warehouse_job = define_asset_job("build_warehouse", selection=AssetSelection.assets(warehouse_models, data_quality))
calendar_job = define_asset_job("register_season", selection=[season_calendar])


@schedule(cron_schedule="0 6 * * 1", job=ingest_job, execution_timezone="UTC")
def monday_after_race_weekend(context: ScheduleEvaluationContext):
    """Every Monday 06:00 UTC: register the weekend's Q, S and R sessions and ingest each one."""
    paths = Paths()
    now = context.scheduled_execution_time or datetime.now(timezone.utc)
    keys = weekend_sessions(paths.bronze, now)
    if not keys:
        return SkipReason(f"no qualifying, sprint or race session in the {WEEKEND_WINDOW.days} days before {now:%Y-%m-%d}")
    context.instance.add_dynamic_partitions(SESSIONS.name, keys)
    return [RunRequest(partition_key=k, run_key=f"{k}-{now:%Y%m%d}") for k in keys]


@run_status_sensor(run_status=DagsterRunStatus.SUCCESS, monitored_jobs=[ingest_job], request_job=warehouse_job)
def warehouse_after_ingest(context):
    """Build the warehouse when an ingest run succeeds and no other ingest run is still going."""
    busy = context.instance.get_runs(RunsFilter(job_name=ingest_job.name, statuses=[
        DagsterRunStatus.QUEUED, DagsterRunStatus.NOT_STARTED, DagsterRunStatus.STARTING, DagsterRunStatus.STARTED]))
    if busy:
        return SkipReason(f"{len(busy)} ingest run(s) still in progress")
    return RunRequest(run_key=f"after-{context.dagster_run.run_id}")


defs = Definitions(
    assets=[season_calendar, openf1_session, jolpica_round, fastf1_session, MANIFEST, warehouse_models, data_quality],
    jobs=[ingest_job, warehouse_job, calendar_job],
    schedules=[monday_after_race_weekend],
    sensors=[warehouse_after_ingest],
    resources={"paths": Paths(), "dbt": DbtCliResource(project_dir=dbt_project, profiles_dir=str(dbt_build.PROJECT),
                                                        dbt_executable=dbt_build.dbt_executable())},
)
