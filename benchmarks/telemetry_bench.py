"""Benchmark the telemetry layer on the full bronze store: partition pruning and the dbt build.

    python benchmarks/telemetry_bench.py --bronze bronze --warehouse warehouse/f1_dbt.duckdb

Every measurement runs in a fresh Python process (so one query's cache and memory do not
help the next), five times, reporting the median wall time and the process's peak memory.

1. One session's top speed per driver from bronze car_data, three ways:
   * scan everything, filter on the session_key column (every file is opened; Parquet
     row-group statistics skip the data, not the files);
   * Hive partitioning, filter on the session= folder key (files of other sessions are
     never opened);
   * a glob of that session's folder only (what the pruning amounts to).
2. The same aggregate over the whole season, for throughput.
3. Aligning every sample of the season to its lap: as-of join against an equivalent range join.
4. The dbt telemetry models (fact_telemetry and what depends on it) built from scratch, and
   rebuilt with nothing new (the incremental no-op).
"""

from __future__ import annotations

import argparse
import json
import statistics
import subprocess
import sys
import time
from pathlib import Path

import duckdb

CHILD = r"""
import json, sys, time, duckdb, psutil
sql, runs = sys.argv[1], int(sys.argv[2])
times = []
for _ in range(runs):
    con = duckdb.connect()
    t = time.perf_counter()
    rows = con.execute(sql).fetchall()
    times.append(time.perf_counter() - t)
    con.close()
p = psutil.Process().memory_info()
peak = getattr(p, "peak_wset", None) or __import__("resource").getrusage(__import__("resource").RUSAGE_SELF).ru_maxrss * 1024
print(json.dumps({"times": times, "rows": len(rows), "peak_mb": peak / 1e6}))
"""


# Benchmark helper: run one query in a fresh process; median seconds, result rows and peak memory.
def measure(sql: str, runs: int = 5) -> dict:
    out = subprocess.run([sys.executable, "-c", CHILD, sql, str(runs)], capture_output=True, text=True, check=True)
    r = json.loads(out.stdout.strip().splitlines()[-1])
    return {"median_s": statistics.median(r["times"]), "min_s": min(r["times"]), "rows": r["rows"],
            "peak_mb": round(r["peak_mb"], 1)}


# Benchmark helper: run a command, timing it and sampling its peak memory (with children).
def measure_command(cmd: list[str]) -> dict:
    import psutil

    start = time.perf_counter()
    proc = psutil.Popen(cmd)
    peak = 0
    while proc.poll() is None:
        try:
            procs = [proc, *proc.children(recursive=True)]
            peak = max(peak, sum(p.memory_info().rss for p in procs if p.is_running()))
        except psutil.Error:
            pass
        time.sleep(0.2)
    if proc.returncode:
        raise RuntimeError(f"{cmd} failed with {proc.returncode}")
    return {"seconds": round(time.perf_counter() - start, 1), "peak_mb": round(peak / 1e6, 1)}


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--bronze", type=Path, default=Path("bronze"))
    p.add_argument("--warehouse", type=Path, default=Path("warehouse/f1_dbt.duckdb"))
    p.add_argument("--session", type=int, default=9472, help="OpenF1 session key (default: 2024 Bahrain race)")
    p.add_argument("--out", type=Path, default=Path("benchmarks/results_2024.json"))
    p.add_argument("--skip-build", action="store_true")
    args = p.parse_args(argv)

    root = args.bronze.resolve().as_posix()
    files = duckdb.sql(f"SELECT count(*), sum(rows), sum(parquet_bytes) FROM '{root}/_meta/files.parquet' "
                       "WHERE source = 'openf1' AND endpoint = 'car_data'").fetchone()
    session_files = duckdb.sql(f"SELECT count(*), sum(rows) FROM '{root}/_meta/files.parquet' "
                               f"WHERE source = 'openf1' AND endpoint = 'car_data' AND session = '{args.session}'").fetchone()
    glob = f"{root}/openf1/car_data/**/*.parquet"
    agg = "SELECT driver_number, max(speed) AS top_speed, count(*) AS samples FROM {src} {where} GROUP BY 1"
    # Lap alignment for the whole season: each sample's lap, as-of join against range join.
    ts = "cast(replace(date, '+00:00', '') as timestamp)"
    align = (f"with car as (select session_key, driver_number, {ts} as ts from read_parquet('{glob}')), "
             f"laps as (select session_key, driver_number, lap_number, {ts.replace('date', 'date_start')} as date_start, "
             f"{ts.replace('date', 'date_start')} + to_microseconds(cast(lap_duration * 1e6 as bigint)) as date_end "
             f"from read_parquet('{root}/openf1/laps/**/*.parquet') where date_start is not null) "
             "select count(l.lap_number) from car as c {join} and c.session_key = l.session_key {where}")
    results = {
        "car_data_files": files[0], "car_data_rows": int(files[1]), "car_data_parquet_mb": round(files[2] / 1e6, 1),
        "session": args.session, "session_files": session_files[0], "session_rows": int(session_files[1]),
        "queries": {
            "one session, column filter (no pruning)": measure(agg.format(
                src=f"read_parquet('{glob}', hive_partitioning = false)", where=f"WHERE session_key = {args.session}")),
            "one session, Hive partition filter": measure(agg.format(
                src=f"read_parquet('{glob}', hive_partitioning = true)", where=f"WHERE session = {args.session}")),
            "one session, folder glob": measure(agg.format(
                src=f"read_parquet('{root}/openf1/car_data/year=*/session={args.session}/**/*.parquet')", where="")),
            "whole season, no filter": measure(agg.format(src=f"read_parquet('{glob}')", where=""), runs=3),
        },
        "lap_alignment": {
            "as-of join": measure(align.format(join="asof left join laps as l on c.driver_number = l.driver_number "
                                                    "and c.ts >= l.date_start", where="where c.ts < l.date_end")),
            "range join": measure(align.format(join="left join laps as l on c.driver_number = l.driver_number "
                                                    "and c.ts >= l.date_start and c.ts < l.date_end", where="")),
        },
    }
    if not args.skip_build:
        dbt = [sys.executable, "-m", "f1sector.dbt_build", "--bronze", str(args.bronze), "--warehouse", str(args.warehouse)]
        select = ["build", "--select", "fact_telemetry+", "--exclude", "resource_type:test"]
        results["dbt_telemetry_full"] = measure_command([*dbt, *select, "--full-refresh"])
        results["dbt_telemetry_noop"] = measure_command([*dbt, *select])
        con = duckdb.connect(str(args.warehouse), read_only=True)
        results["fact_telemetry_rows"] = con.execute("SELECT count(*) FROM marts.fact_telemetry").fetchone()[0]
        results["fct_lap_telemetry_rows"] = con.execute("SELECT count(*) FROM marts.fct_lap_telemetry").fetchone()[0]
        results["fct_mini_sectors_rows"] = con.execute("SELECT count(*) FROM marts.fct_mini_sectors").fetchone()[0]
        con.close()

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(results, indent=2))
    print(json.dumps(results, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
