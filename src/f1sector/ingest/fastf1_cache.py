"""Land the local FastF1 cache in bronze: the event schedule, and laps, classification and race
control messages per session.

The F1 live timing archive behind FastF1 refuses downloads since October 2026 (see
DATA_SOURCES.md), so this reads the cache in offline mode and never touches the network. Rows are
FastF1's own columns, with timedeltas as seconds and timestamps as ISO strings, so the three
sources land in the same plain types.
"""

from __future__ import annotations

import logging

import numpy as np
import pandas as pd

from f1sector.ingest.http import FetchError
from f1sector.ingest.runner import Runner, Unit

SOURCE = "fastf1"
SESSIONS = ("Q", "S", "R")
ENDPOINTS = ("schedule", "laps", "results", "race_control")


# FastF1 helper: a frame as JSON-ready rows (timedeltas in seconds, timestamps ISO, NaN as None).
def frame_rows(df: pd.DataFrame) -> list[dict]:
    out = df.copy()
    for col in out.columns:
        if pd.api.types.is_timedelta64_dtype(out[col]):
            out[col] = out[col].dt.total_seconds()
        elif pd.api.types.is_datetime64_any_dtype(out[col]):
            out[col] = out[col].map(lambda t: None if pd.isna(t) else t.isoformat())
    out = out.astype(object).where(out.notna(), None)
    return [{k: (v.item() if isinstance(v, np.generic) else v) for k, v in r.items()}
            for r in out.to_dict("records")]


class FastF1Cache:
    def __init__(self, runner: Runner, cache_dir: str, endpoints: list[str] | None = None):
        self.runner = runner
        self.cache_dir = cache_dir
        self.endpoints = endpoints or list(ENDPOINTS)

    def run(self, year: int, sessions: tuple[str, ...] = SESSIONS, rounds: list[int] | None = None) -> None:
        import fastf1

        fastf1.Cache.enable_cache(self.cache_dir)
        fastf1.Cache.offline_mode(True)
        fastf1.set_log_level("ERROR")
        logging.getLogger("fastf1").setLevel(logging.ERROR)
        schedule = fastf1.get_event_schedule(year, include_testing=False)
        if "schedule" in self.endpoints:
            self.runner.land(Unit(SOURCE, "schedule", year, lambda _: frame_rows(pd.DataFrame(schedule))))
        for ev in schedule.itertuples():
            if rounds and ev.RoundNumber not in rounds:
                continue
            for code in sessions:
                if code == "S" and "sprint" not in ev.EventFormat:
                    continue
                self.run_session(year, int(ev.RoundNumber), code)

    # FastF1 run: load one session from the cache once, and land each endpoint from it.
    def run_session(self, year: int, rnd: int, code: str) -> None:
        import fastf1

        key = f"{rnd:02d}_{code}"
        loaded = {}

        def session():
            if "s" not in loaded:
                try:
                    s = fastf1.get_session(year, rnd, code)
                    s.load(laps=True, telemetry=False, weather=False, messages=True)
                except Exception as exc:  # not in the cache, or a corrupt entry
                    raise FetchError(f"fastf1 {year} {key}: {exc}") from exc
                loaded["s"] = s
            return loaded["s"]

        fetch = {
            "laps": lambda _: frame_rows(session().laps),
            "results": lambda _: frame_rows(session().results),
            "race_control": lambda _: frame_rows(session().race_control_messages),
        }
        for endpoint in self.endpoints:
            if endpoint == "schedule":
                continue
            self.runner.land(Unit(SOURCE, endpoint, year, fetch[endpoint], session=key,
                                  partition=(lambda r: (key, r["Driver"])) if endpoint == "laps" else None))
