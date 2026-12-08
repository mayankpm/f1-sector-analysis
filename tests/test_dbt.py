from datetime import datetime, timezone

import duckdb
import pytest

pytest.importorskip("dbt.cli.main", reason="dbt-duckdb not installed (pip install -e .[dbt])")

import bronze_fixture  # noqa: E402

from f1sector import dbt_build  # noqa: E402
from f1sector.export import analyse  # noqa: E402
from f1sector.ingest.bronze import Bronze  # noqa: E402
from f1sector.parity import compare  # noqa: E402


# Helper: build the fixture store and run f1sector-dbt build on it; returns the DuckDB path.
def build_warehouse(root):
    bronze, db = root / "bronze", root / "f1.duckdb"
    raw, classification = bronze_fixture.build(bronze)
    assert dbt_build.main(["--bronze", str(bronze), "--warehouse", str(db), "build"]) == 0
    return bronze, db, raw, classification


# Fixture: one fixture warehouse shared by the read-only tests in this module.
@pytest.fixture(scope="module")
def built(tmp_path_factory):
    return build_warehouse(tmp_path_factory.mktemp("dbt"))


def query(db, sql):
    con = duckdb.connect(str(db))
    try:
        return con.execute(sql).fetchall()
    finally:
        con.close()


# dbt builds the fixture with every model and test passing, and matches pandas lap by lap.
def test_dbt_matches_pandas(built):
    _, db, raw, classification = built
    con = duckdb.connect(str(db))
    try:
        assert compare(analyse(raw, classification), con) == {
            "laps": None, "sector_summary": None, "driver_summary": None, "cleaning_log": None}
    finally:
        con.close()


# The mixed-grain cleaning log is split: reasons add up to the lap count, imputations stand apart.
def test_cleaning_log_split_by_grain(built):
    _, db, raw, _ = built
    assert query(db, "SELECT sum(Laps) FROM marts.fct_cleaning_reasons")[0][0] == len(raw)
    assert query(db, "SELECT ImputedColumn, Laps, LapsUsed FROM marts.fct_imputations ORDER BY 1") == \
        [("LapTime", 1, 1), ("S1", 1, 1)]  # both rebuilt laps pass every rule


# The snapshot replay records the round 2 line-up change as Type 2 history.
def test_driver_team_history(built):
    _, db, _, _ = built
    rows = query(db, """
        SELECT driver_id, team_id, status, strftime(valid_from, '%m-%d'), strftime(valid_to, '%m-%d')
        FROM marts.dim_driver_team WHERE driver_id IN ('driver_bbb', 'driver_ccc', 'driver_ddd')
        ORDER BY driver_id, valid_from""")
    assert rows == [
        ("driver_bbb", "t1", "racing", "02-29", "03-08"),
        ("driver_bbb", "t1", "not_entered", "03-08", None),
        ("driver_ccc", "t2", "racing", "02-29", "03-08"),
        ("driver_ccc", "t1", "racing", "03-08", None),
        ("driver_ddd", "t2", "racing", "03-08", None),
    ]
    # A lap joins to the seat that was valid when its session started.
    assert query(db, """
        SELECT DISTINCT t.team_id FROM marts.fact_lap AS f
        JOIN marts.dim_driver_team AS t USING (driver_team_key)
        JOIN marts.dim_driver AS d ON d.driver_key = f.driver_key WHERE d.driver_id = 'driver_ccc'""") == [("t2",)]


# Every source's driver identifier resolves to one driver, by the expected method.
def test_entity_resolution(built):
    _, db, _, _ = built
    rows = query(db, """
        SELECT source, match_method, count(*), count(driver_id), count(*) FILTER (source_acronym = jolpica_code)
        FROM intermediate.int_driver_xref GROUP BY ALL ORDER BY 1""")
    assert rows == [("fastf1", "fastf1_driver_id", 5, 5, 5), ("jolpica", "identity", 14, 14, 14),
                    ("openf1", "car_number_at_weekend", 5, 5, 5)]


# Telemetry: three braking zones per lap where they were laid down, DRS for AAA only, and
# mini-sectors that add up to the lap time.
def test_telemetry_features(built):
    _, db, _, _ = built
    zones = query(db, "SELECT DISTINCT braking_zones FROM marts.fct_lap_telemetry")
    assert zones == [(3,)]
    drs = query(db, """SELECT d.abbreviation, max(t.drs_activations) FROM marts.fct_lap_telemetry AS t
                       JOIN marts.dim_driver AS d USING (driver_key) GROUP BY 1 ORDER BY 1""")
    assert drs == [("AAA", 1), ("BBB", 0), ("CCC", 0)]
    worst = query(db, """
        SELECT max(abs(m.total - l.lap_duration)), min(m.n)
        FROM (SELECT session_id, driver_number, lap_number, sum(time_s) AS total, count(*) AS n
              FROM marts.fct_mini_sectors GROUP BY ALL) AS m
        JOIN staging.stg_openf1__laps AS l USING (session_id, driver_number, lap_number)""")[0]
    assert worst[0] < 1e-6 and worst[1] == 25


# A rerun with nothing new rebuilds nothing; a re-published classification rebuilds only its session.
def test_incremental_and_late_corrections(tmp_path):
    bronze, db, raw, _ = build_warehouse(tmp_path)
    loaded = dict(query(db, "SELECT session_id, max(_loaded_at) FROM intermediate.int_laps_cleaned GROUP BY 1"))

    assert dbt_build.main(["--bronze", str(bronze), "--warehouse", str(db), "build"]) == 0
    assert dict(query(db, "SELECT session_id, max(_loaded_at) FROM intermediate.int_laps_cleaned GROUP BY 1")) == loaded

    # Corrections arrive: AAA's official qualifying best turns out slower (a lap deleted after
    # the session), and a race penalty swaps the top two in Jolpica's classification.
    later = datetime(2024, 12, 20, tzinfo=timezone.utc)
    b = Bronze(bronze)
    q_results = bronze_fixture.fastf1_results(*bronze_fixture.make_dataset())
    aaa_best = raw[(raw.Session == "Q") & (raw.Driver == "AAA") & ~raw.Deleted]["LapTime"].min()
    for r in q_results:
        if r["Abbreviation"] == "AAA" and r["_session"] == "01_Q":
            r["Q1"] = aaa_best + 0.05
    bronze_fixture.land(b, "fastf1", "results", [r for r in q_results if r["_session"] == "01_Q"],
                        key=lambda r: (r.pop("_session"), ""), fetched_at=later)
    swapped = bronze_fixture.jolpica_classified(1, "R", [("BBB", "T1"), ("AAA", "T1")])
    bronze_fixture.land(b, "jolpica", "results", swapped, key=lambda r: ("01_R", ""), fetched_at=later)
    b.export_manifest()
    b.close()

    assert dbt_build.main(["--bronze", str(bronze), "--warehouse", str(db), "build"]) == 0
    after = dict(query(db, "SELECT session_id, max(_loaded_at) FROM intermediate.int_laps_cleaned GROUP BY 1"))
    assert after["2024_01_R"] == loaded["2024_01_R"]     # untouched
    assert after["2024_01_Q"] > loaded["2024_01_Q"]      # rebuilt
    assert query(db, """SELECT count(*) FROM intermediate.int_laps_cleaned
                        WHERE session_id = '2024_01_Q' AND Driver = 'AAA' AND ExcludeReason = 'not_counted'""")[0][0] >= 1
    positions = query(db, """SELECT d.driver_id, f.position FROM marts.fact_result AS f
                             JOIN marts.dim_driver AS d USING (driver_key)
                             WHERE f.session_id = '2024_01_R' ORDER BY f.position""")
    assert positions == [("driver_bbb", 1), ("driver_aaa", 2)]
    # Only the corrected race classification was rebuilt in fact_result.
    stamps = dict(query(db, "SELECT session_id, max(_loaded_at) FROM marts.fact_result GROUP BY 1"))
    assert stamps["2024_01_R"] > stamps["2024_02_R"]
