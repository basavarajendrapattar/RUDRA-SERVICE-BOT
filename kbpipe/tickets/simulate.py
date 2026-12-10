"""Replays the ticket evaluation scenarios on a simulated clock (no sleeping)."""
from __future__ import annotations

import tempfile
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from ..clock import FakeClock
from ..config import Config
from ..pipeline import Pipeline

SCENARIOS = ["ticket-duplicates", "ticket-unavailable-team", "ticket-after-hours", "ticket-sla-breach",
             "ticket-sla-runtime-change", "ticket-multi-issue"]
IST = ZoneInfo("Asia/Kolkata")
DOUBLE = ("I was charged twice Rs 2,499 for order ORD-48213907 and I'm furious! "
          "Call me on +91 98450 12345 or priya@example.com")
LATE = "Order ORD-99887766 has not been delivered for 3 days. My email is a.kumar@example.com"


def _env(day=2, h=11, m=0):
    cfg = Config(base_dir=tempfile.mkdtemp(prefix="ticketsim-"), tickets_enabled=True)
    cfg.validate()
    clock = FakeClock(datetime(2026, 12, day, h, m, tzinfo=IST))
    p = Pipeline(cfg, clock)
    admin = p.access.create_user("admin", "admin")
    bot = p.access.create_user("chat", "agent")
    t = p.tickets
    skills = ["billing", "delivery", "product", "account", "technical", "order", "general"]
    t.upsert_agent(admin, "asha", "Asha", "support", skills, capacity=2)
    t.upsert_agent(admin, "lena", "Lena", "leads", skills, capacity=5, level="senior")
    return p, clock, admin, bot, t


def _line(r):
    return (f"{r['ticket_id']} {r['outcome']:<9} {r['category']:<15} {r['priority']} status={r['status']} "
            f"team={r['team']} agent={r['agent']} queue={r['queue_reason']}")


def run(name: str) -> list[str]:
    if name not in SCENARIOS:
        raise ValueError(f"unknown scenario {name!r}; choose from {SCENARIOS}")
    out: list[str] = []
    day = 5 if name == "ticket-after-hours" else 4 if name == "ticket-sla-runtime-change" else 2
    h, m = (11, 0) if name != "ticket-sla-runtime-change" else (17, 30)
    p, clock, admin, bot, t = _env(day, h, m)

    def sub(text, cust="cust1", conv=None):
        return t.create_from_conversation(bot, cust, [{"role": "customer", "text": text}], conversation_id=conv)

    def show(tid, label):
        v = t.get_ticket(admin, tid)
        fr = v["sla"]["first_response"]
        out.append(f"  {label}: status={v['status']} priority={v['priority']} team={v['team']} "
                   f"first_response={fr['state']} due={fr['deadline']} escalation={v['escalation_level']}")

    if name == "ticket-duplicates":
        a = sub(DOUBLE, conv="c1")["tickets"][0]; out.append("  first report:   " + _line(a))
        b = sub(DOUBLE, conv="c2")["tickets"][0]; out.append("  same again:     " + _line(b))
        c = sub(DOUBLE, cust="cust2")["tickets"][0]; out.append("  other customer: " + _line(c))
        d = sub(DOUBLE.replace("ORD-48213907", "ORD-11223344"))["tickets"][0]; out.append("  other order:    " + _line(d))
        out.append(f"  tickets in system: {len(t.list_tickets(admin))} (repeat contacts on first: "
                   f"{t.get_ticket(admin, a['ticket_id'])['contact_count']})")
    elif name == "ticket-unavailable-team":
        t.update_settings(admin, {"teams": {"support": {"available": False}}}, "support team outage")
        a = sub(LATE)["tickets"][0]; out.append("  support down:   " + _line(a))
        t.update_settings(admin, {"teams": {"leads": {"available": False}}}, "leads out too")
        b = sub(LATE.replace("99887766", "55443322"), cust="cust2")["tickets"][0]; out.append("  all teams down: " + _line(b))
        t.update_settings(admin, {"teams": {"support": {"available": True}}}, "support restored"); p.tick()
        show(b["ticket_id"], "after recovery")
    elif name == "ticket-after-hours":
        a = sub(DOUBLE)["tickets"][0]; out.append("  Saturday 11:00: " + _line(a))
        show(a["ticket_id"], "SLA starts at opening")
        clock.set(datetime(2026, 12, 7, 9, 0, tzinfo=IST)); p.tick()
        show(a["ticket_id"], "Monday 09:00     ")
    elif name == "ticket-sla-breach":
        a = sub(DOUBLE)["tickets"][0]; out.append("  created: " + _line(a))
        for mins in (44, 1, 16):
            clock.advance(minutes=mins); p.tick()
            show(a["ticket_id"], f"+{mins} min")
    elif name == "ticket-sla-runtime-change":
        a = sub(DOUBLE)["tickets"][0]; out.append("  Friday 17:30:   " + _line(a))
        show(a["ticket_id"], "baseline")
        t.update_settings(admin, {"calendar": {"holidays": ["2026-12-07"]}}, "Monday declared a holiday")
        show(a["ticket_id"], "holiday added   ")
        t.update_settings(admin, {"sla": {"policies": {"P2": {"first_response_minutes": 20}}}}, "tighter P2 target")
        show(a["ticket_id"], "P2 FR = 20 min  ")
    elif name == "ticket-multi-issue":
        r = sub(f"{DOUBLE}. Separately I cannot log in to the app, error E-4021. "
                "My other order ORD-99887766 has not been delivered for 10 days.")
        for x in r["tickets"]:
            out.append("  " + _line(x))
        out.append("  customer message: " + r["customer_message"].replace("\n\n", " / "))
    return out


def main(names: list[str]) -> None:
    for n in names or SCENARIOS:
        print(f"\n=== scenario: {n} ===")
        for line in run(n):
            print(line)
