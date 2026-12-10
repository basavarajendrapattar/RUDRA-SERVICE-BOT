"""SLA maths. Everything is derived from (anchor, pauses, policy, calendar, now), never from counters, so a
runtime change of any SLA condition (targets, holidays, hours, warning ratio) is reflected immediately."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from ..timeutil import parse_ts, ts

TARGETS = ("first_response", "resolution")


@dataclass
class SlaStatus:
    target: str
    allowed: float                 # counted minutes
    elapsed: float                 # counted minutes, excluding pauses
    deadline: datetime | None      # None while paused
    warn_at: datetime | None
    state: str                     # ok | warning | breached | paused | met | met_late
    clock: str

    @property
    def pct(self) -> float:
        return round(100 * self.elapsed / self.allowed, 1) if self.allowed else 0.0

    def to_dict(self) -> dict:
        return {"target": self.target, "allowed_minutes": self.allowed, "elapsed_minutes": round(self.elapsed, 1),
                "percent_consumed": self.pct, "state": self.state, "clock": self.clock,
                "deadline": ts(self.deadline) if self.deadline else None,
                "warn_at": ts(self.warn_at) if self.warn_at else None}


def paused_minutes(cal, pauses: list, now: datetime, clock: str) -> float:
    total = 0.0
    for start, end in pauses:
        total += cal.minutes_between(parse_ts(start), parse_ts(end) if end else now, clock)
    return total


def evaluate(settings: dict, cal, anchor: datetime, now: datetime, tier: str, target: str, pauses: list,
             met_at: datetime | None = None) -> SlaStatus:
    pol = settings["sla"]["policies"][tier]
    clock = pol["clock"]
    allowed = float(pol[f"{target}_minutes"])
    ratio = float(settings["sla"]["warning_ratio"])
    paused_now = bool(pauses and pauses[-1][1] is None)
    if met_at is not None:                                # clock stopped when the target was met
        paused = paused_minutes(cal, [p for p in pauses if p[1] and parse_ts(p[1]) <= met_at], met_at, clock)
        elapsed = max(0.0, cal.minutes_between(anchor, met_at, clock) - paused)
        return SlaStatus(target, allowed, elapsed, None, None, "met" if elapsed <= allowed else "met_late", clock)
    paused = paused_minutes(cal, pauses, now, clock)
    elapsed = max(0.0, cal.minutes_between(anchor, now, clock) - paused)
    deadline = None if paused_now else cal.add_minutes(anchor, allowed + paused, clock)
    warn_at = None if paused_now else cal.add_minutes(anchor, allowed * ratio + paused, clock)
    if paused_now:
        state = "paused"
    elif elapsed > allowed + 1e-9:
        state = "breached"
    elif elapsed + 1e-9 >= allowed * ratio:
        state = "warning"
    else:
        state = "ok"
    return SlaStatus(target, allowed, elapsed, deadline, warn_at, state, clock)
