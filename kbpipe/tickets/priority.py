"""Explainable priority: severity + sentiment + waiting time + customer impact + SLA pressure.

Two scores are kept on purpose:
  * intrinsic  = severity + sentiment + impact      -> decides the SLA *tier* (which targets apply)
  * final      = intrinsic + waiting + SLA pressure -> the queue priority shown to agents
Waiting time and SLA pressure must not feed back into the SLA tier, otherwise a ticket would get stricter
deadlines merely for ageing and breach itself."""
from __future__ import annotations

from dataclasses import dataclass, field

LEVELS = ["P1", "P2", "P3", "P4"]


@dataclass
class PriorityInput:
    severity: str                      # S1..S4
    sentiment: float                   # -1 (furious) .. +1 (happy)
    sentiment_flags: list = field(default_factory=list)
    waiting_minutes: float = 0.0       # real elapsed time since the customer first asked
    amount: float = 0.0
    affected_customers: int = 1        # distinct customers in the same incident group
    contact_count: int = 1             # how often the customer has chased this issue
    customer_tier: str | None = None
    sla_worst_state: str = "ok"        # ok | warning | breached
    escalation_level: int = 0
    override: str | None = None


def level_for(score: float, th: dict) -> str:
    return "P1" if score >= th["P1"] else "P2" if score >= th["P2"] else "P3" if score >= th["P3"] else "P4"


def _amount_share(amount: float, tiers: list) -> float:
    share = 0.0
    for limit, s in tiers:
        if amount >= limit:
            share = s
    return share


def compute(inp: PriorityInput, settings: dict) -> dict:
    pr = settings["priority"]
    w = pr["weights"]
    # --- severity
    sev = w["severity"] * pr["severity_points"].get(inp.severity, 0.15)
    # --- sentiment: only negative sentiment adds urgency; legal/churn threats count as strongly negative
    neg = max(0.0, -inp.sentiment)
    if any(f in inp.sentiment_flags for f in ("legal_threat", "chargeback_threat")):
        neg = max(neg, 0.85)
    elif any(f in inp.sentiment_flags for f in ("churn_threat", "public_complaint", "asks_for_manager")):
        neg = max(neg, 0.6)
    sent = w["sentiment"] * min(1.0, neg)
    # --- impact: money at stake, number of customers affected, repeat contacts, customer tier
    parts = {
        "amount": 0.4 * _amount_share(inp.amount, pr["amount_tiers"]),
        "affected": 0.3 * min(1.0, max(0, inp.affected_customers - 1) / 3),
        "repeat": 0.15 * min(1.0, max(0, inp.contact_count - 1) / 2),
        "tier": 0.15 * pr["tier_points"].get((inp.customer_tier or "").lower(), 0.0),
    }
    impact = w["impact"] * sum(parts.values())
    # --- waiting (real elapsed time: what the customer experiences)
    waiting = w["waiting"] * min(1.0, (inp.waiting_minutes / 60) / pr["waiting_cap_hours"])
    # --- SLA pressure
    sla = w["sla"] * {"ok": 0.0, "warning": 0.5, "breached": 1.0}.get(inp.sla_worst_state, 0.0)

    intrinsic = sev + sent + impact
    intrinsic_pct = 100 * intrinsic / (w["severity"] + w["sentiment"] + w["impact"])
    final = sev + sent + impact + waiting + sla
    final_pct = 100 * final / sum(w.values())
    th = pr["thresholds"]
    tier = level_for(intrinsic_pct, th)
    base_level = level_for(final_pct, th)
    if LEVELS.index(tier) < LEVELS.index(base_level):      # waiting/SLA pressure may only add urgency
        base_level = tier
    floor = pr["severity_floor"].get(inp.severity)
    reasons = []
    if floor and LEVELS.index(floor) < LEVELS.index(base_level):
        base_level = floor
        reasons.append(f"severity {inp.severity} forces at least {floor}")
    if floor and LEVELS.index(floor) < LEVELS.index(tier):
        tier = floor
    raise_by = min(inp.escalation_level, settings["sla"].get("max_priority_raise", 2))
    level = LEVELS[max(0, LEVELS.index(base_level) - raise_by)]
    if raise_by:
        reasons.append(f"raised {raise_by} step(s) after SLA escalation")
    if inp.override:
        level, tier = inp.override, inp.override
        reasons.append(f"manual override to {inp.override}")
    comps = {"severity": round(sev, 1), "sentiment": round(sent, 1), "waiting": round(waiting, 1),
             "impact": round(impact, 1), "sla": round(sla, 1)}
    top = sorted(((k, v) for k, v in comps.items() if v > 0), key=lambda kv: -kv[1])[:3]
    reasons = [f"{k} {v}" for k, v in top] + reasons
    return {"priority": level, "sla_tier": tier, "score": round(final_pct, 1), "intrinsic_score": round(intrinsic_pct, 1),
            "components": comps, "impact_parts": {k: round(v, 3) for k, v in parts.items()}, "reasons": reasons}
