"""f1sector-ingest: land OpenF1, Jolpica and FastF1 data in the bronze Parquet store.

    f1sector-ingest openf1  --year 2024
    f1sector-ingest jolpica --year 1996-2024
    f1sector-ingest fastf1  --year 2024 --cache cache
    f1sector-ingest stats

Every command resumes where the last one stopped: units already landed and final are skipped
without a request. ``--refresh`` refetches them anyway (snapshot endpoints land a new file only
if something changed).
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

from f1sector.ingest import fastf1_cache, jolpica, openf1
from f1sector.ingest.bronze import Bronze
from f1sector.ingest.runner import Runner


# Entry point helper: "2024" or "1996-2024" as a list of years.
def years(text: str) -> list[int]:
    first, _, last = text.partition("-")
    return list(range(int(first), int(last or first) + 1))


# Entry point helper: read the source, years, filters and bronze folder from the command line.
def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="f1sector-ingest", description=__doc__.splitlines()[0])
    p.add_argument("source", choices=["openf1", "jolpica", "fastf1", "stats"])
    p.add_argument("--year", type=years, action="extend", default=[],
                   help="a year or a range such as 1996-2024; repeat for several")
    p.add_argument("--root", type=Path, default=Path("bronze"))
    p.add_argument("--endpoint", action="append", default=None, help="limit to these endpoints")
    p.add_argument("--round", type=int, action="append", default=None,
                   help="Jolpica and FastF1: limit to these rounds")
    p.add_argument("--session-key", type=int, action="append", default=None,
                   help="OpenF1: limit to these session keys")
    p.add_argument("--session", action="append", default=None,
                   help="OpenF1 session names (default Qualifying, Sprint, Race) or FastF1 codes "
                        "(default Q, S, R)")
    p.add_argument("--max-sessions", type=int, default=None, help="OpenF1: stop after N sessions")
    p.add_argument("--cache", type=Path, default=Path("cache"), help="FastF1 cache folder")
    p.add_argument("--refresh", action="store_true", help="refetch units already marked final")
    p.add_argument("-v", "--verbose", action="store_true")
    args = p.parse_args(argv)
    if args.source != "stats" and not args.year:
        p.error("--year is required")
    return args


# Entry point: run one extractor over the requested years and record the run, even if interrupted.
def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    logging.basicConfig(level=logging.INFO if args.verbose else logging.WARNING,
                        format="%(asctime)s %(levelname)s %(message)s")
    bronze = Bronze(args.root)
    if args.source == "stats":
        print_stats(bronze)
        return 0

    run_id = bronze.start_run(args.source, " ".join(sys.argv[1:] if argv is None else argv))
    runner = Runner(bronze, run_id, refresh=args.refresh)
    on_attempt = lambda a: bronze.log_attempt(run_id, a)  # noqa: E731
    status = None
    try:
        for year in args.year:
            if args.source == "openf1":
                names = tuple(args.session) if args.session else openf1.SESSION_NAMES
                openf1.OpenF1(openf1.make_client(on_attempt), runner, args.endpoint, names).run(
                    year, args.session_key, args.max_sessions)
            elif args.source == "jolpica":
                jolpica.Jolpica(jolpica.make_client(on_attempt), runner, args.endpoint).run(year, args.round)
            else:
                codes = tuple(args.session) if args.session else fastf1_cache.SESSIONS
                fastf1_cache.FastF1Cache(runner, str(args.cache), args.endpoint).run(year, codes, args.round)
    except KeyboardInterrupt:
        status = "interrupted"
    finally:
        runner.finish(status)
    print(f"run {run_id}: {runner.landed} units landed, {runner.skipped} already final, "
          f"{runner.failed} failed, {runner.rows:,} new rows, "
          f"{runner.quarantined:,} quarantined")
    for key in runner.failures:
        print(f"  failed: {key} (rerun to retry)")
    return 1 if runner.failed or status else 0


# Stats: rows and sizes per endpoint, then runs and requests, from the bronze metadata.
def print_stats(bronze: Bronze) -> None:
    con = bronze.con
    print(con.sql("""
        SELECT source, endpoint, count(*) AS files, sum(rows) AS rows,
               round(sum(json_bytes) / 1e6, 1) AS json_mb, round(sum(parquet_bytes) / 1e6, 1) AS parquet_mb,
               round(sum(json_bytes) / sum(parquet_bytes), 1) AS ratio
        FROM meta.files GROUP BY ROLLUP (source, endpoint) ORDER BY source NULLS LAST, rows DESC
    """).df().fillna({"source": "TOTAL", "endpoint": ""}).to_string(index=False))
    print()
    print(con.sql("""
        SELECT source, count(*) AS attempts, count(DISTINCT url) AS urls,
               count(*) FILTER (WHERE attempt > 1) AS retries, count(*) FILTER (WHERE error <> '') AS errors,
               round(sum(bytes) / 1e6, 1) AS downloaded_mb
        FROM meta.requests GROUP BY source ORDER BY source
    """).df().to_string(index=False))
    print()
    print(con.sql("""
        SELECT run_id, source, status, units_landed AS landed, units_skipped AS skipped,
               units_failed AS failed, rows, round(epoch(finished_at - started_at) / 60, 1) AS minutes, args
        FROM meta.runs ORDER BY started_at
    """).df().to_string(index=False))
