from datetime import datetime, timezone

import duckdb
import pytest

pytest.importorskip("dagster", reason="Dagster not installed (pip install -e .[orchestration])")
pytest.importorskip("dagster_dbt")

import bronze_fixture  # noqa: E402
from dagster import (  # noqa: E402
    Failure, build_asset_context, build_schedule_context, instance_for_test, materialize,
)
from test_ingest import FakeSession, no_limit, openf1_handler, openf1_world  # noqa: E402

from f1sector.ingest import openf1  # noqa: E402
from f1sector.ingest.http import Client  # noqa: E402
from f1sector.orchestration import definitions as d  # noqa: E402

MONDAY_AFTER_ROUND_2 = datetime(2024, 3, 11, 6, 0, tzinfo=timezone.utc)


# Fixture: the fixture bronze store, written once for this module.
# Each test gets its own temporary instance; a shared ephemeral one breaks on newer Dagster
# once an earlier instance_for_test() has cleaned up.
@pytest.fixture
def instance():
    with instance_for_test() as inst:
        yield inst


@pytest.fixture(scope="module")
def bronze(tmp_path_factory):
    root = tmp_path_factory.mktemp("orchestration") / "bronze"
    bronze_fixture.build(root)
    return root


# The definitions load, with one partitioned asset per source endpoint, retries and the schedule.
def test_definitions():
    repo = d.defs.get_repository_def()
    assert {j.name for j in repo.get_all_jobs()} >= {"ingest_session", "build_warehouse", "register_season"}
    assert d.monday_after_race_weekend.cron_schedule == "0 6 * * 1"
    assert d.openf1_session.partitions_def == d.SESSIONS
    assert d.openf1_session.op.retry_policy.max_retries == 3
    keys = {k.to_user_string() for k in repo.asset_graph.get_all_asset_keys()}
    assert {"bronze/openf1/car_data", "bronze/jolpica/results", "bronze/fastf1/laps", "marts/fact_lap",
            "data_quality"} <= keys


# The Monday schedule picks the weekend just gone from the Jolpica calendar, registers its
# sessions as partitions and asks for one ingest run each.
def test_monday_schedule(bronze, monkeypatch):
    monkeypatch.chdir(bronze.parent)
    assert d.weekend_sessions(bronze, MONDAY_AFTER_ROUND_2) == ["2024_02_Q", "2024_02_R", "2024_02_S"]
    with instance_for_test() as instance:
        ctx = build_schedule_context(instance=instance, scheduled_execution_time=MONDAY_AFTER_ROUND_2)
        requests = d.monday_after_race_weekend(ctx)
        assert sorted(r.partition_key for r in requests) == ["2024_02_Q", "2024_02_R", "2024_02_S"]
        assert set(instance.get_dynamic_partitions("session")) == {"2024_02_Q", "2024_02_R", "2024_02_S"}
        # A week with no race weekend is skipped.
        quiet = build_schedule_context(instance=instance,
                                       scheduled_execution_time=datetime(2024, 4, 1, 6, tzinfo=timezone.utc))
        assert "no qualifying" in d.monday_after_race_weekend(quiet).skip_message


# One session partition of the OpenF1 asset lands that session (against a fake OpenF1).
def test_openf1_partition_lands_one_session(instance, tmp_path, monkeypatch):
    fake = lambda on_attempt=None, **kw: Client("openf1", openf1.BASE_URL, no_limit(),  # noqa: E731
                                                session=FakeSession(openf1_handler(openf1_world())),
                                                empty_statuses=frozenset({404}), on_attempt=on_attempt)
    monkeypatch.setattr(openf1, "make_client", fake)
    instance.add_dynamic_partitions("session", ["2024_01_R"])
    result = materialize([d.openf1_session], partition_key="2024_01_R", instance=instance,
                         resources={"paths": d.Paths(bronze=str(tmp_path / "bronze"))})
    assert result.success
    assert (tmp_path / "bronze" / "openf1" / "car_data" / "year=2024" / "session=9001" / "driver=44").is_dir()
    meta = result.asset_materializations_for_node("openf1_session")[0].metadata
    assert meta["units_failed"].value == 0 and meta["rows"].value > 0


# A source that keeps failing raises Failure, which is what hands the run to its retry policy.
# (Called directly, so the test does not sit through the policy's real delays.)
def test_failing_source_raises_failure(instance, tmp_path, monkeypatch):
    broken = lambda on_attempt=None, **kw: Client("openf1", openf1.BASE_URL, no_limit(),  # noqa: E731
                                                  session=FakeSession(openf1_handler(openf1_world(), lambda u: "/car_data?" in u)),
                                                  empty_statuses=frozenset({404}), max_attempts=1, on_attempt=on_attempt)
    monkeypatch.setattr(openf1, "make_client", broken)
    instance.add_dynamic_partitions("session", ["2024_01_R"])
    context = build_asset_context(partition_key="2024_01_R", instance=instance)
    with pytest.raises(Failure, match="2 unit"):
        list(d.openf1_session(context, paths=d.Paths(bronze=str(tmp_path / "bronze"))))


# The warehouse assets build dbt on the fixture and the data-quality asset records its checks.
def test_warehouse_and_quality_assets(instance, bronze, tmp_path):
    db = tmp_path / "f1.duckdb"
    paths = d.Paths(bronze=str(bronze), warehouse=str(db))
    result = materialize([d.warehouse_models, d.data_quality], instance=instance, resources={"paths": paths, "dbt": d.defs.resources["dbt"]})
    assert result.success
    checks = {c.check_name: c.passed for c in result.get_asset_check_evaluations()}
    assert checks["reconciliation"] and checks["contract"] and checks["dbt_test"]
    assert not checks["freshness"]  # round 2 has no laps in the fixture, as it should report
    con = duckdb.connect(str(db))
    try:
        assert con.execute("SELECT count(DISTINCT run_id) FROM quality.dq_results").fetchone()[0] == 1
        assert con.execute("SELECT count(*) FROM marts.fact_lap").fetchone()[0] > 0
    finally:
        con.close()
