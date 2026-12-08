"""Data contracts checked at landing: the columns each endpoint must send, and their types.

A row that breaks its contract (a key missing, a number arriving as text) is not landed. It goes
to ``meta.quarantine`` with the reason, and the rest of the batch lands as usual, so one bad
row never blocks a session and never reaches the silver layer. Columns a contract does not
list are allowed through, since sources add fields over time; the contract covers every column
the dbt models read.

The contract is also the landed schema: every file of an endpoint has every contract column,
cast to its type, even when the source left the key out (Jolpica sends no SecondPractice on a
sprint weekend) or sent null throughout. So a model never meets a missing column, however few
files it reads.

Types: ``int``, ``float`` (an int is accepted), ``str``, ``bool``, ``list``, ``any``. A
trailing ``?`` allows null; without it the column must be present and non-null.
"""

from __future__ import annotations

_CHECKS = {
    "int": lambda v: isinstance(v, int) and not isinstance(v, bool),
    "float": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
    "str": lambda v: isinstance(v, str),
    "bool": lambda v: isinstance(v, bool),
    "list": lambda v: isinstance(v, list),
    "any": lambda v: True,
}

_OPENF1_KEYS = {"session_key": "int", "meeting_key": "int"}
_TELEMETRY = {**_OPENF1_KEYS, "driver_number": "int", "date": "str"}
_JOLPICA_RACE = {"season": "str", "round": "str"}
_JOLPICA_RESULT = {  # one shape for race, sprint and qualifying, so the three union cleanly
    **_JOLPICA_RACE, "raceName": "str?", "date": "str?", "Driver_driverId": "str",
    "Constructor_constructorId": "str", "position": "str", "positionText": "str?", "number": "str?",
    "Driver_code": "str?", "Driver_permanentNumber": "str?", "Driver_givenName": "str?",
    "Driver_familyName": "str?", "Driver_dateOfBirth": "str?", "Driver_nationality": "str?",
    "Constructor_name": "str?", "Constructor_nationality": "str?", "points": "str?", "grid": "str?",
    "laps": "str?", "status": "str?", "Time_millis": "str?", "Time_time": "str?",
    "FastestLap_Time_time": "str?", "FastestLap_rank": "str?", "Q1": "str?", "Q2": "str?", "Q3": "str?"}
_JOLPICA_SESSIONS = {f"{s}_{part}": "str?" for s in ("FirstPractice", "SecondPractice", "ThirdPractice",
                                                    "SprintQualifying", "Sprint", "Qualifying")
                     for part in ("date", "time")}

CONTRACTS: dict[tuple[str, str], dict[str, str]] = {
    ("openf1", "meetings"): {"meeting_key": "int", "year": "int", "meeting_name": "str?",
                             "meeting_official_name": "str?", "date_start": "str", "circuit_key": "int?",
                             "circuit_short_name": "str?", "country_name": "str?", "location": "str?",
                             "is_cancelled": "bool?"},
    ("openf1", "sessions"): {**_OPENF1_KEYS, "session_name": "str", "session_type": "str",
                             "date_start": "str", "date_end": "str", "year": "int", "is_cancelled": "bool?"},
    ("openf1", "drivers"): {**_OPENF1_KEYS, "driver_number": "int", "name_acronym": "str?",
                            "full_name": "str?", "first_name": "str?", "last_name": "str?",
                            "team_name": "str?", "country_code": "str?"},
    ("openf1", "car_data"): {**_TELEMETRY, "speed": "int?", "throttle": "int?", "brake": "int?",
                             "rpm": "int?", "n_gear": "int?", "drs": "int?"},
    ("openf1", "location"): {**_TELEMETRY, "x": "float?", "y": "float?", "z": "float?"},
    ("openf1", "laps"): {**_OPENF1_KEYS, "driver_number": "int", "lap_number": "int",
                         "date_start": "str?", "lap_duration": "float?", "duration_sector_1": "float?",
                         "duration_sector_2": "float?", "duration_sector_3": "float?",
                         "is_pit_out_lap": "bool?", "i1_speed": "int?", "i2_speed": "int?", "st_speed": "int?"},
    ("openf1", "stints"): {**_OPENF1_KEYS, "driver_number": "int", "stint_number": "int",
                           "lap_start": "int?", "lap_end": "int?", "compound": "str?", "tyre_age_at_start": "int?"},
    ("openf1", "pit"): {**_OPENF1_KEYS, "driver_number": "int", "lap_number": "int", "date": "str",
                        "pit_duration": "float?"},
    # Gaps are seconds, or text such as "+1 LAP" for lapped cars.
    ("openf1", "intervals"): {**_TELEMETRY, "gap_to_leader": "any?", "interval": "any?"},
    ("openf1", "weather"): {**_OPENF1_KEYS, "date": "str", "air_temperature": "float?",
                            "track_temperature": "float?", "humidity": "float?", "pressure": "float?",
                            "rainfall": "int?", "wind_speed": "float?", "wind_direction": "int?"},
    ("openf1", "race_control"): {**_OPENF1_KEYS, "date": "str", "message": "str",
                                 "driver_number": "int?", "lap_number": "int?", "category": "str?",
                                 "flag": "str?", "scope": "str?", "sector": "int?"},
    ("jolpica", "races"): {**_JOLPICA_RACE, "raceName": "str", "date": "str", "time": "str?", "url": "str?",
                           "Circuit_circuitId": "str", "Circuit_circuitName": "str?",
                           "Circuit_Location_locality": "str?", "Circuit_Location_country": "str?",
                           "Circuit_Location_lat": "str?", "Circuit_Location_long": "str?",
                           **_JOLPICA_SESSIONS},
    ("jolpica", "results"): _JOLPICA_RESULT,
    ("jolpica", "sprint"): _JOLPICA_RESULT,
    ("jolpica", "qualifying"): _JOLPICA_RESULT,
    ("jolpica", "laps"): {**_JOLPICA_RACE, "lap": "int", "driverId": "str", "position": "str",
                          "time": "str"},
    ("fastf1", "schedule"): {"RoundNumber": "int", "EventName": "str", "EventFormat": "str",
                             "OfficialEventName": "str?", "Country": "str?", "Location": "str?",
                             "EventDate": "str?",
                             **{f"Session{i}{part}": "str?" for i in range(1, 6) for part in ("", "DateUtc")}},
    ("fastf1", "laps"): {"Driver": "str", "DriverNumber": "str?", "Team": "str?", "LapNumber": "float",
                         "Stint": "float?", "Compound": "str?", "TyreLife": "float?", "LapTime": "float?",
                         "Sector1Time": "float?", "Sector2Time": "float?", "Sector3Time": "float?",
                         "PitInTime": "float?", "PitOutTime": "float?",
                         "TrackStatus": "str?", "Deleted": "bool?", "IsAccurate": "bool?"},
    ("fastf1", "results"): {"Abbreviation": "str", "DriverNumber": "str", "DriverId": "str?",
                            "TeamId": "str?", "TeamName": "str?", "FullName": "str?", "CountryCode": "str?",
                            "Position": "float?", "Status": "str?", "Laps": "float?", "Time": "float?",
                            "Q1": "float?", "Q2": "float?", "Q3": "float?"},
    ("fastf1", "race_control"): {"Message": "str", "Category": "str?", "Time": "str?"},
}


# Contract check: the reasons one row breaks its contract (empty when it passes).
def violations(row: dict, contract: dict[str, str]) -> list[str]:
    out = []
    for col, spec in contract.items():
        kind, nullable = spec.rstrip("?"), spec.endswith("?")
        value = row.get(col)
        if value is None:
            if not nullable:
                out.append(f"{col} missing" if col not in row else f"{col} is null")
        elif not _CHECKS[kind](value):
            out.append(f"{col} is {type(value).__name__}, expected {kind}")
    return out


# Contract check: split a batch into rows that pass and (row, reasons) for rows that don't.
def split(source: str, endpoint: str, rows: list[dict]) -> tuple[list[dict], list[tuple[dict, str]]]:
    contract = CONTRACTS.get((source, endpoint))
    if contract is None:
        return rows, []
    good, bad = [], []
    for r in rows:
        reasons = violations(r, contract)
        if reasons:
            bad.append((r, "; ".join(reasons)))
        else:
            good.append(r)
    return good, bad
