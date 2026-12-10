"""Replays multilingual conversation and session-expiry scenarios on a simulated clock (no sleeping)."""
from __future__ import annotations

import tempfile
from datetime import datetime
from zoneinfo import ZoneInfo

from ..clock import FakeClock
from ..config import Config
from ..pipeline import Pipeline

IST = ZoneInfo("Asia/Kolkata")
START = datetime(2026, 12, 4, 11, 0, tzinfo=IST)

SCENARIOS = {
    "chat-multilingual": [
        ("say", "a", "Hi, my name is Anil Kumar. Where is my order ORD-12345?"),
        ("say", "a", "mera refund bhi chahiye, and please send the invoice"),
        ("say", "a", "¿puede cancelar el pedido? gracias"),
        ("say", "a", "Bestellung ORD-12345 Lieferung wann kommt sie"),
        ("say", "a", "என் ஆர்டர் எங்கே?"),
        ("say", "a", "Olá, quero devolver o produto WH1000XM4 comprado em 5 de março de 2026"),
        ("say", "a", "please reply in Telugu"),
        ("say", "a", "నా ఆర్డర్ ఎక్కడ ఉంది"),
    ],
    "chat-corrections": [
        ("say", "a", "my name is Sunil and I need a refund for ORD-111 placed on 2026-11-01"),
        ("say", "a", "sorry, I meant ORD-112 not ORD-111"),
        ("say", "a", "oops, my name is Anil not Sunil"),
        ("say", "a", "galat tha, date 2026-11-03 hai"),
        ("say", "a", "ORD-112 is wrong"),
        ("say", "a", "ORD-115"),
    ],
    "chat-ambiguous": [
        ("say", "a", "status of ORD-1 and ORD-2"),
        ("say", "a", "refund please"),
        ("say", "a", "the second one"),
        ("say", "a", "and the other one?"),
        ("say", "a", "refund or exchange for ORD-2?"),
        ("say", "a", "xyzzy qwerty plugh"),
        ("say", "a", "Spanish"),
        ("say", "a", "blorp"), ("say", "a", "flurb"), ("say", "a", "zonk"),
    ],
    "chat-isolation": [
        ("say", "alice", "my name is Alice, where is my order ORD-A1?"),
        ("say", "bob", "me llamo Bruno, quiero cancelar el pedido ORD-B2"),
        ("say", "alice", "und die Rechnung bitte"),
        ("say", "bob", "y el reembolso"),
        ("say", "alice", "thanks, any news?"),
    ],
    "chat-expiry": [
        ("say", "a", "my name is Dev. Refund for ORD-77 please"),
        ("advance", {"minutes": 29, "seconds": 59}), ("say", "a", "any update?"),
        ("advance", {"minutes": 30}), ("say", "a", "hello again"),
        ("advance", {"hours": 23, "minutes": 59}), ("say", "a", "hola, estado de mi pedido"),
        ("advance", {"hours": 24, "seconds": 1}), ("say", "a", "hello"),
        ("tick",),
        ("patch", {"session_idle_minutes": 5, "restore_window_hours": 1}),
        ("say", "b", "mera order ORD-5 kahan hai"), ("advance", {"minutes": 5}), ("say", "b", "ok"),
        ("advance", {"hours": 1, "minutes": 1}), ("say", "b", "ok"),
    ],
}


def run(name: str) -> list[str]:
    cfg = Config(base_dir=tempfile.mkdtemp(prefix="chatsim-"), chat_enabled=True)
    cfg.validate()
    clock = FakeClock(START)
    p = Pipeline(cfg, clock)
    admin, bot = p.access.create_user("admin", "admin"), p.access.create_user("chat", "agent")
    out = [f"== {name}  (start {START:%a %d %b %H:%M})"]
    for st in SCENARIOS[name]:
        if st[0] == "say":
            r = p.chat.message(bot, st[1], st[2])
            s = r["session"]
            flags = (" NEW" if s["new"] else "") + (f" restored_from={s['restored_from']}" if s["restored_from"] else "")
            flags += f" expired={s['expired_previous']}" if s["expired_previous"] else ""
            out.append(f"[{clock.now():%a %H:%M:%S}] {st[1]}: {st[2]!r}")
            out.append(f"    lang={r['language']} detected={r['languages_detected']}{' MIXED' if r['mixed'] else ''} session={s['id']}{flags}")
            out.append("    intents=" + str([(i['intent'], i['order']) for i in r['intents']]) + (f" clarify={r['clarification']['type']}" if r["clarification"] else "")
                       + (" HANDOFF" if r["handoff"] else ""))
            out.append("    slots=" + str(r["slots"]))
            out.append("    bot: " + r["reply"].replace("\n", "\n         "))
        elif st[0] == "advance":
            clock.advance(**st[1])
            out.append(f"[time +{st[1]} -> {clock.now():%a %d %b %H:%M:%S}]")
        elif st[0] == "tick":
            out.append(f"[tick] {p.chat.tick()}")
        elif st[0] == "patch":
            out.append(f"[settings v{p.chat.update_settings(admin, st[1], reason='simulation')['version']}: {st[1]}]")
    out.append("sessions: " + "; ".join(f"{x['id']}:{x['customer_id']}:{x['status']}{'/' + x['end_reason'] if x['end_reason'] else ''}"
                                         f"{'(purged)' if x['purged'] else ''}" for x in p.chat.sessions(admin)))
    return out


def main(names: list[str] | None = None) -> None:
    for n in (names or list(SCENARIOS)):
        if n not in SCENARIOS:
            raise SystemExit(f"unknown scenario {n!r}; choose from {list(SCENARIOS)}")
        print("\n".join(run(n)), end="\n\n")
