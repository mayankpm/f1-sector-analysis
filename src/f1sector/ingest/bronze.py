"""Bronze landing zone: immutable Parquet, partitioned by source, endpoint, year, session, driver.

Layout (Hive style, so DuckDB and dbt read the keys back as columns)::

    bronze/<source>/<endpoint>/year=2024/session=9472/driver=1/part-<sha256[:16]>.parquet
    bronze/_meta/ingest.duckdb      files, watermarks, requests, quarantine, runs
    bronze/_meta/files.parquet      copy of meta.files after every run, for readers such as dbt
    bronze/_meta/quarantine.parquet copy of meta.quarantine, for the data-quality checks

Files are named by the SHA-256 of their rows, so landing the same rows twice (a rerun after a
crash) writes nothing new, and a file is never rewritten once landed. Every file has a row in
``meta.files`` with its source, endpoint, fetch time, row count, JSON size, Parquet size and hash.

Endpoints land in one of two modes:

* ``append``    time series (telemetry, weather, race control). Each fetch asks only for rows
                after the watermark and lands them as a new file; a partition is all its files.
* ``snapshot``  whole tables (laps, stints, results). Each fetch returns the full table and a new
                file lands only when it differs from the last one; the latest file is current,
                and the older ones are the history (a post-race penalty, for example).
"""

from __future__ import annotations

import hashlib
import json
import os
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import duckdb
import pandas as pd

from f1sector.ingest import contracts
from f1sector.ingest.http import Attempt

MODES = ("append", "snapshot")

_SCHEMA = """
CREATE SCHEMA IF NOT EXISTS meta;
CREATE TABLE IF NOT EXISTS meta.files (
    path VARCHAR, source VARCHAR, endpoint VARCHAR, year INTEGER, session VARCHAR, driver VARCHAR,
    mode VARCHAR, rows BIGINT, json_bytes BIGINT, parquet_bytes BIGINT, sha256 VARCHAR,
    fetched_at TIMESTAMPTZ, run_id VARCHAR);
CREATE TABLE IF NOT EXISTS meta.watermarks (
    source VARCHAR, endpoint VARCHAR, year INTEGER, session VARCHAR, driver VARCHAR,
    high_water VARCHAR, closed BOOLEAN, rows BIGINT, updated_at TIMESTAMPTZ, run_id VARCHAR,
    PRIMARY KEY (source, endpoint, year, session, driver));
CREATE TABLE IF NOT EXISTS meta.requests (
    run_id VARCHAR, source VARCHAR, url VARCHAR, attempt INTEGER, status INTEGER,
    elapsed_ms DOUBLE, bytes BIGINT, error VARCHAR, requested_at TIMESTAMPTZ);
CREATE TABLE IF NOT EXISTS meta.quarantine (
    source VARCHAR, endpoint VARCHAR, year INTEGER, session VARCHAR, driver VARCHAR,
    reason VARCHAR, row_json VARCHAR, quarantined_at TIMESTAMPTZ, run_id VARCHAR);
CREATE TABLE IF NOT EXISTS meta.runs (
    run_id VARCHAR PRIMARY KEY, source VARCHAR, args VARCHAR, started_at TIMESTAMPTZ,
    finished_at TIMESTAMPTZ, units_landed INTEGER, units_skipped INTEGER, units_failed INTEGER,
    rows BIGINT, status VARCHAR);
"""


# Bronze record: one landed file, as stored in meta.files.
@dataclass
class LandedFile:
    path: str
    source: str
    endpoint: str
    year: int
    session: str
    driver: str
    mode: str
    rows: int
    json_bytes: int
    parquet_bytes: int
    sha256: str
    fetched_at: datetime


# Bronze helper: the bytes a file's hash is taken over, the rows as compact JSON with sorted keys.
def canonical_json(rows: list[dict]) -> bytes:
    return json.dumps(rows, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      default=str).encode("utf-8")


# Bronze helper: a path as a SQL string literal.
def _literal(path: Path) -> str:
    return "'" + str(path).replace("'", "''") + "'"


# Bronze helper: a column name as a quoted SQL identifier.
def _ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


_DUCK_TYPES = {"int": "BIGINT", "float": "DOUBLE", "str": "VARCHAR", "bool": "BOOLEAN", "any": "VARCHAR"}


class Bronze:
    def __init__(self, root: str | Path):
        self.root = Path(root)
        (self.root / "_meta").mkdir(parents=True, exist_ok=True)
        self.con = duckdb.connect(str(self.root / "_meta" / "ingest.duckdb"))
        self.con.execute(_SCHEMA)
        self.sweep()

    def close(self) -> None:
        self.con.close()

    # Bronze layout: source/endpoint/year=/session=/driver=, leaving out the levels a dataset doesn't have.
    def partition_dir(self, source: str, endpoint: str, year: int, session: str = "",
                      driver: str = "") -> Path:
        d = self.root / source / endpoint / f"year={year}"
        if session != "":
            d = d / f"session={session}"
        if driver != "":
            d = d / f"driver={driver}"
        return d

    # Bronze cleanup: remove files a crashed run wrote but never recorded, so a glob sees only landed files.
    def sweep(self) -> list[Path]:
        landed = {r[0] for r in self.con.execute("SELECT DISTINCT path FROM meta.files").fetchall()}
        removed = []
        for p in self.root.rglob("*"):
            if "_meta" in p.relative_to(self.root).parts or not p.is_file():
                continue
            rel = p.relative_to(self.root).as_posix()
            if p.suffix == ".tmp" or (p.suffix == ".parquet" and rel not in landed):
                p.unlink()
                removed.append(p)
        return removed

    # Bronze write: land one partition's rows as Parquet; returns None when the same rows are already landed.
    def write(self, source: str, endpoint: str, year: int, session: str, driver: str,
              rows: list[dict], mode: str, fetched_at: datetime) -> LandedFile | None:
        """Write ``rows`` to their partition. ``append`` skips rows already landed in the same
        file; ``snapshot`` skips them only when they equal the partition's latest file."""
        assert mode in MODES and rows
        payload = canonical_json(rows)
        sha = hashlib.sha256(payload).hexdigest()
        directory = self.partition_dir(source, endpoint, year, session, driver)
        path = directory / f"part-{sha[:16]}.parquet"
        rel = path.relative_to(self.root).as_posix()
        if self._already_landed(rel, source, endpoint, year, session, driver, mode, sha):
            return None
        if not path.exists():
            directory.mkdir(parents=True, exist_ok=True)
            tmp_json = directory / f".{uuid.uuid4().hex}.ndjson.tmp"
            tmp_parquet = directory / f".{uuid.uuid4().hex}.parquet.tmp"
            try:
                tmp_json.write_bytes(b"\n".join(canonical_json([r])[1:-1] for r in rows))
                # Dates stay strings as the source sent them: the literal format 'NONE' never matches,
                # which turns off detection (otherwise one file's column could be TIMESTAMP and the
                # next one's VARCHAR, depending on whether its samples had fractional seconds).
                src = (f"read_json({_literal(tmp_json)}, format = 'newline_delimited', sample_size = -1,"
                       " dateformat = 'NONE', timestampformat = 'NONE')")
                # COPY ... TO does not take bound parameters, so the paths go in as quoted literals.
                self.con.execute(f"COPY (SELECT {self._typed_columns(src, source, endpoint)} FROM {src})"
                                 f" TO {_literal(tmp_parquet)} (FORMAT parquet, COMPRESSION zstd)")
                os.replace(tmp_parquet, path)
            finally:
                tmp_json.unlink(missing_ok=True)
                tmp_parquet.unlink(missing_ok=True)
        return LandedFile(rel, source, endpoint, year, session, driver, mode, len(rows),
                          len(payload), path.stat().st_size, sha, fetched_at)

    # Bronze typing: the same column has the same Parquet type in every file of an endpoint.
    def _typed_columns(self, src: str, source: str, endpoint: str) -> str:
        """Types are inferred per file, so without this a column that is null throughout one
        file (Q1 to Q3 in a race classification) comes out as JSON there and as DOUBLE elsewhere,
        and the files no longer read together. Contract columns are always written, cast to their
        declared type (as typed nulls when the source left them out); other columns that are
        entirely null are left out; other JSON columns, where a source mixes types, become text."""
        contract = contracts.CONTRACTS.get((source, endpoint), {})
        cols = [(c[0], c[1]) for c in self.con.execute(f"DESCRIBE SELECT * FROM {src}").fetchall()]
        loose = [c for c, _ in cols if c not in contract]
        # DuckDB types an all-null column as JSON or INTEGER depending on version, so emptiness
        # is checked directly.
        filled = dict(zip(loose, self.con.execute(
            f"SELECT {', '.join(f'count({_ident(c)})' for c in loose)} FROM {src}").fetchone())) if loose else {}
        exprs = []
        for name, typ in cols:
            kind = contract.get(name, "").rstrip("?")
            value = f"({_ident(name)} ->> '$')" if typ == "JSON" else _ident(name)
            if kind and kind != "list":
                exprs.append(f"CAST({value} AS {_DUCK_TYPES[kind]}) AS {_ident(name)}")
            elif name in filled and not filled[name]:
                continue
            else:
                exprs.append(f"{value} AS {_ident(name)}")
        # Contract columns the source left out entirely become typed nulls (only optional ones
        # can be absent; a required one would have sent the row to quarantine).
        present = {c for c, _ in cols}
        for name, spec in contract.items():
            kind = spec.rstrip("?")
            if name not in present and kind != "list":
                exprs.append(f"CAST(NULL AS {_DUCK_TYPES[kind]}) AS {_ident(name)}")
        return ", ".join(exprs)

    def _already_landed(self, rel, source, endpoint, year, session, driver, mode, sha) -> bool:
        if mode == "append":
            return self.con.execute("SELECT count(*) FROM meta.files WHERE path = ?",
                                    [rel]).fetchone()[0] > 0
        latest = self.con.execute("""
            SELECT sha256 FROM meta.files
            WHERE source = ? AND endpoint = ? AND year = ? AND session = ? AND driver = ?
            ORDER BY fetched_at DESC LIMIT 1""", [source, endpoint, year, session, driver]).fetchone()
        return latest is not None and latest[0] == sha

    # Bronze commit: record the new files and move the watermark in one transaction.
    def commit(self, files: list[LandedFile], source: str, endpoint: str, year: int, session: str,
               driver: str, high_water: str | None, closed: bool, rows: int, run_id: str) -> None:
        """``rows`` is the unit's total landed so far. Until this commits, a crash leaves the
        watermark where it was, so a rerun fetches the same rows again; they hash to the same
        files, which are then recorded."""
        self.con.execute("BEGIN TRANSACTION")
        try:
            for f in files:
                self.con.execute("INSERT INTO meta.files VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                                 [f.path, f.source, f.endpoint, f.year, f.session, f.driver, f.mode,
                                  f.rows, f.json_bytes, f.parquet_bytes, f.sha256, f.fetched_at, run_id])
            self.con.execute("INSERT OR REPLACE INTO meta.watermarks VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                             [source, endpoint, year, session, driver, high_water, closed, rows,
                              datetime.now(timezone.utc), run_id])
            self.con.execute("COMMIT")
        except Exception:
            self.con.execute("ROLLBACK")
            raise

    # Bronze watermark: where one unit's last fetch stopped, and whether it is final.
    def watermark(self, source: str, endpoint: str, year: int, session: str = "",
                  driver: str = "") -> tuple[str | None, bool, int]:
        """(high water mark, closed, rows landed), or (None, False, 0) if never fetched."""
        row = self.con.execute("""
            SELECT high_water, closed, rows FROM meta.watermarks
            WHERE source = ? AND endpoint = ? AND year = ? AND session = ? AND driver = ?""",
            [source, endpoint, year, session, driver]).fetchone()
        return (row[0], bool(row[1]), int(row[2])) if row else (None, False, 0)

    # Bronze read: every row currently landed under a partition prefix (latest file only for snapshots).
    def read(self, source: str, endpoint: str, year: int, session: str = "") -> pd.DataFrame:
        files = self.con.execute("""
            SELECT path FROM meta.files
            WHERE source = ? AND endpoint = ? AND year = ? AND (? = '' OR session = ?)
            QUALIFY mode = 'append'
                 OR fetched_at = max(fetched_at) OVER (PARTITION BY session, driver)""",
            [source, endpoint, year, session, session]).fetchall()
        if not files:
            return pd.DataFrame()
        paths = [str(self.root / f[0]) for f in files]
        return self.con.sql("SELECT * FROM read_parquet(?, union_by_name = true, hive_partitioning = false)",
                            params=[paths]).df()

    # Bronze quarantine: keep rows that broke their data contract, with the reason, out of bronze.
    def quarantine(self, source: str, endpoint: str, year: int, session: str, driver: str,
                   bad: list[tuple[dict, str]], run_id: str) -> None:
        now = datetime.now(timezone.utc)
        self.con.executemany("INSERT INTO meta.quarantine VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                             [[source, endpoint, year, session, driver, reason,
                               canonical_json([row])[1:-1].decode("utf-8"), now, run_id]
                              for row, reason in bad])

    # Bronze manifest: publish meta.files and meta.quarantine as Parquet, so readers (dbt, the
    # data-quality checks) never need the DuckDB file an ingest run may be holding.
    def export_manifest(self) -> Path:
        for table, order in (("files", "path, fetched_at"), ("quarantine", "quarantined_at")):
            out = self.root / "_meta" / f"{table}.parquet"
            tmp = out.with_suffix(".parquet.tmp")
            self.con.execute(f"COPY (SELECT * FROM meta.{table} ORDER BY {order}) TO {_literal(tmp)} "
                             "(FORMAT parquet)")
            os.replace(tmp, out)
        return self.root / "_meta" / "files.parquet"

    # Bronze log: record one HTTP attempt.
    def log_attempt(self, run_id: str, a: Attempt) -> None:
        self.con.execute("INSERT INTO meta.requests VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                         [run_id, a.source, a.url, a.attempt, a.status, a.elapsed_ms, a.bytes,
                          a.error, a.requested_at])

    # Bronze log: open and close a run, with its counts.
    def start_run(self, source: str, args: str) -> str:
        run_id = f"{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}-{uuid.uuid4().hex[:6]}"
        self.con.execute("INSERT INTO meta.runs (run_id, source, args, started_at, status) "
                         "VALUES (?, ?, ?, ?, 'running')",
                         [run_id, source, args, datetime.now(timezone.utc)])
        return run_id

    def finish_run(self, run_id: str, landed: int, skipped: int, failed: int, rows: int,
                   status: str) -> None:
        self.con.execute("""
            UPDATE meta.runs SET finished_at = ?, units_landed = ?, units_skipped = ?,
                units_failed = ?, rows = ?, status = ? WHERE run_id = ?""",
            [datetime.now(timezone.utc), landed, skipped, failed, rows, status, run_id])
        self.export_manifest()
