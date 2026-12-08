"""Parity check: the dbt models, the SQL warehouse and the pandas pipeline give the same answers.

The pandas pipeline is the reference. For the same sessions, every lap's ExcludeReason,
rebuilt values and Included flag must match, and every summary table must match to 1e-9.

    f1sector-parity --year 2024 --event 1 ... --event 24 --session Q --session S --session R \\
        --dbt warehouse/f1_dbt.duckdb --warehouse warehouse/f1.duckdb
"""

from __future__ import annotations

import argparse
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

from f1sector.clean import DRIVER_KEYS, SESSION_KEYS

LAP_COLS = DRIVER_KEYS + ["LapNumber", "S1", "S2", "S3", "LapTime", "Imputed", "ExcludeReason", "Included"]

# table -> (keys, pandas field, dbt relation, warehouse relation)
TABLES = {
    "laps": (DRIVER_KEYS + ["LapNumber"], "laps", "intermediate.int_laps_cleaned", "clean.laps"),
    "sector_summary": (DRIVER_KEYS + ["Sector"], "sector_summary", "marts.sector_summary", "marts.sector_summary"),
    "driver_summary": (DRIVER_KEYS, "driver_summary", "marts.driver_summary", "marts.driver_summary"),
    "cleaning_log": (SESSION_KEYS + ["Reason"], "cleaning_log", "marts.cleaning_log", "marts.cleaning_log"),
}


# Parity helper: why two tables differ, or None when they are equal (numbers to 1e-9) after sorting by keys.
def difference(expected: pd.DataFrame, actual: pd.DataFrame, keys: list[str]) -> str | None:
    if len(expected) != len(actual):
        return f"{len(expected)} rows expected, {len(actual)} found"
    missing = [c for c in expected.columns if c not in actual.columns]
    if missing:
        return f"missing columns {missing}"
    a = expected.sort_values(keys).reset_index(drop=True)
    b = actual[a.columns].sort_values(keys).reset_index(drop=True)
    for col in a.columns:
        x, y = a[col], b[col]
        if pd.api.types.is_numeric_dtype(x) and not pd.api.types.is_bool_dtype(x):
            x, y = x.astype(float).to_numpy(), y.astype(float).to_numpy()
            bad = ~(np.isclose(x, y, atol=1e-9, rtol=0) | (np.isnan(x) & np.isnan(y)))
        else:
            bad = (x.astype(object).to_numpy() != y.astype(object).to_numpy())
        if bad.any():
            i = int(np.argmax(bad))
            return (f"{int(bad.sum())} values differ in {col}, first at "
                    f"{dict(a.loc[i, keys])}: expected {x[i]!r}, found {y[i]!r}")
    return None


# Parity check: compare each table of a pandas run against one database (dbt or warehouse).
def compare(expected, con: duckdb.DuckDBPyConnection, which: str = "dbt") -> dict[str, str | None]:
    """``expected`` is an ``export.Results``. Returns table -> difference (None if equal)."""
    out = {}
    for name, (keys, field, dbt_rel, wh_rel) in TABLES.items():
        exp = getattr(expected, field)
        if name == "laps":
            exp = exp[LAP_COLS]
        rel = dbt_rel if which == "dbt" else wh_rel
        out[name] = difference(exp, con.execute(f"SELECT * FROM {rel}").df(), keys)
    return out


# Entry point for f1sector-parity: run pandas on the cache, compare against the databases given.
def main(argv: list[str] | None = None) -> int:
    from f1sector.export import analyse
    from f1sector.load import enable_cache, load_sessions

    p = argparse.ArgumentParser(prog="f1sector-parity", description=__doc__.splitlines()[0])
    p.add_argument("--year", type=int, required=True)
    p.add_argument("--event", action="append", required=True)
    p.add_argument("--session", action="append", default=None)
    p.add_argument("--cache", type=Path, default=Path("cache"))
    p.add_argument("--dbt", type=Path, help="dbt DuckDB file")
    p.add_argument("--warehouse", type=Path, help="f1sector-warehouse DuckDB file")
    args = p.parse_args(argv)

    enable_cache(args.cache)
    expected = analyse(*load_sessions(args.year, args.event, args.session or ["Q", "R"]))
    print(f"pandas: {len(expected.laps):,} laps in {expected.laps.groupby(SESSION_KEYS).ngroups} sessions")
    failed = False
    for which, path in (("dbt", args.dbt), ("warehouse", args.warehouse)):
        if not path:
            continue
        con = duckdb.connect(str(path), read_only=True)
        for name, diff in compare(expected, con, which).items():
            print(f"  {which:9} {name:15} {'match' if diff is None else 'DIFFERS: ' + diff}")
            failed |= diff is not None
        con.close()
    return 1 if failed else 0
