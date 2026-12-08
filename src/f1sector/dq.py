"""Data-quality checks over bronze and the dbt warehouse, recorded in a table kept over time.

Every run appends one row per check to ``quality.dq_results`` in the warehouse, with a status
of pass, warn or fail, so the history of each check can be queried (``quality.dq_latest`` is
the most recent result of each).

* ``freshness``           every session that ended long enough ago is landed, per source
* ``row_count_anomaly``   a session's row count per endpoint against the history of the same
                          kind of session (robust z score on median and MAD)
* ``telemetry_density``   telemetry samples per car per minute in each session, against the season
* ``contract``            rows quarantined at landing for breaking their data contract
* ``reconciliation``      laps agree to the millisecond across FastF1, OpenF1 and Jolpica
* ``dbt_test``            each dbt test's outcome in the last build

    f1sector-dq --bronze bronze --warehouse warehouse/f1_dbt.duckdb
"""

from __future__ import annotations

import argparse
import json
import uuid
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

import duckdb
import pandas as pd

GRACE = {"openf1": timedelta(days=1), "jolpica": timedelta(days=3), "fastf1": timedelta(days=1)}
# Endpoints whose landing marks a session as present, per source.
PRESENCE = {"openf1": ("laps",), "jolpica": ("results", "sprint", "qualifying"), "fastf1": ("laps",)}
ANOMALY_Z = 3.5
RECON_PASS, RECON_WARN = 0.99, 0.95
DENSITY_WARN, DENSITY_FAIL = 0.05, 0.20  # sample rate this far below the season median
RUN_RESULTS = Path(__file__).resolve().parents[2] / "dbt" / "target" / "run_results.json"


# DQ record: one check result, as stored in quality.dq_results.
@dataclass
class Check:
    check: str
    source: str
    endpoint: str
    scope: str
    status: str  # pass, warn, fail
    observed: float | None
    expected: float | None
    detail: str = ""


# DQ helper: the bronze manifest, with each partition's session as a warehouse session_id.
def _manifest(bronze: Path, con: duckdb.DuckDBPyConnection) -> pd.DataFrame:
    con.execute(f"CREATE OR REPLACE TEMP VIEW manifest AS SELECT * FROM read_parquet('{bronze.as_posix()}/_meta/files.parquet')")
    return con.execute("""
        SELECT m.source, m.endpoint, m.year, m.session, m.driver, m.rows, m.fetched_at,
               CASE WHEN m.source = 'openf1' THEN s.session_id
                    WHEN m.session <> '' THEN m.year || '_' || m.session END AS session_id
        FROM manifest AS m
        LEFT JOIN marts.dim_session AS s
            ON m.source = 'openf1' AND m.session <> '' AND s.openf1_session_key::varchar = m.session
    """).df()


# DQ check: every Q, S and R session that ended more than the source's grace period ago is landed.
def freshness(con, manifest: pd.DataFrame, now: datetime) -> list[Check]:
    out = []
    sessions = con.execute("""
        SELECT session_id, year, start_utc FROM marts.dim_session
        WHERE session_code IN ('Q', 'S', 'R') AND start_utc IS NOT NULL
    """).df()
    for source, endpoints in PRESENCE.items():
        landed = manifest[(manifest["source"] == source) & manifest["endpoint"].isin(endpoints)]
        if landed.empty:
            continue
        years = set(landed["year"])
        cutoff = (now - GRACE[source]).replace(tzinfo=None)
        expected = sessions[sessions["year"].isin(years) & (sessions["start_utc"] < cutoff)]
        have = set(landed["session_id"].dropna())
        missing = sorted(set(expected["session_id"]) - have)
        last = landed["fetched_at"].max()
        out.append(Check("freshness", source, ",".join(endpoints), f"years {sorted(years)}",
                         "fail" if missing else "pass", len(missing), 0,
                         (f"missing {', '.join(missing[:10])}" + (" ..." if len(missing) > 10 else "") + "; "
                          if missing else "") + f"{len(expected)} sessions expected, last landing {last}"))
    return out


# DQ check: per endpoint, sessions whose row count is far from that of the same kind of session.
def row_count_anomalies(manifest: pd.DataFrame) -> list[Check]:
    out = []
    per_session = (manifest.dropna(subset=["session_id"])
                   .groupby(["source", "endpoint", "session_id"], as_index=False)["rows"].sum())
    per_session["code"] = per_session["session_id"].str.split("_").str[-1]
    for (source, endpoint, code), g in per_session.groupby(["source", "endpoint", "code"]):
        if len(g) < 5:
            continue
        med = g["rows"].median()
        mad = max((g["rows"] - med).abs().median(), 0.01 * med, 1.0)
        z = 0.6745 * (g["rows"] - med) / mad
        flagged = g[z.abs() > ANOMALY_Z].assign(z=z[z.abs() > ANOMALY_Z])
        for r in flagged.itertuples():
            out.append(Check("row_count_anomaly", source, endpoint, r.session_id, "warn", float(r.rows), float(med),
                             f"robust z {r.z:+.1f} against {len(g)} {code} sessions"))
        out.append(Check("row_count_anomaly", source, endpoint, f"all {code} sessions",
                         "warn" if len(flagged) else "pass", float(len(flagged)), 0.0,
                         f"{len(g)} sessions, median {med:,.0f} rows"))
    return out


# DQ check: telemetry samples per car per minute, per session. Row counts follow session length
# (a red flag adds an hour); the sample rate does not, so a drop in it means data went missing.
def telemetry_density(con) -> list[Check]:
    rates = con.execute("""
        SELECT session_id, count(*) / count(DISTINCT driver_number)
               / (epoch(max(ts) - min(ts)) / 60) AS per_car_minute
        FROM marts.fact_telemetry GROUP BY session_id
    """).df()
    if rates.empty:
        return []
    med = rates["per_car_minute"].median()
    out = []
    for r in rates.itertuples():
        drop = 1 - r.per_car_minute / med
        status = "pass" if drop < DENSITY_WARN else ("warn" if drop < DENSITY_FAIL else "fail")
        out.append(Check("telemetry_density", "openf1", "car_data", r.session_id, status,
                         round(r.per_car_minute, 1), round(med, 1),
                         f"{r.per_car_minute / 60:.2f} samples a second per car (median {med / 60:.2f})"))
    return out


# DQ check: rows quarantined at landing, per endpoint, against the rows that landed.
def contract_violations(bronze: Path, manifest: pd.DataFrame) -> list[Check]:
    path = bronze / "_meta" / "quarantine.parquet"
    q = duckdb.sql(f"SELECT source, endpoint, count(*) AS n, any_value(reason) AS reason FROM '{path.as_posix()}' "
                   "GROUP BY ALL").df() if path.exists() else pd.DataFrame(columns=["source", "endpoint", "n", "reason"])
    landed = manifest.groupby(["source", "endpoint"])["rows"].sum()
    out = []
    for (source, endpoint), rows in landed.items():
        hit = q[(q["source"] == source) & (q["endpoint"] == endpoint)]
        n = int(hit["n"].sum()) if len(hit) else 0
        status = "pass" if n == 0 else ("warn" if n <= 0.01 * (rows + n) else "fail")
        out.append(Check("contract", source, endpoint, "all landed rows", status, n, 0,
                         f"{rows:,} rows landed" + (f"; e.g. {hit['reason'].iloc[0]}" if n else "")))
    return out


# DQ check: per session, the share of laps that agree across sources to the millisecond.
def reconciliation(con) -> list[Check]:
    out = []
    for r in con.execute("SELECT * FROM quality.recon_sessions ORDER BY session_id").df().itertuples():
        share = r.match_share if pd.notna(r.match_share) else 0.0
        status = "pass" if share >= RECON_PASS else ("warn" if share >= RECON_WARN else "fail")
        out.append(Check("reconciliation", "fastf1+openf1+jolpica", "laps", r.session_id, status, float(share),
                         RECON_PASS, f"{r.matched}/{r.compared - r.explained} laps match ({r.explained} explained); timed laps fastf1 {r.fastf1_timed}, "
                                     f"openf1 {r.openf1_timed}, jolpica {r.jolpica_timed}; max diff {r.max_diff_s}"))
    return out


# DQ check: the outcome of every dbt test in the last build, from dbt's run_results.json.
def dbt_tests(run_results: Path) -> list[Check]:
    if not run_results.exists():
        return []
    results = json.loads(run_results.read_text(encoding="utf-8"))["results"]
    out = []
    for r in results:
        if not r["unique_id"].startswith("test."):
            continue
        status = {"pass": "pass", "warn": "warn"}.get(r["status"], "fail")
        out.append(Check("dbt_test", "dbt", "", r["unique_id"].split(".")[2], status,
                         float(r.get("failures") or 0), 0.0, (r.get("message") or "")[:300]))
    return out


# DQ store: append this run's results to quality.dq_results and refresh quality.dq_latest.
def record(con, checks: list[Check], run_id: str, checked_at: datetime) -> None:
    con.execute("CREATE SCHEMA IF NOT EXISTS quality")
    con.execute("""
        CREATE TABLE IF NOT EXISTS quality.dq_results (
            run_id VARCHAR, checked_at TIMESTAMPTZ, "check" VARCHAR, source VARCHAR, endpoint VARCHAR,
            scope VARCHAR, status VARCHAR, observed DOUBLE, expected DOUBLE, detail VARCHAR)""")
    frame = pd.DataFrame([asdict(c) for c in checks])
    frame.insert(0, "checked_at", checked_at)
    frame.insert(0, "run_id", run_id)
    con.register("new_checks", frame)
    con.execute("INSERT INTO quality.dq_results BY NAME SELECT * FROM new_checks")
    con.unregister("new_checks")
    con.execute("""
        CREATE OR REPLACE VIEW quality.dq_latest AS
        SELECT * FROM quality.dq_results
        QUALIFY checked_at = max(checked_at) OVER (PARTITION BY "check", source, endpoint, scope)""")


# DQ run: every check, recorded; returns this run's results.
def run_all(bronze: Path, warehouse: Path, now: datetime | None = None,
            run_results: Path = RUN_RESULTS) -> pd.DataFrame:
    now = now or datetime.now(timezone.utc)
    con = duckdb.connect(str(warehouse))
    try:
        manifest = _manifest(bronze, con)
        checks = (freshness(con, manifest, now) + row_count_anomalies(manifest)
                  + telemetry_density(con) + contract_violations(bronze, manifest) + reconciliation(con)
                  + dbt_tests(run_results))
        run_id = f"{now:%Y%m%dT%H%M%SZ}-{uuid.uuid4().hex[:6]}"
        record(con, checks, run_id, now)
    finally:
        con.close()
    return pd.DataFrame([asdict(c) for c in checks])


# Entry point for f1sector-dq: run the checks, print a summary, exit 1 if any check failed.
def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="f1sector-dq", description=__doc__.splitlines()[0])
    p.add_argument("--bronze", type=Path, default=Path("bronze"))
    p.add_argument("--warehouse", type=Path, default=Path("warehouse/f1_dbt.duckdb"))
    args = p.parse_args(argv)
    results = run_all(args.bronze, args.warehouse)
    print(results.pivot_table(index="check", columns="status", values="scope", aggfunc="count", fill_value=0)
          .to_string())
    problems = results[results["status"] != "pass"]
    if len(problems):
        print()
        print(problems[["check", "source", "endpoint", "scope", "status", "detail"]].head(30).to_string(index=False))
    return 1 if (results["status"] == "fail").any() else 0
