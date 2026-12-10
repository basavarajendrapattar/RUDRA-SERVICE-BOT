"""Injectable clocks so scheduling, retries and maintenance windows can be simulated."""
from __future__ import annotations

from datetime import datetime, timedelta

from .timeutil import UTC


class SystemClock:
    def now(self) -> datetime:
        return datetime.now(UTC)


class FakeClock:
    """Deterministic clock for tests and the scenario simulator."""

    def __init__(self, start: datetime):
        if start.tzinfo is None:
            raise ValueError("FakeClock requires an aware datetime")
        self._now = start

    def now(self) -> datetime:
        return self._now

    def set(self, dt: datetime) -> None:
        self._now = dt

    def advance(self, **kwargs) -> datetime:
        self._now = self._now + timedelta(**kwargs)
        return self._now
