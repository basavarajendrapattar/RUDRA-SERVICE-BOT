"""Live escalation settings. Stored in the database (versioned) so business hours, holidays and thresholds can change
at runtime; `Config.sentiment_settings` only seeds the first version."""
from __future__ import annotations

import copy

from ..tickets.settings import DAYS
from ..timeutil import parse_hhmm

DEFAULTS: dict = {
    "calendar": {
        "timezone": None,                       # None -> Config.timezone
        "open": "09:00", "close": "18:00",      # open == close means a 24h day
        "weekend_days": ["sat", "sun"],
        "holidays": [],                         # "2026-12-25" or {"date": ..., "name": ...}
        "special_days": {},                     # {"2026-12-24": {"open": "09:00", "close": "13:00"}}
    },
    "negative_unresolved_minutes": 15,          # a negative conversation older than this (strictly) escalates
    "repeated_negative_count": 3,               # this many negative customer messages ...
    "repeated_window": 5,                       # ... among the last N
    "repeated_frustration_count": 2,            # consecutive frustrated messages
    "high_risk": ["account_compromise", "duplicate_payment", "legal_threat", "unauthorized_charge", "data_breach"],
    "min_risk_confidence": 0.6,
    "escalate_urgent_complaints_in_hours": True,
    "after_hours_normal": "schedule",           # schedule | ignore
    "history_limit": 50,                        # customer messages kept in context
    "summary_messages": 4,
    "summary_chars": 180,
    "tone": {"enabled": True},
}


def build(overrides: dict | None = None, base: dict | None = None) -> dict:
    s = copy.deepcopy(base if base is not None else DEFAULTS)
    _merge(s, overrides or {}, "")
    validate(s)
    return s


def _merge(dst: dict, patch: dict, path: str) -> None:
    for k, v in patch.items():
        if k not in dst:
            raise ValueError(f"unknown sentiment setting {path}{k!r}")
        if isinstance(dst[k], dict) and isinstance(v, dict) and k not in ("special_days",):
            _merge(dst[k], v, f"{path}{k}.")
        else:
            dst[k] = copy.deepcopy(v)


def validate(s: dict) -> None:
    cal = s["calendar"]
    try:
        if parse_hhmm(cal["open"]) > parse_hhmm(cal["close"]):
            raise ValueError("calendar open must not be after close (use open == close for 24h days)")
    except ValueError as exc:
        raise ValueError(f"calendar: {exc}") from exc
    if not set(cal["weekend_days"]) <= set(DAYS) or len(set(cal["weekend_days"])) >= 7:
        raise ValueError("calendar.weekend_days must be drawn from mon..sun and leave one working day")
    if s["negative_unresolved_minutes"] <= 0:
        raise ValueError("negative_unresolved_minutes must be positive")
    for k in ("repeated_negative_count", "repeated_window", "repeated_frustration_count", "history_limit"):
        if int(s[k]) < 1:
            raise ValueError(f"{k} must be at least 1")
    if s["repeated_negative_count"] > s["repeated_window"]:
        raise ValueError("repeated_negative_count cannot exceed repeated_window")
    if s["after_hours_normal"] not in ("schedule", "ignore"):
        raise ValueError("after_hours_normal must be 'schedule' or 'ignore'")
    from .lexicon import RISKS
    bad = [r for r in s["high_risk"] if r not in RISKS]
    if bad:
        raise ValueError(f"unknown high_risk entries: {bad}")
    if not 0 < s["min_risk_confidence"] <= 1:
        raise ValueError("min_risk_confidence must be in (0, 1]")
    from ..tickets.calendar import BusinessCalendar
    from zoneinfo import ZoneInfo
    BusinessCalendar.from_settings(cal, ZoneInfo(cal.get("timezone") or "UTC"))
