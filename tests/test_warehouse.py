import numpy as np
import pandas as pd
import pytest

from f1sector.export import analyse
from f1sector.warehouse import build, connect, ingest, run_tests, table

KEYS = ["Year", "Event", "Session", "Driver"]


# Fixture: an in-memory DuckDB loaded with the dataset and built through all SQL layers.
@pytest.fixture
def warehouse(dataset):
    raw, classification = dataset
    con = connect()
    ingest(con, raw, classification)
    build(con)
    return con


# Helper: two tables are equal column by column (numbers to 1e-9) after sorting by keys.
def assert_same(pandas_df, sql_df, keys):
    a = pandas_df.sort_values(keys).reset_index(drop=True)
    b = sql_df[a.columns].sort_values(keys).reset_index(drop=True)
    for col in a.columns:
        if pd.api.types.is_numeric_dtype(a[col]) and not pd.api.types.is_bool_dtype(a[col]):
            np.testing.assert_allclose(a[col].astype(float), b[col].astype(float), atol=1e-9,
                                       err_msg=col)
        else:
            assert list(a[col]) == list(b[col]), col


# Guards the fixture itself: every exclusion reason appears at least once.
def test_every_rule_fires_in_the_fixture(warehouse):
    reasons = set(table(warehouse, "clean.laps")["ExcludeReason"])
    assert reasons == {"", "deleted", "not_counted", "pit_in_out", "track_status", "standing_start",
                       "missing_timing", "timing_mismatch", "slow_lap", "sector_outlier"}


# SQL and pandas give every lap the same reason, rebuilt values and Included flag.
def test_sql_cleaning_matches_pandas_lap_by_lap(dataset, warehouse):
    expected = analyse(*dataset).laps
    cols = KEYS + ["LapNumber", "S1", "S2", "S3", "LapTime", "Imputed", "ExcludeReason", "Included"]
    assert_same(expected[cols], table(warehouse, "clean.laps"), KEYS + ["LapNumber"])


# The SQL summary tables equal the pandas ones.
@pytest.mark.parametrize("name, keys", [
    ("sector_summary", KEYS + ["Sector"]),
    ("driver_summary", KEYS),
    ("cleaning_log", ["Year", "Event", "Session", "Reason"]),
])
def test_sql_marts_match_pandas(dataset, warehouse, name, keys):
    expected = getattr(analyse(*dataset), name)
    assert_same(expected, table(warehouse, f"marts.{name}"), keys)


# Loading the same sessions twice replaces them instead of doubling the laps.
def test_reloading_a_session_replaces_it(dataset, warehouse):
    raw, classification = dataset
    ingest(warehouse, raw, classification)
    build(warehouse)
    assert warehouse.execute("SELECT count(*) FROM raw.laps").fetchone()[0] == len(raw)
    assert warehouse.execute("SELECT count(*) FROM raw.ingest_log").fetchone()[0] == 4  # 2 sessions x 2 loads


# SQL data tests pass on good data and catch a duplicated lap.
def test_data_tests_pass_and_catch_duplicates(dataset, warehouse):
    assert not any(run_tests(warehouse).values())
    warehouse.execute("INSERT INTO raw.laps SELECT * FROM raw.laps LIMIT 1")  # simulate a bad load
    build(warehouse)
    failures = {k for k, v in run_tests(warehouse).items() if v}
    assert "raw_laps_unique" in failures
