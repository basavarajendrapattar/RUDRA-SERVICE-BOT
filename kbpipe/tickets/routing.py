"""Skill / availability / workload / business-hours routing. Pure: the caller supplies agents with their load."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from zoneinfo import ZoneInfo

from ..timeutil import parse_hhmm
from .calendar import BusinessCalendar
from .settings import FAMILY


@dataclass
class AgentView:
    agent_id: str
    name: str
    team: str
    skills: set
    capacity: int
    level: str
    status: str
    shift_open: str | None
    shift_close: str | None
    load: int = 0
    last_assigned_at: str | None = None


@dataclass
class RouteDecision:
    status: str                         # assigned | queued
    team: str | None = None
    agent_id: str | None = None
    reason: str = ""
    next_attempt_at: datetime | None = None
    considered: list = field(default_factory=list)


def required_skill(settings: dict, category: str) -> str:
    return settings["routing"]["category_skill"].get(category) or FAMILY.get(category, "general")


def team_calendar(settings: dict, team: str, default_tz: ZoneInfo) -> BusinessCalendar:
    t = settings["teams"][team]
    return BusinessCalendar.from_settings(settings["calendar"], default_tz, tz=t.get("timezone"), open_=t.get("open"),
                                          close=t.get("close"), extra_holidays=t.get("extra_holidays", ()))


def candidate_teams(settings: dict, category: str, forced: str | None = None) -> list[str]:
    teams = settings["teams"]
    if forced:
        order = [forced]
    else:
        skill = required_skill(settings, category)
        pref = settings["routing"]["category_team"].get(category)
        order = ([pref] if pref in teams else []) + [n for n, t in teams.items() if skill in t["skills"]]
    full: list[str] = []
    for n in order:                                           # follow each team's fallback chain
        cur, hops = n, 0
        while cur and cur in teams and hops < 10:
            if cur not in full:
                full.append(cur)
            cur, hops = teams[cur].get("fallback"), hops + 1
    return full


def _in_shift(a: AgentView, tz: ZoneInfo, now: datetime) -> bool:
    if not a.shift_open or not a.shift_close:
        return True
    t = now.astimezone(tz).time().replace(tzinfo=None)
    o, c = parse_hhmm(a.shift_open), parse_hhmm(a.shift_close)
    return (o <= t < c) if o < c else (t >= o or t < c)


def route(settings: dict, default_tz: ZoneInfo, now: datetime, category: str, priority: str,
          agents: list[AgentView], forced_team: str | None = None, exclude_agent: str | None = None) -> RouteDecision:
    skill = required_skill(settings, category)
    overflow = settings["routing"]["p1_overflow"] if priority == "P1" else 0
    cands = candidate_teams(settings, category, forced_team)
    considered, next_times = [], []
    first_reason = None
    for team in cands:
        tcfg = settings["teams"][team]
        why = None
        if not tcfg.get("available", True):
            why = "team_unavailable"
        else:
            cal = team_calendar(settings, team, default_tz)
            if not cal.is_open(now):
                # an always-on (on-call) team still takes only the priorities it is configured for out of hours
                if not (tcfg.get("always_on") and priority in tcfg.get("after_hours_priorities", ["P1"])):
                    why = "after_hours"
                    next_times.append(cal.next_open(now))
        if why is None:
            members = [a for a in agents if a.team == team and a.agent_id != exclude_agent]
            skilled = [a for a in members if skill in a.skills or "general" in a.skills and skill == "general"]
            tz = ZoneInfo(tcfg.get("timezone") or settings["calendar"].get("timezone") or str(default_tz))
            if not skilled:
                why = "no_skilled_agent"
            else:
                free = [a for a in skilled if a.status == "available" and _in_shift(a, tz, now)]
                if not free:
                    why = "agents_unavailable"
                else:
                    ok = [a for a in free if a.load < a.capacity + overflow]
                    if not ok:
                        why = "at_capacity"
                    else:
                        senior_first = settings["routing"]["prefer_senior_for_p1"] and priority == "P1"
                        ok.sort(key=lambda a: (0 if (not senior_first or a.level == "senior") else 1,
                                               a.load / max(1, a.capacity), a.last_assigned_at or "", a.agent_id))
                        a = ok[0]
                        considered.append({"team": team, "result": "assigned"})
                        pre = f"fallback from {cands[0]} ({first_reason}); " if team != cands[0] and first_reason else ""
                        return RouteDecision("assigned", team, a.agent_id,
                                             f"{pre}skill={skill}, load {a.load}/{a.capacity}", None, considered)
        considered.append({"team": team, "result": why})
        first_reason = first_reason or why
    nxt = min(next_times) if next_times else None
    return RouteDecision("queued", None, None, first_reason or "no_team_for_skill", nxt, considered)
