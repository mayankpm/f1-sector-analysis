"""HTTP for the extractors: rate limiting, retry with exponential backoff, a log of every attempt.

Each source has published limits (OpenF1: 3 requests a second and 30 a minute; Jolpica:
4 a second and 500 an hour). The limiter keeps under every window and slows down further
after each 429, and anything that still comes back as 429 or a 5xx is retried after a growing
delay, or after ``Retry-After`` when the server sends one.
"""

from __future__ import annotations

import logging
import random
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable

import requests

log = logging.getLogger(__name__)

RETRY_STATUSES = {429, 500, 502, 503, 504}


# Ingest error: a request that still failed after every retry, or failed in a way retrying can't fix.
class FetchError(RuntimeError):
    pass


# Ingest record: one HTTP attempt, kept in the bronze metadata so failures can be audited.
@dataclass
class Attempt:
    source: str
    url: str
    attempt: int
    status: int | None
    elapsed_ms: float
    bytes: int
    error: str
    requested_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))


# Ingest helper: blocks until one more call fits inside every (limit, window) pair.
class RateLimiter:
    """At most ``limit`` calls in any ``window`` seconds, for each pair in ``limits``.

    Adaptive on top of that: every 429 doubles a minimum gap between calls (``throttled``),
    and every run of ``RELAX_AFTER`` successes halves it again (``succeeded``), so a server
    that enforces less than it publishes is met at the rate it actually allows.
    """

    RELAX_AFTER = 20
    MIN_GAP = 0.5
    MAX_GAP = 30.0

    def __init__(self, limits: list[tuple[int, float]], clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep):
        self.limits = limits
        self.clock = clock
        self.sleep = sleep
        self.calls: deque[float] = deque()
        self.longest = max(w for _, w in limits)
        self.gap = 0.0
        self.streak = 0

    def wait(self) -> None:
        while True:
            now = self.clock()
            while self.calls and self.calls[0] <= now - self.longest:
                self.calls.popleft()
            delay = self.calls[-1] + self.gap - now if self.calls and self.gap else 0.0
            for limit, window in self.limits:
                recent = [t for t in self.calls if t > now - window]
                if len(recent) >= limit:
                    delay = max(delay, recent[-limit] + window - now)
            if delay <= 0:
                self.calls.append(now)
                return
            self.sleep(delay)

    def throttled(self) -> None:
        self.gap = min(self.MAX_GAP, max(self.gap * 2, self.MIN_GAP))
        self.streak = 0

    def succeeded(self) -> None:
        self.streak += 1
        if self.gap and self.streak >= self.RELAX_AFTER:
            self.gap = 0.0 if self.gap / 2 < self.MIN_GAP else self.gap / 2
            self.streak = 0


# Ingest client: GET with rate limiting, retries on throttling and server errors, and a log of every attempt.
class Client:
    """``get`` returns ``(status, body)``. Statuses in ``empty_statuses`` (OpenF1 answers 404
    when a filter matches nothing) come back as a normal result, not an error."""

    def __init__(self, source: str, base_url: str, limiter: RateLimiter, *,
                 session: requests.Session | None = None, max_attempts: int = 6,
                 backoff_base: float = 1.0, backoff_cap: float = 120.0, timeout: float = 120.0,
                 empty_statuses: frozenset[int] = frozenset(),
                 on_attempt: Callable[[Attempt], None] | None = None,
                 sleep: Callable[[float], None] = time.sleep,
                 jitter: Callable[[], float] = random.random):
        self.source = source
        self.base_url = base_url.rstrip("/")
        self.limiter = limiter
        self.session = session or requests.Session()
        self.max_attempts = max_attempts
        self.backoff_base = backoff_base
        self.backoff_cap = backoff_cap
        self.timeout = timeout
        self.empty_statuses = empty_statuses
        self.on_attempt = on_attempt or (lambda a: None)
        self.sleep = sleep
        self.jitter = jitter

    # Backoff: base * 2^(attempt - 1), capped, scaled into its upper half by jitter.
    def backoff(self, attempt: int) -> float:
        delay = min(self.backoff_cap, self.backoff_base * 2 ** (attempt - 1))
        return delay * (0.5 + 0.5 * self.jitter())

    def get(self, path: str, query: str = "") -> tuple[int, bytes]:
        """``query`` is passed through as written, since OpenF1 filters such as ``date>`` are
        not ``key=value`` pairs."""
        url = f"{self.base_url}/{path.lstrip('/')}" + (f"?{query}" if query else "")
        for attempt in range(1, self.max_attempts + 1):
            self.limiter.wait()
            start = time.perf_counter()
            status, body, error, retry_after = None, b"", "", None
            try:
                resp = self.session.get(url, timeout=self.timeout)
                status, body = resp.status_code, resp.content
                retry_after = resp.headers.get("Retry-After")
                if status >= 400 and status not in self.empty_statuses:
                    error = f"HTTP {status}: {body[:200].decode('utf-8', 'replace')}"
            except requests.RequestException as exc:
                error = f"{type(exc).__name__}: {exc}"
            self.on_attempt(Attempt(self.source, url, attempt, status,
                                    (time.perf_counter() - start) * 1000, len(body), error))
            if not error:
                self.limiter.succeeded()
                return status, body
            if status == 429:
                self.limiter.throttled()
            if status is not None and status not in RETRY_STATUSES:
                raise FetchError(f"{url}: {error}")
            if attempt == self.max_attempts:
                break
            delay = self.backoff(attempt)
            if retry_after and retry_after.strip().isdigit():
                delay = max(delay, float(retry_after))
            log.warning("%s attempt %d failed (%s); retrying in %.1fs", url, attempt, error, delay)
            self.sleep(delay)
        raise FetchError(f"{url}: gave up after {self.max_attempts} attempts: {error}")
