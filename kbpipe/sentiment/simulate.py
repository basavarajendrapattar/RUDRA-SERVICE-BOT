"""Replays the sentiment / escalation evaluation scenarios on a simulated clock (no sleeping)."""
from __future__ import annotations

import tempfile
from datetime import datetime
from zoneinfo import ZoneInfo

from ..clock import FakeClock
from ..config import Config
from ..pipeline import Pipeline

IST = ZoneInfo("Asia/Kolkata")


def _t(day, h, m=0):
    return datetime(2026, 12, day, h, m, tzinfo=IST)          # 4 Dec 2026 = Friday


SCENARIOS = {
    "sent-sarcasm": (_t(4, 11), [("say", "a", "Great, another delay. Thanks a lot."), ("say", "a", "Oh perfect, still nothing."),
                                 ("say", "a", "Wow, so helpful as always."), ("say", "b", "Thank you so much, very helpful!")]),
    "sent-calm-risk": (_t(4, 11), [("say", "a", "Good morning. I noticed a login from another country that I did not make. Could you please check?"),
                                   ("say", "b", "Hello, my card was charged twice for order ORD-1234. Please look into it."),
                                   ("say", "c", "I will have to speak to my lawyer if this is not resolved.")]),
    "sent-after-hours": (_t(4, 20), [("say", "urgent", "This is unacceptable, my payment failed and I need it fixed URGENTLY"),
                                     ("say", "normal", "My parcel arrived damaged and I am unhappy"),
                                     ("say", "calm", "Hello. I noticed a login from another country that I did not make."),
                                     ("say", "info", "Where is my order ORD-1?"), ("set", _t(7, 9, 0)), ("tick",)]),
    "sent-repeated": (_t(4, 11), [("say", "a", "My order is late"), ("say", "a", "Still no update, this is bad"),
                                  ("say", "a", "Terrible. Nobody helps me.")]),
    "sent-unresolved-15min": (_t(4, 11), [("say", "a", "My order arrived broken and I am unhappy"), ("advance", 14), ("tick",),
                                          ("advance", 2), ("tick",), ("say", "b", "This is awful"), ("advance", 5),
                                          ("say", "b", "Oh wait, it works now, thanks so much!"), ("advance", 30), ("tick",)]),
    "sent-time-change": (_t(4, 17, 55), [("say", "a", "My parcel arrived damaged and I am unhappy"), ("advance", 10),
                                         ("say", "b", "My parcel arrived damaged and I am unhappy"),
                                         ("patch", {"calendar": {"holidays": ["2026-12-07"]}}),
                                         ("say", "c", "My parcel arrived damaged and I am unhappy"),
                                         ("patch", {"negative_unresolved_minutes": 60}), ("advance", 30), ("tick",)]),
    "sent-multilingual": (_t(4, 11), [("say", "hi", "Mera paisa do baar kat gaya, bahut bakwas service!"),
                                      ("say", "es", "Esto es una vergüenza, el servicio es pésimo"),
                                      ("say", "fr", "Le service est nul et je suis très déçu"),
                                      ("say", "de", "Das ist schlecht, ich bin sehr enttäuscht"),
                                      ("say", "dv", "मेरा अकाउंट हैक हो गया है")]),
}


def run(name: str) -> list[str]:
    start, steps = SCENARIOS[name]
    cfg = Config(base_dir=tempfile.mkdtemp(prefix="sentsim-"), sentiment_enabled=True)
    cfg.validate()
    clock = FakeClock(start)
    p = Pipeline(cfg, clock)
    admin, bot = p.access.create_user("admin", "admin"), p.access.create_user("chat", "agent")
    s = p.sentiment
    out = [f"== {name}  (start {start:%a %d %b %H:%M})"]
    for st in steps:
        if st[0] == "say":
            r = s.handle_message(bot, st[1], f"cust-{st[1]}", st[2], base_reply="Here is the policy information.")
            a, e = r["analysis"], r["escalation"]
            out.append(f"[{clock.now():%a %H:%M}] {st[1]}: {st[2]!r}")
            out.append(f"    -> {a['primary']} (conf {a['confidence']}, lang {a['text_language']}, risks {a['risks'] or '-'}); "
                       f"conversation {r['conversation']['mood']} streak {r['conversation']['negative_streak']}; tone {r['tone']['style']}")
            out.append("    -> " + (f"{e['kind']} #{e['id']} queue={e['queue']} status={e['status']}"
                                    + (f" scheduled_for={e['scheduled_for']}" if e["scheduled_for"] else "")
                                    + f" condition={e['condition']} | reason: {e['reason']}" if e else "no escalation"))
        elif st[0] == "advance":
            clock.advance(minutes=st[1])
            out.append(f"[time +{st[1]} min -> {clock.now():%a %H:%M}]")
        elif st[0] == "set":
            clock.set(st[1])
            out.append(f"[time set -> {clock.now():%a %d %b %H:%M}]")
        elif st[0] == "tick":
            acts = s.tick()
            out.append(f"[tick] {acts and [(a['action'], a.get('escalation')) for a in acts] or 'nothing due'}")
        elif st[0] == "patch":
            v = s.update_settings(admin, st[1], reason="simulation")["version"]
            out.append(f"[settings v{v}: {st[1]}]")
    out.append("queues: " + "; ".join(f"#{e['id']} {e['conversation_id']} {e['queue']}/{e['status']} [{e['condition']}]"
                                      for e in s.escalations(admin)) or "queues: empty")
    return out


def main(names: list[str] | None = None) -> None:
    for n in (names or list(SCENARIOS)):
        if n not in SCENARIOS:
            raise SystemExit(f"unknown scenario {n!r}; choose from {list(SCENARIOS)}")
        print("\n".join(run(n)), end="\n\n")
