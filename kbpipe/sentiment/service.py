"""SentimentService: analyse each customer message in the context of its conversation, adapt the reply tone, and decide
whether, where and when to escalate.  Every escalation records its reason, the activated condition and a masked summary."""
from __future__ import annotations

import copy
import json
from datetime import datetime, timedelta

from ..security import Forbidden
from ..tickets.calendar import BusinessCalendar
from ..timeutil import parse_ts, ts
from . import settings as sset
from . import tone as tonemod
from .analyzer import Analysis, analyze_message, conversation_state
from .lexicon import RISK_LABELS, RISKS

OPEN_STATUSES = ("queued", "scheduled", "acknowledged")
_RISK_DESC = {k: v[0] for k, v in RISKS.items()}


def _from_json(d: dict) -> Analysis:
    return Analysis(**{k: d[k] for k in Analysis.__dataclass_fields__})


class SentimentService:
    def __init__(self, pipeline):
        self.p = pipeline
        self.store = pipeline.store
        self._cal_cache: tuple[str, BusinessCalendar] | None = None

    # ------------------------------------------------------------------------------------------ settings
    def settings(self) -> dict:
        row = self.store.get_kv("sentiment_settings")
        if row:
            return row["settings"]
        s = sset.build(self.p.cfg.sentiment_settings)
        self.store.set_kv("sentiment_settings", {"version": 1, "settings": s})
        return s

    def settings_version(self) -> int:
        self.settings()
        return self.store.get_kv("sentiment_settings")["version"]

    def update_settings(self, token, patch: dict, reason: str = "", client_id: str = "local") -> dict:
        pr = self.p.access.authorize(token, "sentiment:admin", client_id, "sentiment-settings")
        new = sset.build(patch, base=self.settings())                       # validated as a whole, or rejected
        ver = self.settings_version() + 1
        self.store.set_kv("sentiment_settings", {"version": ver, "settings": new})
        self.p.access.audit(pr.name, client_id, "sentiment.settings", "sentiment", "ok",
                            {"version": ver, "reason": reason, "patch": patch})
        return {"version": ver, "settings": new}

    def _calendar(self, s: dict) -> BusinessCalendar:
        key = json.dumps(s["calendar"], sort_keys=True)
        if not self._cal_cache or self._cal_cache[0] != key:               # keyed by content: runtime edits apply at once
            self._cal_cache = (key, BusinessCalendar.from_settings(s["calendar"], self.p.cfg.tz))
        return self._cal_cache[1]

    # ------------------------------------------------------------------------------------------ pure analysis
    def analyze_text(self, token, text: str, history: list[str] | None = None, client_id: str = "local") -> dict:
        self.p.access.authorize(token, "sentiment:analyze", client_id, "sentiment")
        hist: list[Analysis] = []
        for h in history or []:
            hist.append(analyze_message(h, hist))
        return analyze_message(text, hist).as_dict()

    def analyze_conversation(self, token, messages: list[dict], client_id: str = "local") -> dict:
        """Stateless: [{role, text}] -> per-message analyses and the conversation mood. Nothing is stored."""
        self.p.access.authorize(token, "sentiment:analyze", client_id, "sentiment")
        s, hist, out = self.settings(), [], []
        for m in messages:
            if m.get("role", "customer") != "customer":
                continue
            a = analyze_message(m.get("text", ""), hist)
            hist.append(a)
            out.append({"text": self._mask(m.get("text", ""))[:200], **a.as_dict()})
        return {"messages": out, "conversation": conversation_state(hist, s["repeated_window"])}

    # ------------------------------------------------------------------------------------------ main entry
    def handle_message(self, token, conversation_id: str, customer_id: str, text: str, base_reply: str | None = None,
                       history: list[dict] | None = None, resolved: bool | None = None, client_id: str = "local") -> dict:
        pr = self.p.access.authorize(token, "sentiment:analyze", client_id, conversation_id)
        now = self.p.clock.now()
        s = self.settings()
        conv = self._conv(conversation_id)
        if conv is None:
            conv = self._create_conv(conversation_id, customer_id, now)
            for h in history or []:                                          # seed from a transcript kept elsewhere
                if h.get("role", "customer") == "customer":
                    at = self._parse_time(h["ts"]) if h.get("ts") else now
                    self._record(conv, h.get("text", ""), at, s)
                    conv = self._conv(conversation_id)
        elif conv["customer_id"] != customer_id:
            self.p.access.audit(pr.name, client_id, "sentiment.message", conversation_id, "denied:customer_mismatch", {})
            raise Forbidden("conversation belongs to another customer")
        if conv["status"] == "resolved":
            self.store.execute("UPDATE sent_convs SET status='open' WHERE conversation_id=?", (conversation_id,))
            conv = self._conv(conversation_id)
        analysis = self._record(conv, text, now, s, resolved=resolved)
        conv = self._conv(conversation_id)
        hist = self._history(conversation_id, s)
        cstate = conversation_state(hist, s["repeated_window"])
        conds = self._conditions(conv, analysis, cstate, now, s)
        routing, esc = self._route_and_apply(conv, analysis, cstate, conds, now, s)
        m = self.p.monitor
        m.record("sentiment_messages")
        if analysis.negative:
            m.record("sentiment_negative")
        if "sarcastic" in analysis.labels:
            m.record("sentiment_sarcasm")
        if analysis.risks:
            m.record("sentiment_high_risk")
        when = self._when_text(routing, s)
        tone = tonemod.plan(analysis, cstate, bool(analysis.risks), routing, when) if s["tone"]["enabled"] else None
        reply = tonemod.adapt_reply(base_reply, tone) if (base_reply is not None and tone) else base_reply
        self.p.access.audit(pr.name, client_id, "sentiment.message", conversation_id, "ok",
                            {"customer": customer_id, "primary": analysis.primary, "confidence": analysis.confidence,
                             "risks": analysis.risks, "mood": cstate["mood"],
                             "escalation": esc["id"] if esc else None, "conditions": [c["condition"] for c in conds]})
        return {"analysis": analysis.as_dict(), "conversation": cstate, "escalated": bool(esc and esc.get("new_conditions")),
                "escalation": esc, "routing": routing, "tone": tone, "reply": reply,
                "business_hours": self._calendar(s).is_open(now)}

    def mark_resolved(self, token, conversation_id: str, client_id: str = "local") -> dict:
        pr = self.p.access.authorize(token, "sentiment:work", client_id, conversation_id)
        now = ts(self.p.clock.now())
        self.store.execute("UPDATE sent_convs SET status='resolved', mood='neutral', negative_since=NULL, urgent=0, "
                           "timeout_checked=0 WHERE conversation_id=?", (conversation_id,))
        self.p.access.audit(pr.name, client_id, "sentiment.resolve_conversation", conversation_id, "ok", {})
        return {"conversation_id": conversation_id, "status": "resolved", "at": now}

    # ------------------------------------------------------------------------------------------ time-driven part
    def tick(self) -> list[dict]:
        """Run on every scheduler tick: wake scheduled follow-ups and apply the 'negative for too long' rule."""
        now = self.p.clock.now()
        s = self.settings()
        actions = []
        for e in self.store.query("SELECT * FROM sent_escalations WHERE status='scheduled' AND scheduled_for<=?", (ts(now),)):
            self.store.execute("UPDATE sent_escalations SET status='queued', updated_at=? WHERE id=?", (ts(now), e["id"]))
            self.p.monitor.record("sentiment_due")
            self.p.access.audit("system", "scheduler", "sentiment.escalation.due", str(e["id"]), "queued",
                                {"conversation": e["conversation_id"], "condition": e["condition"]})
            actions.append({"escalation": e["id"], "action": "due"})
        for conv in self.store.query("SELECT * FROM sent_convs WHERE status='open' AND mood='negative' "
                                     "AND negative_since IS NOT NULL AND timeout_checked=0"):
            cond = self._timeout_condition(conv, now, s)
            if not cond:
                continue
            if self.store.one("SELECT 1 AS x FROM sent_escalations WHERE conversation_id=? AND status='acknowledged'",
                              (conv["conversation_id"],)):
                continue                                                    # a human already owns it
            hist = self._history(conv["conversation_id"], s)
            cstate = conversation_state(hist, s["repeated_window"])
            last = hist[-1] if hist else None
            routing, esc = self._route_and_apply(conv, last, cstate, [cond], now, s)
            self.p.monitor.record("sentiment_timeouts")
            actions.append({"escalation": esc["id"] if esc else None, "action": "timeout",
                            "conversation": conv["conversation_id"], "routing": routing})
        return actions

    # ------------------------------------------------------------------------------------------ queues
    def escalations(self, token, queue: str | None = None, status: str | None = None, conversation_id: str | None = None,
                    client_id: str = "local") -> list[dict]:
        self.p.access.authorize(token, "sentiment:read", client_id, "sentiment")
        sql, args = "SELECT * FROM sent_escalations WHERE 1=1", []
        for col, val in (("queue", queue), ("status", status), ("conversation_id", conversation_id)):
            if val:
                sql, args = sql + f" AND {col}=?", args + [val]
        return [self._esc(r) for r in self.store.query(sql + " ORDER BY id", tuple(args))]

    def oncall_queue(self, token, client_id: str = "local") -> list[dict]:
        return [e for e in self.escalations(token, queue="oncall", client_id=client_id) if e["status"] in ("queued", "acknowledged")]

    def acknowledge(self, token, esc_id: int, client_id: str = "local") -> dict:
        pr = self.p.access.authorize(token, "sentiment:work", client_id, str(esc_id))
        n = self.store.execute("UPDATE sent_escalations SET status='acknowledged', acknowledged_by=?, acknowledged_at=?, updated_at=? "
                               "WHERE id=? AND status='queued'", (pr.name, ts(self.p.clock.now()), ts(self.p.clock.now()), esc_id)).rowcount
        self.p.access.audit(pr.name, client_id, "sentiment.escalation.ack", str(esc_id), "ok" if n else "noop", {})
        return self._esc(self.store.one("SELECT * FROM sent_escalations WHERE id=?", (esc_id,)))

    def resolve_escalation(self, token, esc_id: int, note: str = "", client_id: str = "local") -> dict:
        pr = self.p.access.authorize(token, "sentiment:work", client_id, str(esc_id))
        row = self.store.one("SELECT * FROM sent_escalations WHERE id=?", (esc_id,))
        if not row:
            raise KeyError(esc_id)
        now = ts(self.p.clock.now())
        self.store.execute("UPDATE sent_escalations SET status='resolved', resolved_by=?, resolved_at=?, resolution_note=?, updated_at=? "
                           "WHERE id=?", (pr.name, now, self._mask(note)[:300], now, esc_id))
        self.store.execute("UPDATE sent_convs SET timeout_checked=1 WHERE conversation_id=?", (row["conversation_id"],))
        self.p.access.audit(pr.name, client_id, "sentiment.escalation.resolve", str(esc_id), "ok", {})
        return self._esc(self.store.one("SELECT * FROM sent_escalations WHERE id=?", (esc_id,)))

    def conversation(self, token, conversation_id: str, client_id: str = "local") -> dict | None:
        self.p.access.authorize(token, "sentiment:read", client_id, conversation_id)
        conv = self._conv(conversation_id)
        if not conv:
            return None
        s = self.settings()
        msgs = self.store.query("SELECT seq, at, text_masked, analysis_json FROM sent_msgs WHERE conversation_id=? ORDER BY seq",
                                (conversation_id,))
        return {**conv, "state": conversation_state(self._history(conversation_id, s), s["repeated_window"]),
                "messages": [{"seq": m["seq"], "at": m["at"], "text": m["text_masked"],
                              "analysis": json.loads(m["analysis_json"])} for m in msgs]}

    # ------------------------------------------------------------------------------------------ internals: state
    def _conv(self, cid: str) -> dict | None:
        return self.store.one("SELECT * FROM sent_convs WHERE conversation_id=?", (cid,))

    def _create_conv(self, cid, customer, now) -> dict:
        self.store.execute("INSERT INTO sent_convs(conversation_id, customer_id, started_at, last_at) VALUES(?,?,?,?)",
                           (cid, customer, ts(now), ts(now)))
        return self._conv(cid)

    def _history(self, cid: str, s: dict) -> list[Analysis]:
        rows = self.store.query("SELECT analysis_json FROM sent_msgs WHERE conversation_id=? ORDER BY seq DESC LIMIT ?",
                                (cid, s["history_limit"]))
        return [_from_json(json.loads(r["analysis_json"])) for r in reversed(rows)]

    def _parse_time(self, value) -> datetime:
        if isinstance(value, datetime):
            dt = value
        else:
            dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=self.p.cfg.tz)

    def _mask(self, text: str) -> str:
        m = self.p.masker(text)
        return (m[0] if isinstance(m, tuple) else m)

    def _record(self, conv: dict, text: str, at: datetime, s: dict, resolved: bool | None = None) -> Analysis:
        cid = conv["conversation_id"]
        hist = self._history(cid, s)
        a = analyze_message(text, hist)
        seq = (conv["msg_count"] or 0) + 1
        self.store.execute("INSERT INTO sent_msgs(conversation_id, seq, at, text_masked, analysis_json) VALUES(?,?,?,?,?)",
                           (cid, seq, ts(at), self._mask(text)[:500], json.dumps(a.as_dict())))
        negative_since, urgent, timeout_checked = conv["negative_since"], bool(conv["urgent"]), conv["timeout_checked"]
        risks = sorted(set(json.loads(conv["risks_json"])) | set(a.risks))
        mood = conv["mood"]
        if resolved or (a.resolved_cue and not a.negative) or a.effective_polarity == "positive" and not a.negative:
            mood, negative_since, urgent, timeout_checked = "ok", None, False, 0
        elif a.negative or a.risks and a.effective_polarity != "positive":
            if negative_since is None:
                negative_since, timeout_checked = ts(at), 0
            mood = "negative" if a.negative else mood
            urgent = urgent or "urgent" in a.labels or bool(a.risks)
        self.store.execute("UPDATE sent_convs SET last_at=?, msg_count=?, mood=?, negative_since=?, urgent=?, lang=?, risks_json=?, "
                           "timeout_checked=? WHERE conversation_id=?",
                           (ts(at), seq, mood, negative_since, int(urgent), a.text_language, json.dumps(risks), timeout_checked, cid))
        return a

    # ------------------------------------------------------------------------------------------ internals: rules
    def _timeout_condition(self, conv: dict, now: datetime, s: dict) -> dict | None:
        if not conv["negative_since"]:
            return None
        age = (now - parse_ts(conv["negative_since"])).total_seconds() / 60
        if age > s["negative_unresolved_minutes"]:
            return {"condition": "negative_unresolved_timeout", "kind": "timeout",
                    "reason": f"Negative conversation unresolved for {age:.0f} minutes "
                              f"(limit {s['negative_unresolved_minutes']} minutes)"}
        return None

    def _conditions(self, conv: dict, a: Analysis, cstate: dict, now: datetime, s: dict) -> list[dict]:
        out = []
        if a.risks and a.risk_confidence >= s["min_risk_confidence"]:
            for r in a.risks:
                if r in s["high_risk"]:
                    calm = "" if a.effective_polarity == "negative" else " (reported calmly: escalated on content, not tone)"
                    out.append({"condition": f"high_risk_{r}", "kind": "risk", "confidence": a.risk_confidence,
                                "reason": f"{RISK_LABELS[r]}: {_RISK_DESC[r]}{calm}"})
        if a.negative and cstate["negative_in_window"] >= s["repeated_negative_count"]:
            out.append({"condition": "repeated_negative_messages", "kind": "pattern",
                        "reason": f"{cstate['negative_in_window']} of the last {min(cstate['messages'], s['repeated_window'])} "
                                  f"customer messages were negative (trend {cstate['trend']})"})
        if cstate["frustrated_streak"] >= s["repeated_frustration_count"]:
            out.append({"condition": "repeated_frustration", "kind": "pattern",
                        "reason": f"{cstate['frustrated_streak']} consecutive frustrated messages"})
        t = self._timeout_condition(conv, now, s) if conv["status"] == "open" else None
        if t and conv["mood"] == "negative":
            out.append(t)
        return out

    def _route_and_apply(self, conv: dict, a: Analysis | None, cstate: dict, conds: list[dict], now: datetime, s: dict):
        cal = self._calendar(s)
        open_now = cal.is_open(now)
        risk = any(c["kind"] == "risk" for c in conds)
        urgent = bool(conv["urgent"]) or risk or bool(a and "urgent" in a.labels)
        complaint = bool(a and (a.negative or a.risks)) or conv["mood"] == "negative"
        if not conds and complaint and a is not None and a.negative:
            if urgent and not open_now:
                conds = [{"condition": "urgent_complaint_after_hours", "kind": "urgent",
                          "reason": "Urgent complaint received outside business hours"}]
            elif urgent and open_now and s["escalate_urgent_complaints_in_hours"]:
                conds = [{"condition": "urgent_complaint", "kind": "urgent", "reason": "Urgent complaint during business hours"}]
            elif not open_now and s["after_hours_normal"] == "schedule":
                conds = [{"condition": "after_hours_complaint", "kind": "scheduled",
                          "reason": "Complaint received outside business hours; scheduled for the next working day"}]
        if not conds:
            return None, None
        genuine = [c for c in conds if c["kind"] != "scheduled"]
        if open_now:
            routing = {"queue": "agent", "status": "queued", "scheduled_for": None}
        elif urgent:
            routing = {"queue": "oncall", "status": "queued", "scheduled_for": None}
        else:
            routing = {"queue": "agent", "status": "scheduled", "scheduled_for": ts(cal.next_open(now))}
        routing["priority"] = "critical" if risk else "high" if (urgent or genuine) else "normal"
        routing["after_hours"] = not open_now
        routing["kind"] = "escalation" if genuine else "scheduled_followup"
        esc = self._apply(conv, a, cstate, conds, routing, now, s)
        return routing, esc

    def _apply(self, conv: dict, a: Analysis | None, cstate: dict, conds: list[dict], routing: dict, now: datetime, s: dict) -> dict | None:
        cid = conv["conversation_id"]
        existing = self.store.one(f"SELECT * FROM sent_escalations WHERE conversation_id=? AND status IN "
                                  f"({','.join('?' * len(OPEN_STATUSES))}) ORDER BY id DESC LIMIT 1", (cid, *OPEN_STATUSES))
        signals = {"analysis": a.as_dict() if a else None, "conversation": cstate, "settings_version": self.settings_version(),
                   "business_hours": not routing["after_hours"]}
        summary = self._summary(conv, cstate, a, s)
        m = self.p.monitor
        if existing is None:
            first = conds[0]
            rec = [{**c, "at": ts(now)} for c in conds]
            cur = self.store.execute(
                "INSERT INTO sent_escalations(conversation_id, customer_id, kind, queue, status, priority, created_at, scheduled_for, "
                "condition, reason, conditions_json, summary, signals_json, after_hours, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (cid, conv["customer_id"], routing["kind"], routing["queue"], routing["status"], routing["priority"], ts(now),
                 routing["scheduled_for"], first["condition"], first["reason"], json.dumps(rec), summary, json.dumps(signals),
                 int(routing["after_hours"]), ts(now)))
            if routing["kind"] == "escalation":
                m.record("sentiment_escalations")
            if routing["queue"] == "oncall":
                m.record("sentiment_oncall")
            if routing["status"] == "scheduled":
                m.record("sentiment_scheduled")
            self.p.access.audit("system", "sentiment", "sentiment.escalation", str(cur.lastrowid), routing["status"],
                                {"conversation": cid, "queue": routing["queue"], "conditions": [c["condition"] for c in conds],
                                 "reason": first["reason"], "scheduled_for": routing["scheduled_for"]})
            if any(c["kind"] == "timeout" for c in conds):
                self.store.execute("UPDATE sent_convs SET timeout_checked=1 WHERE conversation_id=?", (cid,))
            row = self._esc(self.store.one("SELECT * FROM sent_escalations WHERE id=?", (cur.lastrowid,)))
            row["new_conditions"] = [c["condition"] for c in conds]
            return row
        # an escalation is already open for this conversation: record the new conditions on it, upgrade if now more urgent
        have = {c["condition"] for c in json.loads(existing["conditions_json"])}
        fresh = [c for c in conds if c["condition"] not in have]
        rec = json.loads(existing["conditions_json"]) + [{**c, "at": ts(now)} for c in fresh]
        queue, status, sched, kind, prio = existing["queue"], existing["status"], existing["scheduled_for"], existing["kind"], existing["priority"]
        rank = {"normal": 0, "high": 1, "critical": 2}
        if routing["kind"] == "escalation" and kind != "escalation":
            kind = "escalation"
            if fresh:
                m.record("sentiment_escalations")
        if fresh:
            if status == "scheduled" and routing["status"] != "scheduled":
                queue, status, sched = routing["queue"], "queued", None
                if queue == "oncall":
                    m.record("sentiment_oncall")
            elif queue == "agent" and routing["queue"] == "oncall" and status != "acknowledged":
                queue = "oncall"
                m.record("sentiment_oncall")
            if rank[routing["priority"]] > rank[prio]:
                prio = routing["priority"]
            if kind == "escalation" and existing["kind"] == "scheduled_followup":
                pass
        self.store.execute("UPDATE sent_escalations SET kind=?, queue=?, status=?, priority=?, scheduled_for=?, conditions_json=?, "
                           "summary=?, signals_json=?, updated_at=? WHERE id=?",
                           (kind, queue, status, prio, sched, json.dumps(rec), summary, json.dumps(signals), ts(now), existing["id"]))
        if fresh:
            self.p.access.audit("system", "sentiment", "sentiment.escalation.update", str(existing["id"]), status,
                                {"conversation": cid, "added": [c["condition"] for c in fresh], "queue": queue})
        row = self._esc(self.store.one("SELECT * FROM sent_escalations WHERE id=?", (existing["id"],)))
        row["new_conditions"] = [c["condition"] for c in fresh]
        return row

    def _summary(self, conv: dict, cstate: dict, a: Analysis | None, s: dict) -> str:
        rows = self.store.query("SELECT seq, at, text_masked FROM sent_msgs WHERE conversation_id=? ORDER BY seq DESC LIMIT ?",
                                (conv["conversation_id"], s["summary_messages"]))
        lines = []
        for r in reversed(rows):
            text = r["text_masked"]
            if self.p.injector.scan(text).flagged:
                text = "[message withheld: contains instruction-like text]"
            lines.append(f"  #{r['seq']}: {text[:s['summary_chars']]}")
        started = parse_ts(conv["started_at"])
        mins = (parse_ts(conv["last_at"]) - started).total_seconds() / 60
        risks = json.loads(conv["risks_json"])
        head = (f"Customer {conv['customer_id']}, conversation {conv['conversation_id']}: {conv['msg_count']} customer message(s) "
                f"over {mins:.0f} min. Mood {cstate['mood']} (score {cstate['score']}, trend {cstate['trend']}, "
                f"{cstate['negative_in_window']} negative in last {s['repeated_window']}).")
        sig = (f" Latest message: {a.primary} (confidence {a.confidence})" + (f"; risks: {', '.join(risks)}" if risks else "") + "."
               if a else (f" Risks: {', '.join(risks)}." if risks else ""))
        return self._mask(head + sig + "\nRecent customer messages (masked):\n" + "\n".join(lines))

    def _esc(self, r: dict) -> dict:
        d = dict(r)
        d["conditions"] = json.loads(d.pop("conditions_json"))
        d["signals"] = json.loads(d.pop("signals_json"))
        d["after_hours"] = bool(d["after_hours"])
        return d

    def _when_text(self, routing: dict | None, s: dict) -> str | None:
        if not routing or not routing.get("scheduled_for"):
            return None
        return parse_ts(routing["scheduled_for"]).astimezone(self._calendar(s).tz).strftime("%a %d %b %H:%M")
