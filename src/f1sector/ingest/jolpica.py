"""Jolpica extractor (https://jolpi.ca, the Ergast-compatible results API): schedules, race,
sprint and qualifying results, and lap times (from 1996).

Responses are paged at most 100 rows at a time and unauthenticated access is throttled to about
20 requests a minute in practice, so a season of lap times is about 300 requests (15 minutes)
and the full history back to 1996 takes many hours; the watermarks let it be spread over as many
runs as needed.

Session partitions use the round and session code (``05_R``, ``05_S``, ``05_Q``) to match the
FastF1 landing, since Jolpica has no session ids.
"""

from __future__ import annotations

import json
from datetime import date, timedelta

import pandas as pd

from f1sector.ingest.http import Client, RateLimiter
from f1sector.ingest.runner import Runner, Unit

SOURCE = "jolpica"
BASE_URL = "https://api.jolpi.ca/ergast/f1"
# Published: 4 a second and 500 an hour. Measured on 2026-10-26: about 110 requests pass at
# once, then roughly 20 a minute, so the minute window is the one that binds in a backfill.
LIMITS = [(2, 1.0), (20, 61.0), (500, 3610.0)]
PAGE = 100
SETTLE = timedelta(days=3)  # results are treated as final this long after the race
FIRST_LAP_TIMES = 1996

# endpoint -> (url suffix, list inside each race, session code)
RESULTS = {"results": ("results", "Results", "R"), "sprint": ("sprint", "SprintResults", "S"),
           "qualifying": ("qualifying", "QualifyingResults", "Q")}
ENDPOINTS = ("races", *RESULTS, "laps")


# Jolpica helper: a client with Jolpica's rate limits. Its 429s carry no Retry-After and the
# binding quota is hourly, so retries back off from 15 s up to 10 minutes (about 8 minutes in all).
def make_client(on_attempt=None, **kwargs) -> Client:
    kwargs = {"backoff_base": 15.0, "backoff_cap": 600.0, **kwargs}
    return Client(SOURCE, BASE_URL, RateLimiter(LIMITS), on_attempt=on_attempt, **kwargs)


# Jolpica helper: nested objects become prefixed columns (Driver.driverId -> Driver_driverId).
def flatten(d: dict, prefix: str = "") -> dict:
    out = {}
    for k, v in d.items():
        if isinstance(v, dict):
            out.update(flatten(v, f"{prefix}{k}_"))
        else:
            out[f"{prefix}{k}"] = v
    return out


# Jolpica helper: the session partition for one race row, such as 05_R.
def session_of(race: dict, code: str) -> str:
    return f"{int(race['round']):02d}_{code}"


class Jolpica:
    def __init__(self, client: Client, runner: Runner, endpoints: list[str] | None = None,
                 today: date | None = None):
        unknown = set(endpoints or []) - set(ENDPOINTS)
        if unknown:
            raise ValueError(f"unknown Jolpica endpoints: {sorted(unknown)}")
        self.client = client
        self.runner = runner
        self.endpoints = endpoints or list(ENDPOINTS)
        self.today = today or date.today()

    # Jolpica fetch: every page of one query, as the list of MRData objects.
    def _pages(self, path: str) -> list[dict]:
        pages, offset = [], 0
        while True:
            _, body = self.client.get(f"{path}.json", f"limit={PAGE}&offset={offset}")
            mr = json.loads(body)["MRData"]
            pages.append(mr)
            offset += PAGE
            if offset >= int(mr["total"]):
                return pages

    # Jolpica fetch: one row per race, or per result, across all pages.
    def _races(self, path: str) -> list[dict]:
        return [race for mr in self._pages(path) for race in mr["RaceTable"]["Races"]]

    def _final(self, race_date: date) -> bool:
        return race_date + SETTLE < self.today

    # Jolpica run: the schedule, then each results endpoint for the season and lap times per round.
    def run(self, year: int, rounds: list[int] | None = None) -> None:
        def schedule(_):
            return [flatten(r) for r in self._races(str(year))]

        if not self.runner.land(Unit(SOURCE, "races", year, schedule,
                                     closes=year < self.today.year)):
            return
        races = self.runner.bronze.read(SOURCE, "races", year)
        if races.empty:
            return
        races["date"] = pd.to_datetime(races["date"]).dt.date
        races = races[races["date"] <= self.today]
        if rounds:
            races = races[races["round"].astype(int).isin(rounds)]
        season_final = bool(len(races)) and all(self._final(d) for d in races["date"])

        for endpoint, (suffix, key, code) in RESULTS.items():
            if endpoint not in self.endpoints:
                continue

            def results(_, suffix=suffix, key=key):
                return [{"season": race["season"], "round": race["round"],
                         "raceName": race["raceName"], "date": race["date"], **flatten(res)}
                        for race in self._races(f"{year}/{suffix}") for res in race.get(key, [])]

            self.runner.land(Unit(SOURCE, endpoint, year, results, closes=season_final,
                                  partition=lambda r, code=code: (session_of(r, code), "")))

        if "laps" in self.endpoints and year >= FIRST_LAP_TIMES:
            for race in races.itertuples():
                self.runner.land(Unit(SOURCE, "laps", year, self._lap_fetcher(year, int(race.round)),
                                      session=session_of({"round": race.round}, "R"),
                                      partition=lambda r: (session_of(r, "R"), r["driverId"]),
                                      closes=self._final(race.date)))

    # Jolpica fetch: one row per driver and lap for one round.
    def _lap_fetcher(self, year: int, rnd: int):
        def fetch(_) -> list[dict]:
            return [{"season": race["season"], "round": race["round"], "lap": int(lap["number"]),
                     **timing}
                    for race in self._races(f"{year}/{rnd}/laps")
                    for lap in race["Laps"] for timing in lap["Timings"]]
        return fetch
