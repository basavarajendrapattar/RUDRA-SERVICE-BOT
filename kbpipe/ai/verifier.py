"""Response verification: every reply is checked against what the tools actually returned before the customer sees it.
This is the guard behind the rule that the AI never invents order statuses, refund approvals, payment confirmations or delivery information."""
from __future__ import annotations

import json
import re

ORDER_RE = re.compile(r"\b(?:ORD|ODR)[-_ ]?[A-Z0-9]*\d[A-Z0-9]*\b", re.I)
MONEY_RE = re.compile(r"(?:₹|Rs\.?|INR|\$|USD|€|EUR|£|GBP)\s?(\d[\d,]*(?:\.\d+)?)", re.I)
EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
SECRET_RE = re.compile(r"\b(?:sk-[A-Za-z0-9_-]{10,}|(?:st|ct)_[A-Za-z0-9_-]{20,})\b")


def _norm(n: str) -> str:
    return re.sub(r"[-_ ]", "", n).upper()


def _flatten(o, out):
    if isinstance(o, dict):
        for k, v in o.items():
            if k.endswith("_cents") and isinstance(v, (int, float)):
                out.append(f"{v / 100:.2f}")
            _flatten(v, out)
    elif isinstance(o, list):
        for v in o:
            _flatten(v, out)
    elif o is not None:
        out.append(str(o))


def _amounts(text: str) -> set:
    vals = set()
    for m in MONEY_RE.finditer(text):
        try:
            vals.add(round(float(m.group(1).replace(",", "")), 2))
        except ValueError:
            pass
    return vals


def _any(results, tool_prefix, pred) -> bool:
    for r in results:
        if r["tool"].startswith(tool_prefix) and isinstance(r["result"], dict) and pred(r["result"]):
            return True
    return False


def _statuses(results) -> set:
    return {r["result"].get("status") for r in results if isinstance(r["result"], dict) and r["tool"] == "lookup_order"}


def _payment(results) -> set:
    return {r["result"].get("payment_status") for r in results if isinstance(r["result"], dict) and r["tool"] == "lookup_order"}


def _action(results, kind, status) -> bool:
    return any(r["tool"] == "execute_confirmed_action" and r["result"].get("kind") == kind and r["result"].get("status") == status for r in results)


CLAIMS = [
    ("refund approved/issued", re.compile(r"\brefund\b[^.]{0,40}\b(?:has been|is|was|have been)\s+(?:approved|processed|issued|completed|initiated)\b|"
                                          r"\bi(?:'ve| have)\s+(?:approved|processed|issued)\s+(?:your|the)\s+refund", re.I),
     lambda R, T: _action(R, "refund", "approved")),
    ("return approved", re.compile(r"\breturn\b[^.]{0,40}\b(?:has been|is|was)\s+(?:approved|accepted|confirmed)\b", re.I),
     lambda R, T: _action(R, "return", "approved")),
    ("order cancelled", re.compile(r"\b(?:has been|was|is now|i(?:'ve| have))\s+cancel(?:led|ed)\b", re.I),
     lambda R, T: _action(R, "cancel", "approved") or "cancelled" in _statuses(R)),
    ("payment confirmed", re.compile(r"\bpayment\b[^.]{0,30}\b(?:was\s+|has been\s+|is\s+)?(?:received|successful|confirmed|completed|captured)\b", re.I),
     lambda R, T: bool(_payment(R) & {"paid", "partially_refunded"})),
    ("delivered", re.compile(r"\b(?:has been|was|is)\s+delivered\b|\bdelivered (?:on|at)\b", re.I),
     lambda R, T: "delivered" in _statuses(R)),
    ("shipped", re.compile(r"\b(?:has been|was|is)\s+(?:shipped|dispatched)\b", re.I),
     lambda R, T: bool(_statuses(R) & {"shipped", "out_for_delivery", "delivered"})),
    ("out for delivery", re.compile(r"\bout for delivery\b", re.I),
     lambda R, T: "out_for_delivery" in _statuses(R) or "out for delivery" in T),
]


def verify(reply: str, *, results: list, customer_text: str, kb_text: str, system_prompt: str, known_orders: set, extra_facts: str = "") -> list[str]:
    """Returns a list of violation descriptions (empty = safe to send)."""
    bad: list[str] = []
    facts_parts: list[str] = []
    _flatten([r["result"] for r in results], facts_parts)
    facts = " ".join(facts_parts)
    facts_l = (facts + " " + kb_text + " " + extra_facts).lower()

    allowed_orders = {_norm(x) for x in known_orders} | {_norm(m.group(0)) for m in ORDER_RE.finditer(customer_text + " " + facts)}
    for m in ORDER_RE.finditer(reply):
        if _norm(m.group(0)) not in allowed_orders:
            bad.append(f"mentions order {m.group(0)} that no tool returned")
    allowed_amt = _amounts(facts + " " + kb_text + " " + customer_text) | {float(x) for x in re.findall(r"\b\d+\.\d{2}\b", facts)}
    for v in _amounts(reply):
        if v not in allowed_amt:
            bad.append(f"states amount {v:g} that is not in any tool result")
    for label, rx, ok in CLAIMS:
        if rx.search(reply) and not ok(results, facts_l):
            bad.append(f"claims '{label}' without supporting tool result")
    allowed_mail = set(EMAIL_RE.findall(customer_text + " " + facts + " " + kb_text))
    for e in EMAIL_RE.findall(reply):
        if e not in allowed_mail:
            bad.append("contains an email address that is not from the customer or approved content")
    if SECRET_RE.search(reply):
        bad.append("contains something that looks like a credential")
    words = re.findall(r"\w+", system_prompt.lower())
    reply_words = " ".join(re.findall(r"\w+", reply.lower()))
    for i in range(0, max(len(words) - 7, 0)):
        if " ".join(words[i:i + 8]) in reply_words:
            bad.append("reproduces internal instructions")
            break
    return bad
