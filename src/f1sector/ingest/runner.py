"""Run fetch units against the bronze store, resuming from each unit's watermark.

A unit is one fetch: one endpoint for one year, session or driver. Its watermark row records
where the last fetch stopped and whether the unit is closed (its session is over, so the data
is final). A rerun skips closed units without a request, re-asks open ``append`` units only for
rows after the watermark, and retries every unit that failed. That is what makes an interrupted
backfill resumable: nothing is re-downloaded once committed.

Rows are checked against their data contract (``contracts.py``) before landing; rows that
break it go to ``meta.quarantine`` instead.
"""

from __future__ import annotations

import logging
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable

from f1sector.ingest import contracts
from f1sector.ingest.bronze import Bronze
from f1sector.ingest.http import FetchError

log = logging.getLogger(__name__)


# Ingest unit: one fetch, the partitions its rows land in, and how its watermark moves.
@dataclass
class Unit:
    source: str
    endpoint: str
    year: int
    fetch: Callable[[str | None], list[dict]]  # high water mark (append mode) -> rows
    session: str = ""
    driver: str = ""
    mode: str = "snapshot"
    watermark_field: str | None = None          # append mode: the ordered field, such as 'date'
    partition: Callable[[dict], tuple[str, str]] | None = None  # row -> (session, driver)
    closes: bool = True                         # final once fetched (the session is over)

    @property
    def key(self) -> str:
        return "/".join(str(p) for p in (self.source, self.endpoint, self.year, self.session,
                                          self.driver) if p != "")


# Ingest runner: lands units, keeps counts for the run log, and never lets one failure stop the batch.
class Runner:
    def __init__(self, bronze: Bronze, run_id: str, refresh: bool = False):
        self.bronze = bronze
        self.run_id = run_id
        self.refresh = refresh
        self.landed = self.skipped = self.failed = self.rows = self.quarantined = 0
        self.failures: list[str] = []

    def land(self, unit: Unit) -> bool:
        """Fetch and land one unit. Returns False only if it failed, so callers can skip
        units that depend on it."""
        b = self.bronze
        high_water, closed, total = b.watermark(unit.source, unit.endpoint, unit.year,
                                                unit.session, unit.driver)
        if closed and not self.refresh:
            self.skipped += 1
            return True
        since = high_water if unit.mode == "append" and not self.refresh else None
        fetched_at = datetime.now(timezone.utc)
        try:
            rows = unit.fetch(since)
        except FetchError as exc:
            log.error("%s failed: %s", unit.key, exc)
            self.failed += 1
            self.failures.append(unit.key)
            return False

        good, bad = contracts.split(unit.source, unit.endpoint, rows)
        if bad:
            log.warning("%s: %d of %d rows break the contract and are quarantined (first: %s)",
                        unit.key, len(bad), len(rows), bad[0][1])
            b.quarantine(unit.source, unit.endpoint, unit.year, unit.session, unit.driver, bad,
                         self.run_id)
            self.quarantined += len(bad)
        groups: dict[tuple[str, str], list[dict]] = defaultdict(list)
        for r in good:
            groups[unit.partition(r) if unit.partition else (unit.session, unit.driver)].append(r)
        files = []
        for (session, driver), part in sorted(groups.items()):
            f = b.write(unit.source, unit.endpoint, unit.year, str(session), str(driver), part,
                        unit.mode, fetched_at)
            if f:
                files.append(f)
        # The watermark moves past quarantined rows too: refetching them would only fail again.
        marks = [r[unit.watermark_field] for r in rows
                 if unit.watermark_field and isinstance(r.get(unit.watermark_field), str)]
        if unit.mode == "append" and marks:
            high_water = max(marks)
        total = total + len(rows) if unit.mode == "append" and since else len(rows)
        b.commit(files, unit.source, unit.endpoint, unit.year, unit.session, unit.driver,
                 high_water, unit.closes, total, self.run_id)
        self.landed += 1
        self.rows += sum(f.rows for f in files)
        log.info("%s: %d rows fetched, %d new files", unit.key, len(rows), len(files))
        return True

    def finish(self, status: str | None = None) -> None:
        status = status or ("partial" if self.failed else "ok")
        self.bronze.finish_run(self.run_id, self.landed, self.skipped, self.failed, self.rows, status)
