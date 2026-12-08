"""OpenF1 extractor (https://openf1.org): telemetry, location, laps, stints, pit stops,
intervals, weather and race control, from 2023 on.

Requests per session: one per session-level endpoint (laps, stints and pit stops are split into
one partition per driver after the fetch), plus one per driver for ``car_data`` and
``location``, which are too large to fetch for the whole field at once. The free tier allows
3 requests a second and 30 a minute.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

import pandas as pd

from f1sector.ingest.http import Client, RateLimiter
from f1sector.ingest.runner import Runner, Unit

SOURCE = "openf1"
BASE_URL = "https://api.openf1.org/v1"
LIMITS = [(3, 1.5), (30, 61.0)]  # published limits, with margin: requests reach the server unevenly
SESSION_NAMES = ("Qualifying", "Sprint", "Race")
SETTLE = timedelta(days=1)  # a session's data is treated as final this long after it ends

# endpoint -> (scope, mode). Scopes: 'session' one file per session; 'session_by_driver' one
# request per session split into driver partitions; 'driver' one request per driver.
ENDPOINTS = {
    "drivers": ("session", "snapshot"),
    "laps": ("session_by_driver", "snapshot"),
    "stints": ("session_by_driver", "snapshot"),
    "pit": ("session_by_driver", "snapshot"),
    "intervals": ("session_by_driver", "append"),  # races and sprints only
    "weather": ("session", "append"),
    "race_control": ("session", "append"),
    "car_data": ("driver", "append"),
    "location": ("driver", "append"),
}


# OpenF1 helper: a client with OpenF1's rate limits; its 404 means "no rows match", not an error.
def make_client(on_attempt=None, **kwargs) -> Client:
    return Client(SOURCE, BASE_URL, RateLimiter(LIMITS), empty_statuses=frozenset({404}),
                  on_attempt=on_attempt, **kwargs)


CODES = {"Practice 1": "FP1", "Practice 2": "FP2", "Practice 3": "FP3", "Qualifying": "Q", "Sprint": "S",
         "Race": "R", "Sprint Qualifying": "SQ", "Sprint Shootout": "SQ"}


# OpenF1 helper: each session's id as every other source names it (2024_05_S), from the
# meeting's round: the season's Grands Prix numbered by date, testing left out (as in dbt).
def session_ids(sessions: pd.DataFrame, meetings: pd.DataFrame) -> pd.Series:
    gp = meetings[~meetings["meeting_name"].str.contains("testing", case=False, na=False)]
    rounds = dict(zip(gp.sort_values("date_start")["meeting_key"], range(1, len(gp) + 1)))
    return pd.Series([f"{y}_{rounds[m]:02d}_{CODES.get(n, n)}" if m in rounds else None
                      for y, m, n in zip(sessions["year"], sessions["meeting_key"], sessions["session_name"])],
                     index=sessions.index)


# OpenF1 helper: a row's driver partition; race control rows about the whole field have none.
def _driver_of(row: dict) -> str:
    d = row.get("driver_number")
    return "unknown" if d is None else str(d)


class OpenF1:
    def __init__(self, client: Client, runner: Runner, endpoints: list[str] | None = None,
                 session_names: tuple[str, ...] = SESSION_NAMES, now: datetime | None = None):
        unknown = set(endpoints or []) - set(ENDPOINTS)
        if unknown:
            raise ValueError(f"unknown OpenF1 endpoints: {sorted(unknown)}")
        self.client = client
        self.runner = runner
        self.endpoints = endpoints or list(ENDPOINTS)
        self.session_names = session_names
        self.now = now or datetime.now(timezone.utc)

    # OpenF1 fetch: one GET, parsed; a 404 (nothing matches the filter) is an empty list.
    def _get(self, endpoint: str, query: str) -> list[dict]:
        status, body = self.client.get(endpoint, query)
        return [] if status == 404 else json.loads(body)

    # OpenF1 fetch: a fetch function for a unit; append units ask only for rows after the watermark.
    def _fetcher(self, endpoint: str, query: str):
        def fetch(since: str | None) -> list[dict]:
            return self._get(endpoint, query + (f"&date>{quote(since, safe=':')}" if since else ""))
        return fetch

    def _unit(self, endpoint: str, year: int, session: str = "", driver: str = "", query: str = "",
              closes: bool = True) -> Unit:
        scope, mode = ENDPOINTS.get(endpoint, ("year", "snapshot"))
        return Unit(SOURCE, endpoint, year, self._fetcher(endpoint, query), session=session,
                    driver=driver, mode=mode, watermark_field="date" if mode == "append" else None,
                    partition=(lambda r: (session, _driver_of(r))) if scope == "session_by_driver" else None,
                    closes=closes)

    # OpenF1 run: the year's meetings and sessions, then every chosen session that has started.
    def run(self, year: int, session_keys: list[int] | None = None,
            max_sessions: int | None = None, only_ids: list[str] | None = None) -> None:
        """``only_ids`` limits the run to sessions named as elsewhere, such as 2024_05_S."""
        season_over = year < self.now.year
        for endpoint in ("meetings", "sessions"):
            if not self.runner.land(self._unit(endpoint, year, query=f"year={year}", closes=season_over)):
                return
        sessions = self.runner.bronze.read(SOURCE, "sessions", year)
        sessions["date_start"] = pd.to_datetime(sessions["date_start"], utc=True)
        sessions["date_end"] = pd.to_datetime(sessions["date_end"], utc=True)
        chosen = sessions[sessions["session_name"].isin(self.session_names)
                          & (sessions["date_start"] < self.now)]
        if session_keys:
            chosen = chosen[chosen["session_key"].isin(session_keys)]
        if only_ids:
            ids = session_ids(chosen, self.runner.bronze.read(SOURCE, "meetings", year))
            chosen = chosen[ids.isin(only_ids)]
        chosen = chosen.sort_values("date_start").head(max_sessions)
        for s in chosen.itertuples():
            self.run_session(year, s)

    # OpenF1 run: every endpoint for one session; skipped if its driver list can't be fetched.
    def run_session(self, year: int, s) -> None:
        key = str(s.session_key)
        q = f"session_key={key}"
        closes = s.date_end + SETTLE < self.now
        if not self.runner.land(self._unit("drivers", year, key, query=q, closes=closes)):
            return
        drivers = self.runner.bronze.read(SOURCE, "drivers", year, key)
        numbers = sorted(drivers["driver_number"].dropna().astype(int).unique()) if len(drivers) else []
        for endpoint in self.endpoints:
            scope, _ = ENDPOINTS[endpoint]
            if endpoint == "drivers" or (endpoint == "intervals" and s.session_type != "Race"):
                continue
            if scope == "driver":
                for d in numbers:
                    self.runner.land(self._unit(endpoint, year, key, str(d),
                                                f"{q}&driver_number={d}", closes))
            else:
                self.runner.land(self._unit(endpoint, year, key, query=q, closes=closes))
