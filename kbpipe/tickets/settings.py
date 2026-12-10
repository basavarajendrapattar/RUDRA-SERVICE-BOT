"""Live, versioned ticket settings.

Everything an operator may need to change while the system is running (SLA targets, warning ratio, holidays,
business hours, team availability, mandatory fields, priority thresholds) lives in ONE JSON document that is
versioned in the database. `TicketService.update_settings` validates a patch, stores it as a new version and
re-evaluates open tickets immediately. The Config file only seeds version 1."""
from __future__ import annotations

import copy
from datetime import date

from ..timeutil import parse_hhmm

DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
PRIORITIES = ["P1", "P2", "P3", "P4"]
CLOCKS = ("business_hours", "working_days")
FIELD_NAMES = {"contact", "issue", "order_id", "product", "evidence", "amount", "error_code", "date", "invoice_no"}
AGENT_STATUSES = ("available", "busy", "away", "offline")

FAMILY = {
    "unauthorized_charge": "billing", "double_charge": "billing", "payment_failure": "billing",
    "refund": "billing", "invoice_request": "billing",
    "delivery_delay": "delivery", "lost_package": "delivery",
    "damaged_item": "product", "wrong_item": "product", "product_defect": "product", "return_exchange": "product",
    "account_access": "account", "technical_error": "technical", "cancellation": "order", "general": "general",
}
_ALL_SKILLS = ["billing", "delivery", "product", "account", "technical", "order", "general"]

DEFAULTS: dict = {
    "calendar": {
        "timezone": None,                       # None -> Config.timezone
        "open": "09:00", "close": "18:00",      # open == close means the whole day
        "weekend_days": ["sat", "sun"],
        "holidays": [],                         # "2026-12-25" or {"date": "2026-12-25", "name": "Christmas"}
        "special_days": {},                     # {"2026-12-24": {"open": "09:00", "close": "13:00"}}
    },
    "sla": {
        "warning_ratio": 0.75,
        "policies": {
            "P1": {"first_response_minutes": 15, "resolution_minutes": 240, "clock": "working_days"},
            "P2": {"first_response_minutes": 60, "resolution_minutes": 480, "clock": "business_hours"},
            "P3": {"first_response_minutes": 240, "resolution_minutes": 1440, "clock": "business_hours"},
            "P4": {"first_response_minutes": 480, "resolution_minutes": 2880, "clock": "business_hours"},
        },
        # after a breach: level 1 at once, level 2 after 4 more (clock) hours, ...
        "escalation_chain": [
            {"after_breach_minutes": 0, "team": "leads", "notify": ["support-leads"]},
            {"after_breach_minutes": 240, "team": None, "notify": ["support-managers"]},
        ],
        "max_priority_raise": 2,
    },
    "priority": {
        "weights": {"severity": 40, "sentiment": 15, "waiting": 15, "impact": 20, "sla": 10},
        "thresholds": {"P1": 65, "P2": 42, "P3": 22},
        "severity_points": {"S1": 1.0, "S2": 0.75, "S3": 0.45, "S4": 0.15},
        "severity_floor": {"S1": "P1"},
        "waiting_cap_hours": 24,
        "amount_tiers": [[500, 0.25], [5000, 0.6], [25000, 1.0]],     # (amount, share of the amount component)
        "tier_points": {"vip": 1.0, "enterprise": 1.0, "premium": 0.5},
    },
    "mandatory": {
        "always": ["contact", "issue"],
        "by_category": {
            "refund": ["order_id"], "double_charge": ["order_id", "amount"], "payment_failure": ["amount"],
            "unauthorized_charge": ["amount"], "delivery_delay": ["order_id"], "lost_package": ["order_id"],
            "damaged_item": ["order_id", "product", "evidence"], "wrong_item": ["order_id", "product", "evidence"],
            "product_defect": ["order_id", "product"], "return_exchange": ["order_id"],
            "technical_error": ["error_code|evidence"], "cancellation": ["order_id"],
        },
        "block_routing_until_complete": True,
        "critical_bypass": True,               # S1 issues are routed even if information is missing
    },
    "info_requests": {"reminder_after_minutes": 480, "max_reminders": 2, "timeout_minutes": 1440},
    "teams": {
        "support": {"skills": list(_ALL_SKILLS), "available": True, "fallback": "leads"},
        "leads": {"skills": list(_ALL_SKILLS), "available": True, "fallback": None},
    },
    "routing": {"category_skill": {}, "category_team": {}, "p1_overflow": 1, "prefer_senior_for_p1": True},
    "duplicates": {"similarity": 0.6, "reopen_window_hours": 72, "incident_threshold": 3,
                   "incident_window_minutes": 120},
}


def deep_merge(base: dict, patch: dict) -> dict:
    """dicts merge recursively, everything else replaces, a None value deletes the key."""
    out = copy.deepcopy(base)
    for k, v in (patch or {}).items():
        if v is None:
            out.pop(k, None)
        elif isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def parse_date(s) -> date:
    return date.fromisoformat(str(s))


def holiday_dates(cal: dict) -> set[date]:
    out = set()
    for h in cal.get("holidays", []):
        out.add(parse_date(h["date"] if isinstance(h, dict) else h))
    return out


def validate(s: dict) -> list[str]:
    errs: list[str] = []

    def bad(msg):
        errs.append(msg)

    cal = s.get("calendar", {})
    try:
        o, c = parse_hhmm(cal["open"]), parse_hhmm(cal["close"])
        if o > c:
            bad("calendar: open must not be after close (use open == close for 24h days)")
    except Exception as exc:  # noqa: BLE001
        bad(f"calendar open/close: {exc}")
    wk = cal.get("weekend_days", [])
    if not isinstance(wk, list) or any(d not in DAYS for d in wk):
        bad(f"calendar.weekend_days must be a list drawn from {DAYS}")
    elif len(set(wk)) >= 7:
        bad("calendar: at least one working day is required")
    try:
        holiday_dates(cal)
    except Exception as exc:  # noqa: BLE001
        bad(f"calendar.holidays: {exc}")
    for d, hrs in (cal.get("special_days") or {}).items():
        try:
            parse_date(d)
            if parse_hhmm(hrs["open"]) >= parse_hhmm(hrs["close"]):
                bad(f"calendar.special_days[{d}]: open must be before close")
        except Exception as exc:  # noqa: BLE001
            bad(f"calendar.special_days[{d}]: {exc}")
    if cal.get("timezone"):
        from zoneinfo import ZoneInfo
        try:
            ZoneInfo(cal["timezone"])
        except Exception:  # noqa: BLE001
            bad(f"calendar.timezone {cal['timezone']!r} is not a valid zone")

    sla = s.get("sla", {})
    r = sla.get("warning_ratio")
    if not isinstance(r, (int, float)) or not 0 < r < 1:
        bad("sla.warning_ratio must be between 0 and 1 (exclusive)")
    pol = sla.get("policies", {})
    for p in PRIORITIES:
        pp = pol.get(p)
        if not pp:
            bad(f"sla.policies.{p} is required")
            continue
        for k in ("first_response_minutes", "resolution_minutes"):
            if not isinstance(pp.get(k), (int, float)) or pp[k] <= 0:
                bad(f"sla.policies.{p}.{k} must be a positive number")
        if pp.get("clock") not in CLOCKS:
            bad(f"sla.policies.{p}.clock must be one of {CLOCKS}")
        if (isinstance(pp.get("first_response_minutes"), (int, float))
                and isinstance(pp.get("resolution_minutes"), (int, float))
                and pp["first_response_minutes"] > pp["resolution_minutes"]):
            bad(f"sla.policies.{p}: first response cannot be later than resolution")
    chain = sla.get("escalation_chain", [])
    mins = [c.get("after_breach_minutes") for c in chain]
    if any(not isinstance(m, (int, float)) or m < 0 for m in mins) or mins != sorted(mins):
        bad("sla.escalation_chain: after_breach_minutes must be non-negative and ascending")
    teams = s.get("teams", {})
    for step in chain:
        if step.get("team") and step["team"] not in teams:
            bad(f"sla.escalation_chain references unknown team {step['team']!r}")

    pr = s.get("priority", {})
    th = pr.get("thresholds", {})
    try:
        if not th["P1"] > th["P2"] > th["P3"] > 0:
            bad("priority.thresholds must satisfy P1 > P2 > P3 > 0")
    except KeyError:
        bad("priority.thresholds needs P1, P2 and P3")
    w = pr.get("weights", {})
    if set(w) != {"severity", "sentiment", "waiting", "impact", "sla"} or any(
            not isinstance(v, (int, float)) or v < 0 for v in w.values()) or sum(w.values()) <= 0:
        bad("priority.weights needs non-negative severity, sentiment, waiting, impact, sla")

    m = s.get("mandatory", {})
    for fl in list(m.get("always", [])) + [f for v in m.get("by_category", {}).values() for f in v]:
        for part in str(fl).split("|"):
            if part not in FIELD_NAMES:
                bad(f"mandatory: unknown field {part!r} (allowed: {sorted(FIELD_NAMES)})")

    for name, t in teams.items():
        if not isinstance(t.get("skills"), list) or not t["skills"]:
            bad(f"teams.{name}.skills must be a non-empty list")
        if t.get("fallback") and t["fallback"] not in teams:
            bad(f"teams.{name}.fallback references unknown team {t['fallback']!r}")
        for k in ("open", "close"):
            if t.get(k):
                try:
                    parse_hhmm(t[k])
                except ValueError as exc:
                    bad(f"teams.{name}.{k}: {exc}")
    if not teams:
        bad("at least one team is required")
    d = s.get("duplicates", {})
    if not 0 < d.get("similarity", 0) <= 1:
        bad("duplicates.similarity must be in (0, 1]")
    return errs
