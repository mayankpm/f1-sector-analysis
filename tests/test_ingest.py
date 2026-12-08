import json
from datetime import date, datetime, timezone
from urllib.parse import unquote, urlsplit

import duckdb
import pandas as pd
import pytest
import requests

from f1sector.ingest import openf1
from f1sector.ingest.bronze import Bronze, canonical_json
from f1sector.ingest.fastf1_cache import frame_rows
from f1sector.ingest.http import Client, FetchError, RateLimiter
from f1sector.ingest.jolpica import Jolpica
from f1sector.ingest.runner import Runner, Unit

AFTER_2024 = datetime(2026, 1, 1, tzinfo=timezone.utc)
DURING_RACE_WEEK = datetime(2024, 3, 2, 18, tzinfo=timezone.utc)


# Fake HTTP response and session: route every GET through a handler, keeping the URLs asked for.
class Resp:
    def __init__(self, status=200, body=None, headers=None):
        self.status_code = status
        self.content = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.headers = headers or {}


class FakeSession:
    def __init__(self, handler):
        self.handler = handler
        self.urls = []

    def get(self, url, timeout=None):
        self.urls.append(url)
        r = self.handler(url)
        if isinstance(r, Exception):
            raise r
        return r


# Fake clock: sleeping moves time forward instantly, so rate limits and backoff are testable.
class Clock:
    def __init__(self):
        self.t = 0.0
        self.sleeps = []

    def __call__(self):
        return self.t

    def sleep(self, d):
        self.sleeps.append(d)
        self.t += d


def no_limit():
    return RateLimiter([(10_000, 1.0)])


# Helper: split a URL into its endpoint, key=value filters and the date> watermark, if any.
def parse(url):
    parts = urlsplit(url)
    filters, since = {}, None
    for item in parts.query.split("&") if parts.query else []:
        if item.startswith("date>"):
            since = unquote(item[5:])
        else:
            k, _, v = item.partition("=")
            filters[k] = v
    return parts.path.rsplit("/", 1)[-1], filters, since


# Fake OpenF1: one race (session 9001) with two drivers; rows filtered as the real API does.
def openf1_world(car_rows=3):
    def car(d, n):
        return [{"session_key": 9001, "driver_number": d, "speed": 300 + i,
                 "date": f"2024-03-02T15:00:{i:02d}+00:00"} for i in range(n)]
    world = {
        "meetings": [{"meeting_key": 1, "year": 2024, "date_start": "2024-02-29T11:30:00+00:00"}],
        "sessions": [{"session_key": 9001, "session_name": "Race", "session_type": "Race", "year": 2024,
                      "date_start": "2024-03-02T15:00:00+00:00", "date_end": "2024-03-02T17:00:00+00:00"},
                     {"session_key": 9000, "session_name": "Practice 1", "session_type": "Practice",
                      "year": 2024, "date_start": "2024-02-29T11:30:00+00:00",
                      "date_end": "2024-02-29T12:30:00+00:00"}],
        "drivers": [{"session_key": 9001, "driver_number": d, "name_acronym": a}
                    for d, a in ((1, "VER"), (44, "HAM"))],
        "laps": [{"session_key": 9001, "driver_number": d, "lap_number": n, "lap_duration": 95.0 + n}
                 for d in (1, 44) for n in (1, 2)],
        "stints": [{"session_key": 9001, "driver_number": d, "stint_number": 1} for d in (1, 44)],
        "pit": [],
        "intervals": [{"session_key": 9001, "driver_number": 44, "interval": 1.2,
                       "date": "2024-03-02T15:10:00+00:00"}],
        "weather": [{"session_key": 9001, "air_temperature": 18.9, "date": "2024-03-02T15:00:00+00:00"}],
        "race_control": [{"session_key": 9001, "driver_number": None, "message": "GREEN LIGHT",
                          "date": "2024-03-02T15:00:00+00:00"}],
        "car_data": car(1, car_rows) + car(44, car_rows),
        "location": car(1, car_rows) + car(44, car_rows),
    }
    for rows in world.values():  # every real OpenF1 row carries its meeting
        for r in rows:
            r.setdefault("meeting_key", 1)
    return world


def openf1_handler(world, fail=lambda url: False):
    def handle(url):
        if fail(url):
            return Resp(500, {"detail": "boom"})
        endpoint, filters, since = parse(url)
        rows = [r for r in world[endpoint]
                if all(str(r.get(k)) == v for k, v in filters.items())
                and (since is None or r["date"] > since)]
        return Resp(200, rows) if rows else Resp(404, {"detail": "No results found."})
    return handle


def run_openf1(root, handler, now=AFTER_2024):
    bronze = Bronze(root)
    session = FakeSession(handler)
    runner = Runner(bronze, bronze.start_run("openf1", "test"))
    client = Client("openf1", openf1.BASE_URL, no_limit(), session=session, max_attempts=2,
                    empty_statuses=frozenset({404}), sleep=lambda d: None)
    openf1.OpenF1(client, runner, now=now).run(2024)
    runner.finish()
    bronze.close()
    return runner, session.urls


# Partitions nest source/endpoint/year/session/driver, leaving out the levels a dataset lacks.
def test_partition_paths(tmp_path):
    b = Bronze(tmp_path)
    assert b.partition_dir("openf1", "car_data", 2024, "9472", "1") == \
        tmp_path / "openf1" / "car_data" / "year=2024" / "session=9472" / "driver=1"
    assert b.partition_dir("openf1", "weather", 2024, "9472") == \
        tmp_path / "openf1" / "weather" / "year=2024" / "session=9472"
    assert b.partition_dir("jolpica", "races", 2024) == tmp_path / "jolpica" / "races" / "year=2024"


# Landing the same rows twice writes one file; the manifest has rows, sizes and the content hash.
def test_write_is_idempotent_and_records_metadata(tmp_path):
    import hashlib

    b = Bronze(tmp_path)
    rows = [{"date": "2024-03-02T15:00:00+00:00", "speed": 300}, {"date": "2024-03-02T15:00:01+00:00", "speed": 301}]
    now = datetime.now(timezone.utc)
    f = b.write("openf1", "car_data", 2024, "9001", "1", rows, "append", now)
    b.commit([f], "openf1", "car_data", 2024, "9001", "1", "x", True, 2, "r1")
    assert b.write("openf1", "car_data", 2024, "9001", "1", rows, "append", now) is None
    assert f.sha256 == hashlib.sha256(canonical_json(rows)).hexdigest()
    assert f.rows == 2 and f.json_bytes == len(canonical_json(rows))
    assert f.parquet_bytes == (tmp_path / f.path).stat().st_size
    assert len(list(tmp_path.rglob("*.parquet"))) == 1
    back = duckdb.sql(f"SELECT * FROM '{tmp_path / f.path}'").df()
    assert list(back["speed"]) == [300, 301]
    assert list(back["date"]) == [r["date"] for r in rows]  # dates land as the strings sent


# A snapshot lands a new file only when the table changed, and reads return the latest one.
def test_snapshot_lands_new_file_only_when_changed(tmp_path):
    b = Bronze(tmp_path)
    t0, t1, t2 = (datetime(2024, 3, d, tzinfo=timezone.utc) for d in (2, 3, 4))
    first = [{"driver": "VER", "position": "1"}]
    for rows, t in ((first, t0), (first, t1), ([{"driver": "VER", "position": "2"}], t2)):
        f = b.write("jolpica", "results", 2024, "01_R", "", rows, "snapshot", t)
        b.commit([f] if f else [], "jolpica", "results", 2024, "", "", None, False, 1, "r")
    assert b.con.execute("SELECT count(*) FROM meta.files").fetchone()[0] == 2
    assert b.read("jolpica", "results", 2024)["position"].tolist() == ["2"]


# Files a crashed run wrote but never recorded are removed when the store is next opened.
def test_unrecorded_files_are_swept(tmp_path):
    b = Bronze(tmp_path)
    f = b.write("openf1", "laps", 2024, "9001", "1", [{"lap_number": 1}], "snapshot",
                datetime.now(timezone.utc))
    b.close()  # crash before commit
    assert (tmp_path / f.path).exists()
    Bronze(tmp_path).close()
    assert not (tmp_path / f.path).exists()


# A backfill lands every endpoint in its partition; per-session fetches are split by driver.
def test_openf1_backfill_layout(tmp_path):
    runner, urls = run_openf1(tmp_path, openf1_handler(openf1_world()))
    assert runner.failed == 0
    parts = {p.parent.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*.parquet")}
    for expected in ("openf1/car_data/year=2024/session=9001/driver=1",
                     "openf1/location/year=2024/session=9001/driver=44",
                     "openf1/laps/year=2024/session=9001/driver=1",
                     "openf1/laps/year=2024/session=9001/driver=44",
                     "openf1/race_control/year=2024/session=9001",
                     "openf1/sessions/year=2024"):
        assert expected in parts
    assert not any("9000" in p for p in parts)  # practice is not one of the chosen sessions
    assert not any("/pit/" in p for p in parts)  # no rows, no file
    laps = duckdb.sql(f"SELECT * FROM read_parquet('{tmp_path}/openf1/laps/**/*.parquet', "
                      "hive_partitioning = true)").df()
    assert sorted(laps["driver"].astype(str).unique()) == ["1", "44"]
    # One request per session-level endpoint, one per driver for car_data and location.
    assert sum("/car_data?" in u for u in urls) == 2 and sum("/laps?" in u for u in urls) == 1


# Rerunning a finished backfill makes no requests at all: every unit is final.
def test_rerun_of_final_sessions_makes_no_requests(tmp_path):
    handler = openf1_handler(openf1_world())
    run_openf1(tmp_path, handler)
    runner, urls = run_openf1(tmp_path, handler)
    assert urls == [] and runner.landed == 0 and runner.skipped > 0


# A unit that failed is the only thing a rerun fetches.
def test_rerun_resumes_only_the_failed_unit(tmp_path):
    world = openf1_world()
    failing = lambda url: "/car_data?" in url and "driver_number=44" in url  # noqa: E731
    runner, _ = run_openf1(tmp_path, openf1_handler(world, failing))
    assert runner.failures == ["openf1/car_data/2024/9001/44"]
    runner, urls = run_openf1(tmp_path, openf1_handler(world))
    assert runner.failed == 0 and runner.landed == 1
    assert len(urls) == 1 and "/car_data?" in urls[0] and "driver_number=44" in urls[0]


# While a session is still settling, a rerun asks only for rows after the watermark and appends them.
def test_open_session_fetches_only_rows_after_the_watermark(tmp_path):
    world = openf1_world(car_rows=3)
    run_openf1(tmp_path, openf1_handler(world), now=DURING_RACE_WEEK)
    world["car_data"] = openf1_world(car_rows=5)["car_data"]  # two more samples per driver arrive
    _, urls = run_openf1(tmp_path, openf1_handler(world), now=DURING_RACE_WEEK)
    car_urls = [u for u in urls if "/car_data?" in u]
    assert all("date>2024-03-02T15:00:02" in unquote(u) for u in car_urls)
    b = Bronze(tmp_path)
    car = b.read("openf1", "car_data", 2024, "9001")
    assert len(car) == 10 and not car.duplicated(["driver_number", "date"]).any()
    assert b.watermark("openf1", "car_data", 2024, "9001", "1")[2] == 5


# 429 waits for Retry-After; 5xx backs off 1 s, 2 s, ...; connection errors are retried too.
def test_retry_backoff_and_retry_after():
    clock = Clock()
    replies = iter([Resp(429, {}, {"Retry-After": "5"}), Resp(503, {}), requests.ConnectionError("reset"),
                    Resp(200, [{"ok": 1}])])
    attempts = []
    client = Client("t", "https://x", no_limit(), session=FakeSession(lambda u: next(replies)),
                    sleep=clock.sleep, jitter=lambda: 1.0, on_attempt=attempts.append)
    assert client.get("laps") == (200, b'[{"ok": 1}]')
    assert clock.sleeps == [5, 2, 4]
    assert [a.status for a in attempts] == [429, 503, None, 200]
    assert attempts[2].error.startswith("ConnectionError") and attempts[3].error == ""


# A client error is not retried, and a server that keeps failing ends in FetchError.
def test_no_retry_on_client_error_and_give_up_after_max_attempts():
    clock = Clock()
    bad = Client("t", "https://x", no_limit(), session=FakeSession(lambda u: Resp(400, {"detail": "bad"})),
                 sleep=clock.sleep)
    with pytest.raises(FetchError, match="HTTP 400"):
        bad.get("laps")
    assert clock.sleeps == []
    attempts = []
    down = Client("t", "https://x", no_limit(), session=FakeSession(lambda u: Resp(502, {})),
                  max_attempts=3, sleep=clock.sleep, jitter=lambda: 0.0, on_attempt=attempts.append)
    with pytest.raises(FetchError, match="gave up after 3"):
        down.get("laps")
    assert clock.sleeps == [0.5, 1.0] and len(attempts) == 3


# OpenF1's 404 for "no rows match" is a normal empty answer, not a failure.
def test_empty_status_is_not_an_error():
    client = Client("t", "https://x", no_limit(), session=FakeSession(lambda u: Resp(404, {"detail": "No results found."})),
                    empty_statuses=frozenset({404}))
    assert client.get("pit")[0] == 404


# The limiter never lets more than `limit` calls into any window.
def test_rate_limiter_respects_every_window():
    clock = Clock()
    limiter = RateLimiter([(3, 1.0), (5, 10.0)], clock=clock, sleep=clock.sleep)
    times = []
    for _ in range(12):
        limiter.wait()
        times.append(clock.t)
    for limit, window in ((3, 1.0), (5, 10.0)):
        assert all(sum(t <= s < t + window for s in times) <= limit for t in times)
    assert times[-1] >= 20.0  # 12 calls at 5 per 10 s


# Jolpica pages are followed to the end and lap rows are partitioned by round and driver.
def test_jolpica_pages_and_partitions(tmp_path):
    timings = [{"driverId": d, "position": str(i + 1), "time": "1:35.000"}
               for i, d in enumerate(["max_verstappen", "hamilton"])]
    laps = [{"number": str(n), "Timings": timings} for n in range(1, 76)]  # 150 timings

    def handle(url):
        endpoint, filters, _ = parse(url)
        offset = int(filters.get("offset", 0))
        path = urlsplit(url).path
        if path.endswith("/2024.json"):
            races = [{"season": "2024", "round": "1", "raceName": "Bahrain", "date": "2024-03-02",
                      "Circuit": {"circuitId": "bahrain"}}]
            return Resp(200, {"MRData": {"total": "1", "RaceTable": {"Races": races}}})
        if path.endswith("/laps.json"):
            page = laps[offset // 2: offset // 2 + 50]
            return Resp(200, {"MRData": {"total": "150", "RaceTable": {"Races": [
                {"season": "2024", "round": "1", "Laps": page}]}}})
        return Resp(200, {"MRData": {"total": "0", "RaceTable": {"Races": []}}})

    session = FakeSession(handle)
    b = Bronze(tmp_path)
    runner = Runner(b, b.start_run("jolpica", "test"))
    client = Client("jolpica", "https://api.jolpi.ca/ergast/f1", no_limit(), session=session)
    Jolpica(client, runner, today=date(2026, 1, 1)).run(2024)
    assert sum("/laps.json" in u for u in session.urls) == 2  # offsets 0 and 100
    assert sorted(p.parent.name for p in (tmp_path / "jolpica" / "laps").rglob("*.parquet")) == \
        ["driver=hamilton", "driver=max_verstappen"]
    laps_back = b.read("jolpica", "laps", 2024)
    assert len(laps_back) == 150 and laps_back["lap"].max() == 75
    assert (tmp_path / "jolpica" / "races" / "year=2024").is_dir()
    assert b.read("jolpica", "races", 2024)["Circuit_circuitId"].tolist() == ["bahrain"]


# FastF1 frames become plain JSON types: seconds for timedeltas, ISO strings, None for missing.
def test_fastf1_frame_rows():
    df = pd.DataFrame({"LapTime": pd.to_timedelta(["90.5s", None]), "Driver": ["VER", "HAM"],
                       "LapStartDate": pd.to_datetime(["2024-03-02 15:00", None]), "Stint": [1.0, None]})
    rows = frame_rows(df)
    assert rows[0] == {"LapTime": 90.5, "Driver": "VER", "LapStartDate": "2024-03-02T15:00:00", "Stint": 1.0}
    assert rows[1]["LapTime"] is None and rows[1]["LapStartDate"] is None and rows[1]["Stint"] is None
    json.dumps(rows)


# A unit with no partition function lands at its own session and driver.
def test_unit_key():
    u = Unit("openf1", "car_data", 2024, lambda s: [], session="9001", driver="1")
    assert u.key == "openf1/car_data/2024/9001/1"


# Rows that break their contract are quarantined with the reason; the rest of the batch lands.
def test_contract_violations_go_to_quarantine(tmp_path):
    world = openf1_world()
    world["laps"][1]["lap_number"] = "2"        # text where a number is expected
    del world["laps"][2]["driver_number"]       # a key missing
    runner, _ = run_openf1(tmp_path, openf1_handler(world))
    assert runner.quarantined == 2 and runner.failed == 0
    b = Bronze(tmp_path)
    q = b.con.execute("SELECT endpoint, reason FROM meta.quarantine ORDER BY reason").fetchall()
    assert q == [("laps", "driver_number missing"), ("laps", "lap_number is str, expected int")]
    assert len(b.read("openf1", "laps", 2024, "9001")) == 2


# Contract types: ints are floats too, bools are not ints, '?' allows null.
def test_contract_type_rules():
    from f1sector.ingest.contracts import violations

    c = {"a": "float", "b": "int", "c": "str?"}
    assert violations({"a": 1, "b": 2, "c": None}, c) == []
    assert violations({"a": True, "b": 2.0}, c) == ["a is bool, expected float", "b is float, expected int"]


# Each 429 doubles the gap between calls; a run of successes halves it back to nothing.
def test_limiter_slows_down_after_429_and_recovers():
    clock = Clock()
    limiter = RateLimiter([(100, 1.0)], clock=clock, sleep=clock.sleep)
    limiter.wait()
    limiter.throttled()
    limiter.throttled()
    assert limiter.gap == 1.0
    limiter.wait()
    assert clock.t == 1.0
    for _ in range(RateLimiter.RELAX_AFTER):
        limiter.succeeded()
    assert limiter.gap == 0.5
    for _ in range(RateLimiter.RELAX_AFTER):
        limiter.succeeded()
    assert limiter.gap == 0.0


# Every run publishes the manifest as Parquet, matching meta.files.
def test_manifest_is_published_after_each_run(tmp_path):
    run_openf1(tmp_path, openf1_handler(openf1_world()))
    manifest = duckdb.sql(f"SELECT * FROM '{tmp_path / '_meta' / 'files.parquet'}'").df()
    assert len(manifest) == len(list(tmp_path.rglob("part-*.parquet")))
    assert {"path", "sha256", "fetched_at", "rows"} <= set(manifest.columns)


# A column that is null throughout one file keeps its type, so files of an endpoint read together.
def test_files_of_an_endpoint_share_column_types(tmp_path):
    b = Bronze(tmp_path)
    now = datetime.now(timezone.utc)
    quali = [{"Abbreviation": "VER", "DriverNumber": "1", "Q1": 90.1, "Status": "Finished"}]
    race = [{"Abbreviation": "VER", "DriverNumber": "1", "Q1": None, "Status": None, "Extra": None}]
    for session, rows in (("01_Q", quali), ("01_R", race)):
        f = b.write("fastf1", "results", 2024, session, "", rows, "snapshot", now)
        b.commit([f], "fastf1", "results", 2024, session, "", None, True, 1, "r")
    types = dict(duckdb.sql(f"DESCRIBE SELECT * FROM read_parquet('{tmp_path}/fastf1/results/**/*.parquet', "
                            "union_by_name = true, hive_partitioning = false)").fetchall()[i][:2]
                 for i in range(4))
    assert types == {"Abbreviation": "VARCHAR", "DriverNumber": "VARCHAR", "Q1": "DOUBLE", "Status": "VARCHAR"}
    assert b.read("fastf1", "results", 2024)["Q1"].tolist()[0] == 90.1
