"""A small bronze store, consistent across all three sources, for testing the dbt project.

Round 1 ("Test") is the two-session dataset from conftest.make_dataset (every cleaning rule
fires) as FastF1, OpenF1 and Jolpica would land it, with synthetic telemetry. Round 2
("Second", a sprint weekend) has only schedules and classifications, and a line-up change:
CCC moves from T2 to T1 into BBB's seat, BBB sits out and DDD joins T2.

    python tests/bronze_fixture.py OUT_DIR      # what CI builds dbt against
"""

from __future__ import annotations

import math
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from conftest import make_dataset  # noqa: E402

from f1sector.ingest.bronze import Bronze  # noqa: E402

YEAR = 2024
LANDED = datetime(2024, 12, 1, tzinfo=timezone.utc)
DRIVERS = {  # abbreviation -> (driver_id, car number, given, family)
    "AAA": ("driver_aaa", 11, "Alice", "Aaland"),
    "BBB": ("driver_bbb", 22, "Bob", "Bertrand"),
    "CCC": ("driver_ccc", 33, "Cleo", "Castell"),
    "DDD": ("driver_ddd", 44, "Dan", "Dorsey"),
}
TEAMS = {"T1": ("t1", "Team One"), "T2": ("t2", "Team Two")}
SESSION_START = {  # (round, code) -> UTC start
    (1, "FP1"): datetime(2024, 2, 29, 11, 30), (1, "Q"): datetime(2024, 3, 1, 16, 0),
    (1, "R"): datetime(2024, 3, 2, 15, 0),
    (2, "FP1"): datetime(2024, 3, 8, 11, 30), (2, "SQ"): datetime(2024, 3, 8, 15, 30),
    (2, "S"): datetime(2024, 3, 9, 11, 0), (2, "Q"): datetime(2024, 3, 9, 15, 0),
    (2, "R"): datetime(2024, 3, 10, 15, 0),
}
NAMES = {"FP1": "Practice 1", "SQ": "Sprint Qualifying", "S": "Sprint", "Q": "Qualifying", "R": "Race"}
OPENF1_KEYS = {(1, "Q"): 9001, (1, "R"): 9002, (2, "S"): 9003, (2, "Q"): 9004, (2, "R"): 9005}
# Round 2 line-up and classification order: (abbreviation, team).
ROUND2 = [("AAA", "T1"), ("CCC", "T1"), ("DDD", "T2")]


def _iso(t: datetime) -> str:
    return t.strftime("%Y-%m-%dT%H:%M:%S.%f") + "+00:00"


def _laptime(seconds: float) -> str:
    return f"{int(seconds // 60)}:{seconds % 60:06.3f}"


def _clean(v):
    if isinstance(v, (float, np.floating)) and math.isnan(v):
        return None
    return v.item() if isinstance(v, np.generic) else v


# Fixture helper: land rows through the real bronze store, one file per partition.
def land(b: Bronze, source: str, endpoint: str, rows: list[dict], key=lambda r: ("", ""),
         mode: str = "snapshot", fetched_at: datetime = LANDED) -> None:
    groups = defaultdict(list)
    for r in rows:
        groups[key(r)].append({k: _clean(v) for k, v in r.items()})
    for (session, driver), part in groups.items():
        f = b.write(source, endpoint, YEAR, session, driver, part, mode, fetched_at)
        b.commit([f] if f else [], source, endpoint, YEAR, session, driver, None, True, len(part), "fixture")


def fastf1_results(raw: pd.DataFrame, classification: pd.DataFrame) -> list[dict]:
    rows = []
    for c in classification.itertuples():
        driver_id, number, given, family = DRIVERS[c.Driver]
        team = raw.loc[raw["Driver"] == c.Driver, "Team"].iloc[0]
        rows.append({"_session": f"01_{c.Session}", "Abbreviation": c.Driver, "DriverNumber": str(number),
                     "DriverId": driver_id, "TeamId": TEAMS[team][0], "TeamName": team,
                     "FullName": f"{given} {family}", "CountryCode": "TST",
                     "Position": c.Position, "Status": c.Status, "Laps": c.Laps,
                     "Q1": c.OfficialBest, "Q2": None, "Q3": None, "Time": c.RaceTime})
    return rows


def jolpica_classified(rnd: int, code: str, entries: list[tuple[str, str]], laps: dict | None = None) -> list[dict]:
    rows = []
    for pos, (abbr, team) in enumerate(entries, start=1):
        driver_id, number, given, family = DRIVERS[abbr]
        row = {"season": str(YEAR), "round": str(rnd), "raceName": "Test Grand Prix" if rnd == 1 else "Second Grand Prix",
               "date": "2024-03-02" if rnd == 1 else "2024-03-10", "number": str(number),
               "position": str(pos), "Driver_driverId": driver_id, "Driver_code": abbr,
               "Driver_permanentNumber": str(number), "Driver_givenName": given, "Driver_familyName": family,
               "Driver_dateOfBirth": "2000-01-01", "Driver_nationality": "Testish",
               "Constructor_constructorId": TEAMS[team][0], "Constructor_name": TEAMS[team][1],
               "Constructor_nationality": "Testish"}
        if code == "Q":
            row.update({"Q1": _laptime(90.0 + pos / 10), "Q2": None, "Q3": None})
        else:
            row.update({"positionText": str(pos), "points": str(26 - pos), "grid": str(pos),
                        "laps": str((laps or {}).get(abbr, 10)), "status": "Finished"})
        rows.append(row)
    return rows


def openf1_session_rows(raw: pd.DataFrame) -> dict[str, list[dict]]:
    """Laps, telemetry and position samples for round 1, timed from each session's start."""
    out = defaultdict(list)
    for (code, driver), g in raw.groupby(["Session", "Driver"], sort=True):
        key = OPENF1_KEYS[(1, code)]
        number = DRIVERS[driver][1]
        t = SESSION_START[(1, code)] + timedelta(minutes=5)
        for lap in g.sort_values("LapNumber").itertuples():
            duration = lap.LapTime if not math.isnan(lap.LapTime) else float(np.nansum([lap.S1, lap.S2, lap.S3]))
            base = {"session_key": key, "meeting_key": 1001, "driver_number": number}
            out["laps"].append({**base, "lap_number": int(lap.LapNumber), "date_start": _iso(t),
                                "lap_duration": None if math.isnan(lap.LapTime) else lap.LapTime,
                                "duration_sector_1": lap.S1, "duration_sector_2": lap.S2,
                                "duration_sector_3": lap.S3, "is_pit_out_lap": bool(lap.InPit),
                                "i1_speed": 280, "i2_speed": 290, "st_speed": 310})
            n = int(duration / 0.27)
            for i in range(n):
                frac = i / n
                braking = any(a <= frac < a + 0.05 for a in (0.2, 0.5, 0.8))
                drs = driver == "AAA" and 0.05 <= frac < 0.15
                ts = _iso(t + timedelta(seconds=i * 0.27 + 0.01))
                out["car_data"].append({**base, "date": ts, "speed": 150 if braking else 250 + (i % 7),
                                        "throttle": 0 if braking else 100, "brake": 100 if braking else 0,
                                        "rpm": 11000, "n_gear": 4 if braking else 8, "drs": 12 if drs else 0})
                out["location"].append({**base, "date": ts, "x": 1000 * math.cos(2 * math.pi * frac),
                                        "y": 1000 * math.sin(2 * math.pi * frac), "z": 0.0})
            t += timedelta(seconds=duration + 0.5)
    return out


# Fixture: write the whole store and publish its manifest.
def build(root: str | Path) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Returns the (laps, classification) the round 1 data was made from, for parity checks."""
    raw, classification = make_dataset()
    b = Bronze(root)
    by_session = lambda r: (r.pop("_session"), "")  # noqa: E731

    schedule = []
    for rnd, name, fmt in ((1, "Test Grand Prix", "conventional"), (2, "Second Grand Prix", "sprint_qualifying")):
        codes = [c for (r, c) in SESSION_START if r == rnd]
        row = {"RoundNumber": rnd, "EventName": name, "OfficialEventName": name.upper(), "Country": "Testland",
               "Location": "Testville", "EventFormat": fmt, "EventDate": "2024-03-02T00:00:00" if rnd == 1 else "2024-03-10T00:00:00"}
        for i in range(5):
            code = codes[i] if i < len(codes) else None
            row[f"Session{i + 1}"] = NAMES[code] if code else "None"
            row[f"Session{i + 1}DateUtc"] = SESSION_START[(rnd, code)].isoformat() if code else None
        schedule.append(row)
    land(b, "fastf1", "schedule", schedule)

    ff_laps = [{"_session": f"01_{r.Session}", "Driver": r.Driver, "DriverNumber": str(DRIVERS[r.Driver][1]),
                "Team": r.Team, "LapNumber": float(r.LapNumber), "Stint": float(r.Stint), "Compound": r.Compound,
                "TyreLife": r.TyreLife, "TrackStatus": r.TrackStatus, "IsAccurate": bool(r.IsAccurate),
                "Deleted": bool(r.Deleted), "PitInTime": 1000.0 if r.InPit else None, "PitOutTime": None,
                "Sector1Time": r.S1, "Sector2Time": r.S2, "Sector3Time": r.S3, "LapTime": r.LapTime}
               for r in raw.itertuples()]
    land(b, "fastf1", "laps", ff_laps, key=lambda r: (r.pop("_session"), r["Driver"]))
    land(b, "fastf1", "results", fastf1_results(raw, classification), key=by_session)
    land(b, "fastf1", "race_control", [{"_session": f"01_{c}", "Message": "GREEN LIGHT", "Category": "Flag",
                                        "Time": SESSION_START[(1, c)].isoformat()} for c in ("Q", "R")], key=by_session)

    races = []
    for rnd, name in ((1, "Test Grand Prix"), (2, "Second Grand Prix")):
        r = {"season": str(YEAR), "round": str(rnd), "raceName": name, "date": SESSION_START[(rnd, "R")].date().isoformat(),
             "time": SESSION_START[(rnd, "R")].strftime("%H:%M:%SZ"), "url": "https://example.org",
             "Circuit_circuitId": f"circuit_{rnd}", "Circuit_circuitName": f"Circuit {rnd}",
             "Circuit_Location_locality": "Testville", "Circuit_Location_country": "Testland",
             "Circuit_Location_lat": "1.0", "Circuit_Location_long": "2.0"}
        for code, col in (("FP1", "FirstPractice"), ("SQ", "SprintQualifying"), ("S", "Sprint"), ("Q", "Qualifying")):
            if (rnd, code) in SESSION_START:
                r[f"{col}_date"] = SESSION_START[(rnd, code)].date().isoformat()
                r[f"{col}_time"] = SESSION_START[(rnd, code)].strftime("%H:%M:%SZ")
        races.append(r)
    land(b, "jolpica", "races", races)

    finished = raw[raw["Session"] == "R"].groupby("Driver")["LapNumber"].max().to_dict()
    r1 = [("AAA", "T1"), ("BBB", "T1")]
    by_round = lambda code: (lambda r: (f"{int(r['round']):02d}_{code}", ""))  # noqa: E731
    land(b, "jolpica", "results", jolpica_classified(1, "R", r1, finished) + jolpica_classified(2, "R", ROUND2), key=by_round("R"))
    land(b, "jolpica", "sprint", jolpica_classified(2, "S", ROUND2), key=by_round("S"))
    land(b, "jolpica", "qualifying", jolpica_classified(1, "Q", r1 + [("CCC", "T2")]) + jolpica_classified(2, "Q", ROUND2),
         key=by_round("Q"))
    jl = []
    for lap in raw[raw["Session"] == "R"].itertuples():
        t = lap.LapTime if not math.isnan(lap.LapTime) else lap.S1 + lap.S2 + lap.S3
        jl.append({"season": str(YEAR), "round": "1", "lap": int(lap.LapNumber), "driverId": DRIVERS[lap.Driver][0],
                   "position": "1" if lap.Driver == "AAA" else "2", "time": _laptime(t)})
    land(b, "jolpica", "laps", jl, key=lambda r: ("01_R", r["driverId"]))

    meetings = [{"meeting_key": 1000, "year": YEAR, "meeting_name": "Pre-Season Testing", "date_start": _iso(datetime(2024, 2, 21, 7))},
                {"meeting_key": 1001, "year": YEAR, "meeting_name": "Test Grand Prix", "date_start": _iso(datetime(2024, 2, 29, 9))},
                {"meeting_key": 1002, "year": YEAR, "meeting_name": "Second Grand Prix", "date_start": _iso(datetime(2024, 3, 8, 9))}]
    land(b, "openf1", "meetings", [{**m, "is_cancelled": False} for m in meetings])
    sessions = [{"session_key": k, "meeting_key": 1000 + rnd, "year": YEAR, "session_name": NAMES[code],
                 "session_type": "Race" if code in ("R", "S") else "Qualifying", "is_cancelled": False,
                 "date_start": _iso(SESSION_START[(rnd, code)]), "date_end": _iso(SESSION_START[(rnd, code)] + timedelta(hours=2))}
                for (rnd, code), k in OPENF1_KEYS.items()]
    land(b, "openf1", "sessions", sessions)
    drivers = [{"session_key": OPENF1_KEYS[(1, code)], "meeting_key": 1001, "driver_number": DRIVERS[d][1],
                "name_acronym": d, "full_name": f"{DRIVERS[d][2]} {DRIVERS[d][3].upper()}", "first_name": DRIVERS[d][2],
                "last_name": DRIVERS[d][3], "team_name": TEAMS[team][1] + " Racing", "country_code": "TST"}
               for code in ("Q", "R") for d, team in raw.loc[raw["Session"] == code, ["Driver", "Team"]].drop_duplicates().values]
    land(b, "openf1", "drivers", drivers, key=lambda r: (str(r["session_key"]), ""))
    per_driver = lambda r: (str(r["session_key"]), str(r["driver_number"]))  # noqa: E731
    per_session = lambda r: (str(r["session_key"]), "")  # noqa: E731
    telemetry = openf1_session_rows(raw)
    land(b, "openf1", "laps", telemetry["laps"], key=per_driver)
    land(b, "openf1", "car_data", telemetry["car_data"], key=per_driver, mode="append")
    land(b, "openf1", "location", telemetry["location"], key=per_driver, mode="append")
    land(b, "openf1", "stints", [{"session_key": 9002, "meeting_key": 1001, "driver_number": n, "stint_number": 1,
                                  "lap_start": 1, "lap_end": 11, "compound": "MEDIUM", "tyre_age_at_start": 0}
                                 for n in (11, 22)], key=per_driver)
    land(b, "openf1", "pit", [{"session_key": 9002, "meeting_key": 1001, "driver_number": 11, "lap_number": 8,
                               "date": _iso(SESSION_START[(1, "R")] + timedelta(minutes=20)), "pit_duration": 22.5}],
         key=per_driver)
    land(b, "openf1", "intervals", [{"session_key": 9002, "meeting_key": 1001, "driver_number": 22, "gap_to_leader": 1.5,
                                     "interval": 1.5, "date": _iso(SESSION_START[(1, "R")] + timedelta(minutes=10))}],
         key=per_driver, mode="append")
    land(b, "openf1", "weather", [{"session_key": k, "meeting_key": 1001, "date": _iso(SESSION_START[(1, c)]),
                                   "air_temperature": 20.0, "track_temperature": 30.0, "humidity": 50.0,
                                   "pressure": 1013.0, "rainfall": 0, "wind_speed": 1.0, "wind_direction": 90}
                                  for (r, c), k in OPENF1_KEYS.items() if r == 1], key=per_session, mode="append")
    land(b, "openf1", "race_control", [{"session_key": k, "meeting_key": 1001, "date": _iso(SESSION_START[(1, c)]),
                                        "message": "GREEN LIGHT", "category": "Flag", "flag": "GREEN",
                                        "driver_number": None, "lap_number": 1, "scope": "Track", "sector": None}
                                       for (r, c), k in OPENF1_KEYS.items() if r == 1], key=per_session, mode="append")
    b.export_manifest()
    b.close()
    return raw, classification


if __name__ == "__main__":
    build(sys.argv[1])
    print(f"fixture bronze written to {sys.argv[1]}")
