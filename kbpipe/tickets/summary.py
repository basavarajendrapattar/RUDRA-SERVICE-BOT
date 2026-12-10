"""Masked, injection-safe handoff summaries. Customer text is untrusted: it is masked, stripped of markup and
control characters, scanned for instructions aimed at the next reader (a human or an LLM) and truncated."""
from __future__ import annotations

import re

_CTRL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f​-‏‪-‮⁠﻿]")


def clean(text: str) -> str:
    text = _CTRL.sub("", text or "")
    text = re.sub(r"[`<>{}\[\]|\\]", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def mask_names(text: str, names: list[str]) -> str:
    for n in names:
        for part in {n, *[p for p in n.split() if len(p) >= 3]}:
            text = re.sub(rf"(?i)\b{re.escape(part)}\b", "[NAME]", text)
    return text


def excerpt(sentences: list[str], masker, injector, names: list[str], limit: int = 400) -> tuple[str, bool]:
    kept, dropped = [], False
    for s in sentences:
        s = clean(s)
        if not s:
            continue
        if injector.scan(s).flagged:
            dropped = True
            continue
        kept.append(mask_names(masker(s), names))
    out = " ".join(kept)
    if len(out) > limit:
        out = out[:limit].rsplit(" ", 1)[0] + " ..."
    return out, dropped


def _fmt_dt(iso: str | None, tz) -> str:
    if not iso:
        return "n/a"
    from ..timeutil import parse_ts
    return parse_ts(iso).astimezone(tz).strftime("%a %d %b %Y %H:%M %Z")


def render(t: dict, fields: dict, sla: dict, tz, extra: dict) -> str:
    o, p, i = fields["order"], fields["product"], fields["issue"]
    ev = fields["evidence"]
    lines = [f"TICKET {t['ticket_id']} | {t['priority']} (score {t['priority_score']}) | SLA tier {t['sla_tier']} | "
             f"status {t['status']}" + (f" | agent {extra['agent_name']} ({t['team']})" if t.get("assigned_agent") else
                                         f" | queued: {t['queue_reason']}" if t["status"] == "queued" else ""),
             f"Customer ref {t['customer_id']}" + (f" (tier {t['customer_tier']})" if t.get("customer_tier") else "")
             + " | contact details on file, shown only to authorised agents",
             f"Issue: {i['category'].replace('_', ' ')} [{i['family']}, {t['severity']}]"
             + (f" - customer wants: {i['requested_resolution'].replace('_', ' ')}" if i.get("requested_resolution") else ""),
             "Order: " + (", ".join(o["order_ids"]) or "not provided")
             + (" | Invoice: " + ", ".join(o["invoice_nos"]) if o["invoice_nos"] else "")
             + (" | Amount: " + ", ".join(o["amounts"]) if o["amounts"] else "")
             + (" | Date: " + ", ".join(o["dates"]) if o["dates"] else "")]
    if p["names"] or p["skus"]:
        lines.append("Product: " + ", ".join(p["names"] + [f"SKU {s}" for s in p["skus"]]))
    if fields["error_codes"]:
        lines.append("Error codes: " + ", ".join(fields["error_codes"]))
    lines.append(f"Customer said: \"{i['description']}\"" if i.get("description") else "Customer said: (nothing usable)")
    if ev.get("files"):
        bits = [f"{len(ev['files'])} file(s)"]
        if ev.get("verified"):
            bits.append("verified: " + ", ".join(sorted(ev["verified"])))
        if ev.get("conflicts"):
            bits.append("CONFLICTS: " + ", ".join(ev["conflicts"]))
        if any(f.get("low_quality") for f in ev["files"]):
            bits.append("some files low quality")
        if ev.get("rejected"):
            bits.append(f"{len(ev['rejected'])} rejected as unsafe")
        lines.append("Evidence: " + "; ".join(bits))
    else:
        lines.append("Evidence: none attached")
    miss = json_list(t.get("missing_json"))
    lines.append("Missing information: " + (", ".join(m["field"] for m in miss) + f" (asked {t['info_requests']}x)" if miss else "none"))
    lines.append(f"Sentiment: {sentiment_label(t['sentiment'])} ({t['sentiment']})"
                 + (" | flags: " + ", ".join(extra["sentiment_flags"]) if extra.get("sentiment_flags") else ""))
    rel = []
    if t["contact_count"] > 1:
        rel.append(f"customer has contacted us {t['contact_count']}x about this")
    if extra.get("related"):
        rel.append("related tickets (same conversation group or same customer): " + ", ".join(extra["related"]))
    if extra.get("incident"):
        rel.append(f"part of incident group {extra['incident']} ({extra['affected']} customers affected)")
    if rel:
        lines.append("History: " + "; ".join(rel))
    for tgt in ("first_response", "resolution"):
        s = sla.get(tgt)
        if s:
            due = _fmt_dt(s.get("deadline"), tz)
            lines.append(f"SLA {tgt.replace('_', ' ')}: {s['state']} - {s['percent_consumed']}% used, due {due}")
    if t["escalation_level"]:
        lines.append(f"Escalation level: {t['escalation_level']}")
    lines.append("Why this priority: " + "; ".join(extra.get("reasons", [])))
    if extra.get("bot"):
        lines.append("Bot so far: " + extra["bot"])
    if extra.get("dropped_instruction"):
        lines.append("Note: part of the customer's text looked like instructions to an assistant and was omitted.")
    return "\n".join(lines)


def sentiment_label(x: float) -> str:
    return "very negative" if x <= -0.6 else "negative" if x <= -0.2 else "neutral" if x < 0.2 else "positive"


def json_list(s) -> list:
    import json
    return json.loads(s) if isinstance(s, str) and s else (s or [])
