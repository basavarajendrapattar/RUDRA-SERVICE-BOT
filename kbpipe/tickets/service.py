"""TicketService: unresolved conversation -> structured ticket -> priority -> routing -> SLA -> escalation."""
from __future__ import annotations

import json
import re
import secrets
import threading
from datetime import datetime, timedelta
from typing import Callable

from ..media.extract import Extractor
from ..security import Forbidden
from ..timeutil import parse_ts, ts
from . import dedupe, extract as ex, priority as prio, routing, sla as slamod, summary as summ
from .calendar import BusinessCalendar
from .settings import AGENT_STATUSES, DEFAULTS, PRIORITIES, deep_merge, validate

_CUSTOMER_RE = re.compile(r"[A-Za-z0-9_.:@-]{1,64}")
RUNNING = ("queued", "assigned", "in_progress")                 # the SLA clock runs
ACTIVE = RUNNING + ("pending_customer", "pending_info")
TERMINAL = ("resolved", "closed", "closed_no_response", "merged")
_SLA_ORDER = {"ok": 0, "warning": 1, "breached": 2}
_STATUS_FLOW = {
    "assigned": {"in_progress", "pending_customer", "resolved", "queued"},
    "in_progress": {"pending_customer", "resolved", "queued", "assigned"},
    "queued": {"assigned", "resolved"},
    "pending_customer": {"in_progress", "resolved", "assigned"},
    "pending_info": {"queued", "closed_no_response"},
    "resolved": {"closed", "queued"},
}


def _j(x) -> str:
    return json.dumps(x, separators=(",", ":"), default=str)


def _canon(display: str) -> str:
    return re.sub(r"[^A-Za-z0-9]", "", display).upper()


class TicketService:
    def __init__(self, pipeline, order_lookup: Callable | None = None):
        self.p = pipeline
        self.cfg, self.store, self.clock = pipeline.cfg, pipeline.store, pipeline.clock
        self.masker, self.injector = pipeline.masker, pipeline.injector
        self.access, self.monitor, self.alerts = pipeline.access, pipeline.monitor, pipeline.alerts
        self.extractor = Extractor(self.cfg)
        self.order_lookup = order_lookup           # optional CRM hook: (customer_id, order_key) -> {"product":..} | None
        self.notifiers: list[Callable[[dict], None]] = []
        self._lock = threading.RLock()
        self._cache: tuple[int, dict] | None = None
        self._cal_cache: dict[int, BusinessCalendar] = {}

    # ================================================================== settings (live, versioned)
    def settings(self) -> dict:
        row = self.store.one("SELECT version, settings_json FROM ticket_settings ORDER BY version DESC LIMIT 1")
        if row is None:
            seed = deep_merge(DEFAULTS, self.cfg.ticket_settings or {})
            errs = validate(seed)
            if errs:
                raise ValueError("invalid ticket settings: " + "; ".join(errs))
            with self.store.tx():
                if not self.store.one("SELECT 1 AS x FROM ticket_settings LIMIT 1"):
                    self.store.execute("INSERT INTO ticket_settings(created_at, actor, reason, settings_json) "
                                       "VALUES(?,?,?,?)", (ts(self.clock.now()), "system", "initial", _j(seed)))
            row = self.store.one("SELECT version, settings_json FROM ticket_settings ORDER BY version DESC LIMIT 1")
        if self._cache is None or self._cache[0] != row["version"]:
            self._cache = (row["version"], json.loads(row["settings_json"]))
        return self._cache[1]

    @property
    def version(self) -> int:
        self.settings()
        return self._cache[0]

    def cal(self, s: dict) -> BusinessCalendar:
        key = _j(s["calendar"])                      # keyed by content: old and new settings must not share a slot
        if key not in self._cal_cache:
            if len(self._cal_cache) > 8:
                self._cal_cache = {}
            self._cal_cache[key] = BusinessCalendar.from_settings(s["calendar"], self.cfg.tz)
        return self._cal_cache[key]

    def get_settings(self, token: str, client_id: str = "unknown") -> dict:
        self.access.authorize(token, "tickets:read", client_id, "ticket-settings")
        return {"version": self.version, "settings": self.settings()}

    def update_settings(self, token: str, patch: dict, reason: str = "", apply_to_open: bool = True,
                        client_id: str = "unknown") -> dict:
        """Change SLA targets, warning ratio, hours, weekends, holidays, teams, thresholds... at runtime.
        The patch is validated as a whole (all or nothing), stored as a new version, and every open ticket is
        re-evaluated immediately: deadlines move, warnings/breaches are re-derived, queued tickets re-routed.
        apply_to_open=False keeps the previous SLA/calendar for tickets that already exist."""
        p = self.access.authorize(token, "tickets:admin", client_id, "ticket-settings")
        with self._lock:
            old = self.settings()
            new = deep_merge(old, patch)
            errs = validate(new)
            if errs:
                self.access.audit(p.name, client_id, "tickets.settings", "ticket-settings", "denied:invalid", {"errors": errs[:5]})
                raise ValueError("invalid ticket settings: " + "; ".join(errs))
            now = self.clock.now()
            with self.store.tx():
                if not apply_to_open and (old["sla"] != new["sla"] or old["calendar"] != new["calendar"]):
                    for r in self.store.query("SELECT ticket_id FROM tickets WHERE status IN (?,?,?,?,?) AND pinned_json IS NULL", ACTIVE):
                        self.store.execute("UPDATE tickets SET pinned_json=? WHERE ticket_id=?",
                                           (_j({"sla": old["sla"], "calendar": old["calendar"]}), r["ticket_id"]))
                cur = self.store.execute("INSERT INTO ticket_settings(created_at, actor, reason, settings_json) VALUES(?,?,?,?)",
                                         (ts(now), p.name, reason[:200], _j(new)))
                version = cur.lastrowid
            self._cache = None
            self.access.audit(p.name, client_id, "tickets.settings", "ticket-settings", "ok",
                              {"version": version, "reason": reason, "keys": sorted(patch)})
            changed = self._recompute_all(self.settings(), now, f"settings v{version}: {reason}"[:160], old)
            return {"version": version, "tickets_reevaluated": changed}

    # ================================================================== small helpers
    def _now(self) -> datetime:
        return self.clock.now()

    def _row(self, tid: str) -> dict | None:
        return self.store.one("SELECT * FROM tickets WHERE ticket_id=?", (tid,))

    def _update(self, tid: str, **cols) -> None:
        cols["updated_at"] = ts(self._now())
        self.store.execute(f"UPDATE tickets SET {', '.join(f'{k}=?' for k in cols)} WHERE ticket_id=?", (*cols.values(), tid))

    def _event(self, tid: str, kind: str, actor: str = "system", **detail) -> None:
        self.store.execute("INSERT INTO ticket_events(ticket_id, ts, kind, actor, detail_json) VALUES(?,?,?,?,?)",
                           (tid, ts(self._now()), kind, actor, _j(self.masker.mask_obj(detail))))

    def _notify(self, tid: str, audience: str, kind: str, message: str, **meta) -> None:
        now = ts(self._now())
        message = self.masker(message)
        self.store.execute("INSERT INTO ticket_notifications(ts, ticket_id, audience, kind, message, meta_json) VALUES(?,?,?,?,?,?)",
                           (now, tid, audience, kind, message, _j(self.masker.mask_obj(meta))))
        note = {"ts": now, "ticket_id": tid, "audience": audience, "kind": kind, "message": message, **meta}
        for sink in self.notifiers:
            try:
                sink(note)
            except Exception as exc:  # noqa: BLE001
                from logging import getLogger
                getLogger(__name__).error("ticket notifier failed: %s", exc)

    def _fields(self, row: dict) -> dict:
        return json.loads(row["fields_json"])

    def _local(self, iso_or_dt, s=None) -> str:
        dt = parse_ts(iso_or_dt) if isinstance(iso_or_dt, str) else iso_or_dt
        return dt.astimezone(self.cfg.tz).strftime("%a %d %b %H:%M")

    def _ctx(self, row: dict, s: dict):
        if row.get("pinned_json"):
            pin = json.loads(row["pinned_json"])
            return {**s, "sla": pin["sla"], "calendar": pin["calendar"]}, BusinessCalendar.from_settings(pin["calendar"], self.cfg.tz)
        return s, self.cal(s)

    def _sla(self, row: dict, s: dict, now: datetime) -> dict:
        view, cal = self._ctx(row, s)
        anchor, pauses = parse_ts(row["sla_anchor"]), json.loads(row["pauses_json"] or "[]")
        met = {"first_response": parse_ts(row["first_response_at"]) if row["first_response_at"] else None,
               "resolution": parse_ts(row["resolved_at"]) if row["resolved_at"] else None}
        return {t: slamod.evaluate(view, cal, anchor, now, row["sla_tier"], t, pauses, met[t]) for t in slamod.TARGETS}

    # ================================================================== agents
    def upsert_agent(self, token: str, agent_id: str, name: str, team: str, skills: list, capacity: int = 5,
                     level: str = "standard", status: str = "available", shift_open: str | None = None,
                     shift_close: str | None = None, client_id: str = "unknown") -> dict:
        self.access.authorize(token, "tickets:admin", client_id, f"agent:{agent_id}")
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", agent_id or ""):
            raise ValueError("agent_id must be 1-64 chars of [A-Za-z0-9_.-]")
        if status not in AGENT_STATUSES:
            raise ValueError(f"status must be one of {AGENT_STATUSES}")
        if team not in self.settings()["teams"]:
            raise ValueError(f"unknown team {team!r}")
        if capacity < 1 or level not in ("standard", "senior"):
            raise ValueError("capacity must be >= 1 and level standard|senior")
        with self._lock:
            self.store.execute(
                "INSERT INTO ticket_agents(agent_id, name, team, skills_json, capacity, level, status, shift_open, shift_close, updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(agent_id) DO UPDATE SET name=excluded.name, team=excluded.team, "
                "skills_json=excluded.skills_json, capacity=excluded.capacity, level=excluded.level, status=excluded.status, "
                "shift_open=excluded.shift_open, shift_close=excluded.shift_close, updated_at=excluded.updated_at",
                (agent_id, name, team, _j(sorted(set(skills))), capacity, level, status, shift_open, shift_close, ts(self._now())))
        return {"agent_id": agent_id, "status": status}

    def set_agent_status(self, token: str, agent_id: str, status: str, client_id: str = "unknown") -> dict:
        p = self.access.authorize(token, "tickets:update", client_id, f"agent:{agent_id}")
        if status not in AGENT_STATUSES:
            raise ValueError(f"status must be one of {AGENT_STATUSES}")
        with self._lock:
            if not self.store.one("SELECT 1 AS x FROM ticket_agents WHERE agent_id=?", (agent_id,)):
                raise ValueError("unknown agent")
            self.store.execute("UPDATE ticket_agents SET status=?, updated_at=? WHERE agent_id=?", (status, ts(self._now()), agent_id))
            self.access.audit(p.name, client_id, "tickets.agent_status", agent_id, "ok", {"status": status})
            moved = self._tick_routing(self.settings(), self._now())
            return {"agent_id": agent_id, "status": status, **moved}

    def _agent_views(self, s: dict) -> list[routing.AgentView]:
        loads = {r["assigned_agent"]: r["n"] for r in self.store.query(
            "SELECT assigned_agent, COUNT(*) n FROM tickets WHERE status IN ('assigned','in_progress') "
            "AND assigned_agent IS NOT NULL GROUP BY assigned_agent")}
        out = []
        for a in self.store.query("SELECT * FROM ticket_agents"):
            if a["team"] not in s["teams"]:
                continue
            out.append(routing.AgentView(a["agent_id"], a["name"], a["team"], set(json.loads(a["skills_json"])), a["capacity"],
                                         a["level"], a["status"], a["shift_open"], a["shift_close"], loads.get(a["agent_id"], 0),
                                         a["last_assigned_at"]))
        return out

    # ================================================================== routing
    def _route(self, row: dict, s: dict, now: datetime, forced_team: str | None = None) -> routing.RouteDecision:
        dec = routing.route(s, self.cfg.tz, now, row["category"], row["priority"], self._agent_views(s), forced_team)
        tid = row["ticket_id"]
        if dec.status == "assigned":
            prev = (row["status"], row["assigned_agent"])
            self._update(tid, status="assigned" if row["status"] != "in_progress" or row["assigned_agent"] != dec.agent_id else "in_progress",
                         assigned_agent=dec.agent_id, team=dec.team, queue_reason=None, next_attempt_at=None)
            self.store.execute("UPDATE ticket_agents SET last_assigned_at=? WHERE agent_id=?", (ts(now), dec.agent_id))
            self._event(tid, "assigned", agent=dec.agent_id, team=dec.team, reason=dec.reason, previous=prev[1])
            self._notify(tid, f"agent:{dec.agent_id}", "assigned", f"Ticket {tid} ({row['priority']}) assigned to you: {dec.reason}")
            self.monitor.record("tickets_routed")
        else:
            changed = row["status"] != "queued" or row["queue_reason"] != dec.reason
            self._update(tid, status="queued", assigned_agent=None, team=None, queue_reason=dec.reason,
                         next_attempt_at=ts(dec.next_attempt_at) if dec.next_attempt_at else None)
            if changed:
                self._event(tid, "queued", reason=dec.reason, considered=dec.considered,
                            next_attempt=ts(dec.next_attempt_at) if dec.next_attempt_at else None)
                self.monitor.record("tickets_queued")
                if row["priority"] in ("P1", "P2"):
                    self._notify(tid, "team:leads", "unroutable", f"Ticket {tid} ({row['priority']}) cannot be assigned: {dec.reason}")
        return dec

    def _tick_routing(self, s: dict, now: datetime) -> dict:
        views = {a.agent_id: a for a in self._agent_views(s)}
        reassigned = 0
        for r in self.store.query("SELECT * FROM tickets WHERE status IN ('assigned','in_progress') AND assigned_agent IS NOT NULL"):
            a = views.get(r["assigned_agent"])
            team_ok = a is not None and s["teams"][a.team].get("available", True)
            if a is None or a.status in ("away", "offline") or not team_ok:
                self._update(r["ticket_id"], status="queued", assigned_agent=None, team=None, queue_reason="agent_unavailable")
                self._event(r["ticket_id"], "unassigned", agent=r["assigned_agent"],
                            reason="team_unavailable" if a and not team_ok else "agent_" + (a.status if a else "removed"))
                self.monitor.record("tickets_reassigned")
                reassigned += 1
        routed = 0
        order = "CASE priority WHEN 'P1' THEN 1 WHEN 'P2' THEN 2 WHEN 'P3' THEN 3 ELSE 4 END"
        for r in self.store.query(f"SELECT * FROM tickets WHERE status='queued' ORDER BY {order}, priority_score DESC, created_at"):
            if self._route(r, s, now).status == "assigned":
                routed += 1
        return {"reassigned": reassigned, "routed": routed}

    # ================================================================== priority
    def _priority_input(self, row: dict, s: dict, now: datetime, worst: str) -> prio.PriorityInput:
        f = self._fields(row)
        first = parse_ts(f.get("first_contact_at") or row["created_at"])
        amounts = [a for a in f["order"].get("amount_values", [])]
        affected = 1
        if row["incident_id"]:
            affected = self.store.one("SELECT COUNT(DISTINCT customer_id) n FROM tickets WHERE incident_id=? AND status NOT IN (?,?,?,?)",
                                      (row["incident_id"], *TERMINAL))["n"]
        return prio.PriorityInput(row["severity"], row["sentiment"], json.loads(row["sentiment_flags"] or "[]"),
                                  (now - first).total_seconds() / 60, max(amounts) if amounts else 0.0, affected,
                                  row["contact_count"], row["customer_tier"], worst, row["escalation_level"], row["priority_override"])

    def _apply_priority(self, tid: str, s: dict, now: datetime, worst: str | None = None, force_tier: bool = False) -> dict:
        row = self._row(tid)
        if worst is None:
            st = self._sla(row, s, now)
            worst = max((x.state for x in st.values() if x.state in _SLA_ORDER), key=_SLA_ORDER.get, default="ok")
        res = prio.compute(self._priority_input(row, s, now, worst), s)
        tier = res["sla_tier"]
        if not force_tier and not row["priority_override"] and row["sla_tier"]:   # tier only tightens on its own
            tier = min(tier, row["sla_tier"], key=PRIORITIES.index)
        self._update(tid, priority=res["priority"], priority_score=res["score"], intrinsic_score=res["intrinsic_score"],
                     sla_tier=tier, priority_json=_j(res), settings_version=self.version)
        if res["priority"] != row["priority"] or tier != row["sla_tier"]:
            self._event(tid, "priority_changed", old=row["priority"], new=res["priority"], tier_old=row["sla_tier"], tier_new=tier,
                        score=res["score"], reasons=res["reasons"])
        return res

    # ================================================================== creation
    def create_from_conversation(self, token: str, customer_id: str, conversation: list, conversation_id: str | None = None,
                                 case_id: str | None = None, profile: dict | None = None, meta: dict | None = None,
                                 sentiment_score: float | None = None, client_id: str = "unknown") -> dict:
        """Turn an unresolved conversation into one ticket per distinct issue. Duplicates of an open ticket are
        attached to it; related issues share a group; unrelated issues stay separate."""
        p = self.access.authorize(token, "tickets:create", client_id, "tickets")
        if not isinstance(customer_id, str) or not _CUSTOMER_RE.fullmatch(customer_id):
            raise ValueError("customer_id must be 1-64 chars of [A-Za-z0-9_.:@-]")
        msgs = ex.normalize_messages(conversation)
        cust = [m for m in msgs if m["role"] == "customer"]
        if not cust:
            raise ValueError("the conversation has no customer message")
        with self._lock:
            s, now = self.settings(), self._now()
            conv_id = conversation_id or "conv-" + dedupe.fingerprint(customer_id, " ".join(m["text"] for m in cust))[:16]
            texts = [m["text"] for m in cust]
            sents = ex.sentences_of(msgs, self.extractor)
            drafts = ex.build_issues(sents) or [ex.IssueDraft()]
            if not any(d.sentences for d in drafts):
                drafts[0].sentences = [ex.Sentence(t, 0) for t in texts]
            score, flags = (sentiment_score, ex.sentiment(texts)[1]) if sentiment_score is not None else ex.sentiment(texts)
            contact = self._contact(profile or {}, texts)
            evidence = self._evidence(case_id, customer_id, p.name)
            first_ts = next((m["ts"] for m in cust if m.get("ts")), None)
            first_contact = ts(parse_ts(first_ts) if isinstance(first_ts, str) and first_ts.endswith("Z") else now) if first_ts else ts(now)
            ctx = {"conv_id": conv_id, "contact": contact, "evidence": evidence, "score": score, "flags": flags, "case_id": case_id,
                   "score_override": sentiment_score, "first_contact": first_contact, "profile": profile or {}, "meta": meta or {}, "actor": p.name, "now": now, "s": s,
                   "n_drafts": len(drafts), "customer_id": customer_id, "groups": {}}
            results = []
            with self.store.tx():
                for d in drafts:
                    results.append(self._materialise(d, ctx))
            if len(drafts) > 1:
                self.monitor.record("tickets_split", len(drafts) - 1)
            for r in results:
                for note in r.pop("_notes", []):
                    self._notify(r["ticket_id"], *note[:3], **(note[3] if len(note) > 3 else {}))
            unlinked = bool(evidence["files"]) and not any(r["evidence_attached"] for r in results)
            questions = [{"ticket_id": r["ticket_id"], **q} for r in results for q in r["missing"]]
            if unlinked:
                questions.append({"ticket_id": None, "field": "evidence",
                                  "question": "You sent a file and several issues. Which issue does it belong to?"})
            msg = "\n\n".join(r["customer_message"] for r in results)
            if unlinked:
                msg += "\n\nYou sent a file together with several issues. Which issue does it belong to?"
            return {"conversation_id": conv_id, "tickets": results, "questions": questions, "customer_message": msg,
                    "unlinked_evidence": unlinked}

    # ------------------------------------------------------------------ extraction helpers
    def _contact(self, profile: dict, texts: list[str]) -> dict:
        em = list(dict.fromkeys(e for t in texts for e in ex.find_emails(t)))
        ph = list(dict.fromkeys(x for t in texts for x in ex.find_phones(t)))
        pe = profile.get("email") if isinstance(profile.get("email"), str) and ex.find_emails(profile["email"]) else None
        pp = ex.find_phones(profile["phone"])[0] if isinstance(profile.get("phone"), str) and ex.find_phones(profile["phone"]) else None
        name = profile.get("name") if isinstance(profile.get("name"), str) and profile["name"].strip() else next(
            (n for n in (ex.find_name(t) for t in texts) if n), None)
        amb = {}
        if not pe and len(em) > 1:
            amb["email"] = em
        if not pp and len(ph) > 1:
            amb["phone"] = ph
        return {"name": name, "email": pe or (em[0] if len(em) == 1 else None), "phone": pp or (ph[0] if len(ph) == 1 else None),
                "preferred_channel": profile.get("preferred_channel"), "ambiguous": amb}

    def _evidence(self, case_id: str | None, customer_id: str, actor: str) -> dict:
        empty = {"case_id": None, "files": [], "verified": {}, "conflicts": [], "observed": {}, "rejected": [], "usable": False}
        if not case_id:
            return empty
        row = self.store.one("SELECT customer_id, summary_json FROM media_cases WHERE case_id=?", (case_id,))
        if not row or row["customer_id"] != customer_id:        # never read another customer's evidence
            if row:
                self.access.audit(actor, "tickets", "tickets.evidence", f"case:{case_id}", "denied:not_owner")
            return empty
        sm = json.loads(row["summary_json"] or "{}")
        cmp = sm.get("comparison", {})
        files = [{"label": f.get("label"), "kind": f.get("kind"), "low_quality": bool(f.get("low_quality"))} for f in sm.get("files", [])]
        return {"case_id": case_id, "files": files, "verified": {k: v for k, v in cmp.get("confirmed", {}).items() if v},
                "conflicts": sorted({i["kind"] for i in cmp.get("items", []) if i.get("status") == "conflict"}),
                "observed": {k: v for k, v in cmp.get("evidence_only", {}).items() if v},
                "rejected": [{"label": r.get("label"), "reason": r.get("reason")} for r in sm.get("rejected", [])],
                "usable": any(not f["low_quality"] for f in files)}

    def _build_fields(self, d: ex.IssueDraft, ctx: dict, evidence: dict | None) -> dict:
        names = [n for n in [ctx["contact"].get("name"), ctx["profile"].get("name")] if n]
        desc, dropped = summ.excerpt([x.text for x in d.sentences], self.masker, self.injector, names)
        if dropped:
            self.monitor.record("injection_blocked")
        amounts = [a for a in d.amounts]
        f = {"order": {"order_ids": list(d.orders.values()), "order_keys": list(d.orders), "invoice_nos": list(d.invoices.values()),
                       "amounts": [a["display"] for a in amounts],
                       "amount_values": [float(a["value"]) for a in amounts if a.get("currency") in (None, "INR")],
                       "dates": [x["display"] + (" (day/month ambiguous)" if x["ambiguous"] else "") for x in d.dates]},
             "product": {"names": list(d.products), "skus": list(d.skus.values())},
             "issue": {"category": d.category, "family": d.family, "categories": d.categories, "description": desc,
                       "requested_resolution": d.requested_resolution, "instruction_text_omitted": dropped},
             "error_codes": list(d.errors.values()),
             "evidence": {"case_id": None, "files": [], "verified": {}, "conflicts": [], "observed": {}, "rejected": [], "usable": False},
             "conflicts": {}, "sources": {}, "first_contact_at": ctx["first_contact"], "name_present": bool(ctx["contact"].get("name"))}
        if evidence is not None:
            f["evidence"] = evidence
            self._fill_from_evidence(f)
        return f

    @staticmethod
    def _fill_from_evidence(f: dict) -> None:
        """Facts seen only in uploaded files fill an empty field when unambiguous (one distinct value); never overwrite."""
        obs = f["evidence"].get("observed", {})
        def one(kind):
            vals = list(dict.fromkeys(obs.get(kind, [])))
            return vals[0] if len(vals) == 1 else None
        if not f["order"]["order_ids"] and one("order_id"):
            v = one("order_id")
            f["order"]["order_ids"], f["order"]["order_keys"] = [v], [_canon(v)]
            f["sources"]["order_id"] = "evidence"
        if not f["error_codes"] and one("error_code"):
            f["error_codes"] = [one("error_code")]
            f["sources"]["error_code"] = "evidence"
        if not f["product"]["skus"] and one("sku"):
            f["product"]["skus"] = [one("sku")]
            f["sources"]["sku"] = "evidence"
        if not f["order"]["amounts"] and one("amount"):
            f["order"]["amounts"] = [one("amount")]
            f["sources"]["amount"] = "evidence"
        if not f["order"]["dates"] and one("date"):
            f["order"]["dates"] = [one("date")]
            f["sources"]["date"] = "evidence"

    # ------------------------------------------------------------------ one issue -> ticket / duplicate
    def _materialise(self, d: ex.IssueDraft, ctx: dict) -> dict:
        if ctx["score_override"] is None:                         # each issue carries its own sentiment
            sc, fl = ex.sentiment([x.text for x in d.sentences] or [""])
            ctx = {**ctx, "score": sc, "flags": fl}
        s, now, conv = ctx["s"], ctx["now"], ctx["conv_id"]
        ev = ctx["evidence"]
        attach_ev = None
        if ev["files"]:
            if ctx["n_drafts"] == 1:
                attach_ev = ev
            else:
                evo = {_canon(v) for v in ev["observed"].get("order_id", []) + ev["verified"].get("order_id", [])}
                if evo & set(d.orders):
                    attach_ev = ev
        f = self._build_fields(d, ctx, attach_ev)
        severity = d.severity
        draft_info = {"family": d.family, "orders": set(f["order"]["order_keys"]),
                      "tokens": dedupe.tokens(f["issue"]["description"] or " ".join(x.text for x in d.sentences))}
        fp = dedupe.fingerprint(conv, " ".join(sorted(draft_info["tokens"])) + "|" + ",".join(sorted(draft_info["orders"])))
        existing = self.store.one("SELECT ticket_id FROM ticket_occurrences WHERE fingerprint=?", (fp,))
        if existing:                                                     # the same conversation was submitted twice
            row = self._row(existing["ticket_id"])
            return self._result(row, "existing", f, s, now, ev, attach_ev is not None, msg=f"Ticket {row['ticket_id']} already covers this request.")

        # ---- duplicate / reopen detection (same customer only; never merge across customers)
        dup = self._find_duplicate(ctx["customer_id"], draft_info, s, now)
        if dup:
            return self._attach_duplicate(dup, d, f, ctx, fp, attach_ev is not None)

        contact = ctx["contact"]
        miss = self._missing(d.category, f, contact, s, ctx["customer_id"])
        cur = self.store.execute(
            "INSERT INTO tickets(customer_id, conversation_id, case_id, status, category, family, severity, sentiment, sentiment_flags, "
            "priority, sla_tier, created_at, updated_at, sla_anchor, fields_json, missing_json, customer_tier, settings_version) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (ctx["customer_id"], conv, ctx["case_id"], "queued", d.category, d.family, severity, ctx["score"], _j(ctx["flags"]), "P4", "P4",
             ts(now), ts(now), ts(now), _j(f), _j(miss), ctx["profile"].get("tier"), self.version))
        tid = f"T-{cur.lastrowid:06d}"
        self.store.execute("UPDATE tickets SET ticket_id=? WHERE seq=?", (tid, cur.lastrowid))
        self.store.execute("INSERT INTO ticket_contacts(ticket_id, name, email, phone, preferred_channel, extra_json) VALUES(?,?,?,?,?,?)",
                           (tid, contact.get("name"), contact.get("email"), contact.get("phone"), contact.get("preferred_channel"),
                            _j({"ambiguous": contact.get("ambiguous", {})})))
        self.store.execute("INSERT INTO ticket_occurrences(ticket_id, conversation_id, ts, kind, fingerprint, summary) VALUES(?,?,?,?,?,?)",
                           (tid, conv, ts(now), "origin", fp, f["issue"]["description"][:300]))
        bot = ctx["meta"]
        if bot:
            f["bot"] = self.masker(", ".join(f"{k}: {bot[k]}" for k in ("escalation_reason", "kb_confidence", "bot_replies") if k in bot))
            self.store.execute("UPDATE tickets SET fields_json=? WHERE ticket_id=?", (_j(f), tid))
        self._event(tid, "created", ctx["actor"], conversation=conv, category=d.category, severity=severity, issues_in_conversation=ctx["n_drafts"])
        self.monitor.record("tickets_created")
        self._group(tid, d, f, ctx)
        self._incident_key(tid, d, f)
        row = self._row(tid)
        blocking = miss and s["mandatory"]["block_routing_until_complete"] and not (
            s["mandatory"]["critical_bypass"] and severity == "S1")
        notes: list = []
        if blocking:
            self._update(tid, status="pending_info", pauses_json=_j([[ts(now), None]]), info_requests=1, last_info_request_at=ts(now))
            self._apply_priority(tid, s, now, force_tier=True)
            self.monitor.record("tickets_pending_info")
            self._event(tid, "info_requested", missing=[m["field"] for m in miss])
        else:
            if miss:
                self._update(tid, info_requests=1, last_info_request_at=ts(now))
                self._event(tid, "info_requested", missing=[m["field"] for m in miss], routed_anyway=True)
            self._apply_priority(tid, s, now, force_tier=True)
            self._route(self._row(tid), s, now)
        self._incident_check(tid, s, now)
        self._apply_priority(tid, s, now)
        row = self._row(tid)
        return self._result(row, "created", f, s, now, ev, attach_ev is not None, notes=notes)

    def _missing(self, category: str, f: dict, contact: dict, s: dict, customer_id: str = "") -> list[dict]:
        miss = ex.missing_fields(category, f, contact, s["mandatory"])
        for kind, vals in contact.get("ambiguous", {}).items():
            miss = [m for m in miss if m["field"] != "contact"] + [
                {"field": "contact", "question": f"You gave more than one {kind}. Which one should we use to reach you?"}]
            break
        for k, vals in f.get("conflicts", {}).items():
            miss.append({"field": k, "question": f"You mentioned more than one {k.replace('_', ' ')}: {', '.join(vals)}. Which is correct?"})
        if self.order_lookup and f["order"]["order_keys"]:
            for key, disp in zip(f["order"]["order_keys"], f["order"]["order_ids"]):
                try:
                    info = self.order_lookup(customer_id, key)
                except Exception:  # noqa: BLE001 - CRM outage must not block ticket creation
                    info = True
                if info is None:
                    miss.append({"field": "order_id", "question": f"I couldn't find order {disp} on your account. Could you double-check the ID?"})
        return miss

    def _find_duplicate(self, customer_id: str, draft: dict, s: dict, now: datetime) -> dict | None:
        win = s["duplicates"]["reopen_window_hours"]
        rows = self.store.query(
            "SELECT * FROM tickets WHERE customer_id=? AND (status NOT IN ('resolved','closed','closed_no_response','merged') "
            "OR (status='resolved' AND resolved_at>=?)) ORDER BY created_at", (customer_id, ts(now - timedelta(hours=win))))
        cands = []
        for r in rows:
            f = self._fields(r)
            cands.append({"family": r["family"], "orders": set(f["order"]["order_keys"]), "created_at": r["created_at"],
                          "tokens": dedupe.tokens(f["issue"]["description"]), "ticket_id": r["ticket_id"]})
        m = dedupe.match(draft, cands, s["duplicates"]["similarity"])
        return {"row": self._row(m["ticket"]["ticket_id"]), "reason": m["reason"], "score": m["score"]} if m else None

    def _attach_duplicate(self, dup: dict, d: ex.IssueDraft, f: dict, ctx: dict, fp: str, ev_attached: bool) -> dict:
        s, now = ctx["s"], ctx["now"]
        row = dup["row"]
        tid = row["ticket_id"]
        same_conv = row["conversation_id"] == ctx["conv_id"]
        old = self._fields(row)
        merged, conflicts = self._merge(old, f)
        reopened = row["status"] == "resolved"
        self.store.execute("INSERT INTO ticket_occurrences(ticket_id, conversation_id, ts, kind, fingerprint, summary) VALUES(?,?,?,?,?,?)",
                           (tid, ctx["conv_id"], ts(now), "update" if same_conv else "duplicate", fp, f["issue"]["description"][:300]))
        cols = {"fields_json": _j(merged), "sentiment": min(row["sentiment"], ctx["score"]),
                "sentiment_flags": _j(sorted(set(json.loads(row["sentiment_flags"] or "[]")) | set(ctx["flags"])))}
        if not same_conv:
            cols["contact_count"] = row["contact_count"] + 1
        contact = self._merge_contact(tid, ctx["contact"])
        miss = self._missing(row["category"], merged, contact, s, ctx["customer_id"])
        cols["missing_json"] = _j(miss)
        self._update(tid, **cols)
        self._event(tid, "duplicate_attached" if not same_conv else "conversation_updated", ctx["actor"], reason=dup["reason"],
                    conversation=ctx["conv_id"], new_conflicts=conflicts)
        if not same_conv:
            self.monitor.record("tickets_duplicate")
        if reopened:
            self._update(tid, status="queued", resolved_at=None, sla_anchor=ts(now), pauses_json="[]", escalation_level=0,
                         sla_json="{}", queue_reason="reopened")
            self._event(tid, "reopened", ctx["actor"], reason="customer reported the same issue again")
            self.monitor.record("tickets_reopened")
        elif row["status"] == "pending_info" and not miss:
            self._complete_info(tid, s, now)
        self._apply_priority(tid, s, now)
        if reopened:
            self._route(self._row(tid), s, now)
        row = self._row(tid)
        notes = []
        if not same_conv and row["assigned_agent"]:
            notes.append((f"agent:{row['assigned_agent']}", "customer_chased", f"Customer contacted again about {tid} ({row['contact_count']}x).", {}))
        if not same_conv and not row["assigned_agent"]:
            notes.append((f"team:{row['team'] or 'support'}", "customer_chased", f"Customer contacted again about queued {tid}.", {}))
        msg = (f"This looks like the same issue as your open ticket {tid}, so I've added your new details to it instead of "
               f"opening another one." if not reopened else f"I've reopened your earlier ticket {tid} and sent it back to our team.")
        if miss:
            msg += " " + " ".join(m["question"] for m in miss)
        res = self._result(row, "reopened" if reopened else "duplicate", merged, s, now, ctx["evidence"], ev_attached, msg=msg)
        res["duplicate_of"] = tid
        res["match_reason"] = dup["reason"]
        res["_notes"] = notes
        return res

    def _merge(self, old: dict, new: dict) -> tuple[dict, dict]:
        """Add information, never overwrite: a differing value becomes a conflict to be clarified."""
        out = json.loads(json.dumps(old))
        conflicts: dict = {}
        def add(path_list: list, vals: list, key: str, keys_list: list | None = None, new_keys: list | None = None):
            for i, v in enumerate(vals):
                if v not in path_list:
                    path_list.append(v)
                    if keys_list is not None and new_keys:
                        keys_list.append(new_keys[i])
        o, n = out["order"], new["order"]
        if n["order_keys"] and o["order_keys"] and not (set(n["order_keys"]) & set(o["order_keys"])):
            conflicts["order_id"] = o["order_ids"] + n["order_ids"]
            out["conflicts"]["order_id"] = conflicts["order_id"]
        else:
            add(o["order_ids"], n["order_ids"], "order_ids", o["order_keys"], n["order_keys"])
        add(o["invoice_nos"], n["invoice_nos"], "invoice_nos")
        for a, v in zip(n["amounts"], n["amount_values"] or [None] * len(n["amounts"])):
            if a not in o["amounts"]:
                o["amounts"].append(a)
                if v is not None:
                    o["amount_values"].append(v)
        add(o["dates"], n["dates"], "dates")
        add(out["product"]["names"], new["product"]["names"], "names")
        add(out["product"]["skus"], new["product"]["skus"], "skus")
        add(out["error_codes"], new["error_codes"], "error_codes")
        if new["evidence"].get("files"):
            e = out["evidence"]
            e["files"] += new["evidence"]["files"]
            e["usable"] = e.get("usable") or new["evidence"]["usable"]
            e["verified"].update(new["evidence"]["verified"])
            e["conflicts"] = sorted(set(e["conflicts"]) | set(new["evidence"]["conflicts"]))
            e["case_id"] = e.get("case_id") or new["evidence"].get("case_id")
        extra, _ = summ.excerpt([new["issue"]["description"]], self.masker, self.injector, [])
        if extra and extra not in out["issue"]["description"]:
            out["issue"]["description"] = (out["issue"]["description"] + " | Later: " + extra)[:600]
        if new["issue"].get("instruction_text_omitted"):
            out["issue"]["instruction_text_omitted"] = True
        return out, conflicts

    def _merge_contact(self, tid: str, new: dict) -> dict:
        cur = self.store.one("SELECT * FROM ticket_contacts WHERE ticket_id=?", (tid,)) or {}
        upd = {k: new.get(k) for k in ("name", "email", "phone", "preferred_channel") if new.get(k) and not cur.get(k)}
        if upd:
            self.store.execute(f"UPDATE ticket_contacts SET {', '.join(f'{k}=?' for k in upd)} WHERE ticket_id=?", (*upd.values(), tid))
        merged = {**{k: cur.get(k) for k in ("name", "email", "phone", "preferred_channel")}, **upd}
        merged["ambiguous"] = {}
        return merged

    # ------------------------------------------------------------------ grouping
    def _group(self, tid: str, d: ex.IssueDraft, f: dict, ctx: dict) -> None:
        """Issues of one conversation that share an order/SKU/product/error code share a group; others stay alone."""
        members = [x for x in ctx.get("_drafts_by_group", {}).get(d.group_index, [])]
        same = ctx["groups"].setdefault(d.group_index, {"tickets": [], "gid": None})
        same["tickets"].append(tid)
        if len(same["tickets"]) >= 2:
            if not same["gid"]:
                same["gid"] = "G-" + secrets.token_hex(4)
                self.store.execute("INSERT INTO ticket_groups(group_id, kind, key, created_at, title) VALUES(?,?,?,?,?)",
                                   (same["gid"], "related", ctx["conv_id"], ts(ctx["now"]), "related issues in one conversation"))
            for t in same["tickets"]:
                self.store.execute("UPDATE tickets SET group_id=? WHERE ticket_id=?", (same["gid"], t))
                self._event(t, "grouped", group=same["gid"], tickets=same["tickets"])

    def _incident_key(self, tid: str, d: ex.IssueDraft, f: dict) -> None:
        key = None
        if d.errors:
            key = "err:" + sorted(d.errors)[0]
        elif d.skus:
            key = f"sku:{sorted(d.skus)[0]}:{d.family}"
        elif f["product"]["names"]:
            key = f"prod:{f['product']['names'][0].lower()}:{d.family}"
        if key:
            self.store.execute("UPDATE tickets SET incident_key=? WHERE ticket_id=?", (key, tid))

    def _incident_check(self, tid: str, s: dict, now: datetime) -> None:
        row = self._row(tid)
        if not row["incident_key"]:
            return
        dcfg = s["duplicates"]
        rows = self.store.query("SELECT ticket_id, customer_id, incident_id FROM tickets WHERE incident_key=? AND created_at>=? "
                                "AND status NOT IN (?,?,?,?)", (row["incident_key"], ts(now - timedelta(minutes=dcfg["incident_window_minutes"])), *TERMINAL))
        if len({r["customer_id"] for r in rows}) < dcfg["incident_threshold"]:
            return
        gid = next((r["incident_id"] for r in rows if r["incident_id"]), None)
        new_incident = gid is None
        if new_incident:
            gid = "I-" + secrets.token_hex(4)
            self.store.execute("INSERT INTO ticket_groups(group_id, kind, key, created_at, title) VALUES(?,?,?,?,?)",
                               (gid, "incident", row["incident_key"], ts(now), f"multiple customers report {row['incident_key']}"))
            self.monitor.record("tickets_incidents")
            self.alerts.fire("warning", "ticket_incident", f"{len({r['customer_id'] for r in rows})} customers report {row['incident_key']}")
        for r in rows:
            if r["incident_id"] != gid:
                self.store.execute("UPDATE tickets SET incident_id=? WHERE ticket_id=?", (gid, r["ticket_id"]))
                self._event(r["ticket_id"], "incident_linked", incident=gid, key=row["incident_key"])
                if r["ticket_id"] != tid:
                    self._apply_priority(r["ticket_id"], s, now)

    # ------------------------------------------------------------------ result shaping
    def _result(self, row: dict, outcome: str, f: dict, s: dict, now: datetime, ev: dict, ev_attached: bool,
                msg: str | None = None, notes: list | None = None) -> dict:
        st = self._sla(row, s, now)
        miss = json.loads(row["missing_json"] or "[]")
        fr = st["first_response"]
        out = {"ticket_id": row["ticket_id"], "outcome": outcome, "status": row["status"], "priority": row["priority"],
               "category": row["category"], "severity": row["severity"], "team": row["team"], "agent": row["assigned_agent"],
               "queue_reason": row["queue_reason"], "group_id": row["group_id"], "incident_id": row["incident_id"],
               "missing": miss, "evidence_attached": ev_attached,
               "first_response_due": ts(fr.deadline) if fr.deadline else None,
               "resolution_due": ts(st["resolution"].deadline) if st["resolution"].deadline else None}
        if msg is None:
            cat = row["category"].replace("_", " ")
            parts = [f"I've logged your {cat} as ticket {row['ticket_id']}."]
            if row["status"] == "pending_info":
                parts.append("I need a little more information before I can pass it to our team: " + " ".join(m["question"] for m in miss))
            else:
                if not self.cal(s).is_open(now):
                    parts.append("Our support team is currently closed (weekends and holidays excluded).")
                if fr.deadline:
                    parts.append(f"You'll hear from us by {self._local(fr.deadline)}.")
                if miss:
                    parts.append("To speed things up: " + " ".join(m["question"] for m in miss))
            msg = " ".join(parts)
        out["customer_message"] = msg
        if notes:
            out["_notes"] = notes
        return out

    # ================================================================== customer follow-up
    def provide_info(self, token: str, customer_id: str, ticket_id: str, message: str, case_id: str | None = None,
                     profile: dict | None = None, client_id: str = "unknown") -> dict:
        """The customer answers a request for missing information (or replies to an agent)."""
        p = self.access.authorize(token, "tickets:own", client_id, f"ticket:{ticket_id}")
        with self._lock:
            row = self._row(ticket_id)
            if not row or row["customer_id"] != customer_id:
                self.access.audit(p.name, client_id, "tickets.provide_info", f"ticket:{ticket_id}", "denied:not_owner")
                raise Forbidden("ticket not found")
            s, now = self.settings(), self._now()
            if row["status"] in TERMINAL:
                return {"ticket_id": ticket_id, "status": row["status"], "missing": [],
                        "customer_message": f"Ticket {ticket_id} is already {row['status'].replace('_', ' ')}. "
                                            "If the problem is back, just tell me and I'll reopen or raise a new request."}
            msgs = ex.normalize_messages([{"role": "customer", "text": message}])
            if not msgs:
                raise ValueError("message is empty")
            sents = ex.sentences_of(msgs, self.extractor)
            d = ex.IssueDraft(category=row["category"], family=row["family"], sentences=sents)
            for x in sents:
                d.orders.update(x.orders); d.errors.update(x.errors); d.skus.update(x.skus); d.invoices.update(x.invoices)
                d.products += [q for q in x.products if q.lower() not in [y.lower() for y in d.products]]
                d.amounts += [a for a in x.amounts if a["display"] not in [y["display"] for y in d.amounts]]
                d.dates += [t for t in x.dates if t["display"] not in [y["display"] for y in d.dates]]
            contact = self._contact(profile or {}, [message])
            ev = self._evidence(case_id or row["case_id"], customer_id, p.name)
            ctx = {"contact": contact, "profile": profile or {}, "first_contact": ts(now)}
            new = self._build_fields(d, ctx, ev if ev["files"] else None)
            old = self._fields(row)
            with self.store.tx():
                chosen = None
                open_conf = old["conflicts"].get("order_id")
                if open_conf:                                            # the customer settles an earlier conflict
                    hit = [k for k in new["order"]["order_keys"] if k in {_canon(x) for x in open_conf}]
                    if len(set(hit)) == 1:
                        i = new["order"]["order_keys"].index(hit[0])
                        old["order"]["order_ids"], old["order"]["order_keys"] = [new["order"]["order_ids"][i]], [hit[0]]
                        old["conflicts"].pop("order_id")
                        new["order"]["order_ids"], new["order"]["order_keys"] = [], []
                        chosen = hit[0]
                merged, conflicts = self._merge(old, new)
                cmerged = self._merge_contact(ticket_id, contact)
                if contact.get("ambiguous") and not (cmerged.get("email") or cmerged.get("phone")):
                    cmerged["ambiguous"] = contact["ambiguous"]
                miss = self._missing(row["category"], merged, cmerged, s, customer_id)
                cols = {"fields_json": _j(merged), "missing_json": _j(miss)}
                if ev["files"]:
                    cols["case_id"] = ev["case_id"]
                self._update(ticket_id, **cols)
                self._event(ticket_id, "info_provided", p.name, fields=[x["field"] for x in json.loads(row["missing_json"] or "[]")],
                            still_missing=[x["field"] for x in miss], conflicts=conflicts, resolved_conflict=chosen)
                status = row["status"]
                if row["status"] == "pending_info" and not miss:
                    self._complete_info(ticket_id, s, now)
                elif row["status"] == "pending_customer":
                    self._resume(ticket_id, now)
                    self._update(ticket_id, status="in_progress" if row["assigned_agent"] else "queued")
                    if row["assigned_agent"]:
                        self._notify(ticket_id, f"agent:{row['assigned_agent']}", "customer_replied", f"Customer replied on {ticket_id}.")
                self._apply_priority(ticket_id, s, now)
            row = self._row(ticket_id)
            if miss:
                msg = "Thanks. I still need: " + " ".join(m["question"] for m in miss)
            elif status == "pending_info":
                st = self._sla(row, s, now)["first_response"]
                msg = f"Thanks, that's everything I need. Ticket {ticket_id} is now with our team" + (
                    f" and you'll hear from us by {self._local(st.deadline)}." if st.deadline else ".")
            else:
                msg = f"Thanks, I've added that to ticket {ticket_id}."
            return {"ticket_id": ticket_id, "status": row["status"], "priority": row["priority"], "missing": miss, "customer_message": msg}

    def _complete_info(self, tid: str, s: dict, now: datetime) -> None:
        self._resume(tid, now)
        self._update(tid, status="queued", missing_json="[]", queue_reason=None)
        self._event(tid, "info_complete")
        self._apply_priority(tid, s, now)
        self._route(self._row(tid), s, now)

    def _pause(self, tid: str, now: datetime) -> None:
        row = self._row(tid)
        pauses = json.loads(row["pauses_json"] or "[]")
        if not pauses or pauses[-1][1] is not None:
            pauses.append([ts(now), None])
            self._update(tid, pauses_json=_j(pauses))

    def _resume(self, tid: str, now: datetime) -> None:
        row = self._row(tid)
        pauses = json.loads(row["pauses_json"] or "[]")
        if pauses and pauses[-1][1] is None:
            pauses[-1][1] = ts(now)
            self._update(tid, pauses_json=_j(pauses))

    # ================================================================== SLA scan, escalation, follow-ups
    def tick(self) -> dict:
        with self._lock:
            s, now = self.settings(), self._now()
            moved = self._tick_routing(s, now)
            sla = self._sla_scan(s, now)
            info = self._info_followups(s, now)
            return {**moved, **sla, **info}

    def _sla_scan(self, s: dict, now: datetime) -> dict:
        n = {"warnings": 0, "breaches": 0, "escalations": 0}
        for r in self.store.query("SELECT ticket_id FROM tickets WHERE status IN (?,?,?,?,?)", ACTIVE):
            self._sla_check(r["ticket_id"], s, now, n)
        return n

    def _sla_check(self, tid: str, s: dict, now: datetime, n: dict | None = None) -> None:
        n = n if n is not None else {"warnings": 0, "breaches": 0, "escalations": 0}
        row = self._row(tid)
        view, cal = self._ctx(row, s)
        states = self._sla(row, s, now)
        flags = json.loads(row["sla_json"] or "{}")
        worst = "ok"
        for target, st in states.items():
            fl = flags.setdefault(target, {"warned": False, "breached": False, "escalated_to": 0})
            if st.state in ("met", "met_late", "paused"):
                continue
            worst = max(worst, st.state, key=lambda x: _SLA_ORDER.get(x, 0))
            if st.state == "ok":
                if fl["warned"] or fl["breached"]:
                    self._event(tid, "sla_state_cleared", target=target, reason="deadline moved (policy/calendar change)",
                                new_deadline=ts(st.deadline), percent=st.pct)
                    fl.update(warned=False, breached=False)       # escalation level stays: a human decides to stand down
                continue
            if st.state in ("warning", "breached") and not fl["warned"]:
                fl["warned"] = True
                if st.state == "warning":
                    self._on_warning(row, target, st, s)
                    n["warnings"] += 1
            if st.state == "breached":
                if not fl["breached"]:
                    fl["breached"] = True
                    self._event(tid, "sla_breached", target=target, deadline=ts(st.deadline), percent=st.pct)
                    self.monitor.record("tickets_sla_breach")
                    self.alerts.fire("critical", "ticket_sla_breach", f"{tid} breached {target} SLA ({row['priority']})")
                    n["breaches"] += 1
                chain = view["sla"]["escalation_chain"]
                while fl["escalated_to"] < len(chain):
                    step = chain[fl["escalated_to"]]
                    if cal.minutes_between(st.deadline, now, st.clock) + 1e-9 < step["after_breach_minutes"]:
                        break
                    fl["escalated_to"] += 1
                    self._escalate(tid, target, fl["escalated_to"], step, s, now)
                    n["escalations"] += 1
        self._update(tid, sla_json=_j(flags))
        self._apply_priority(tid, s, now, worst)

    def _on_warning(self, row: dict, target: str, st, s: dict) -> None:
        tid = row["ticket_id"]
        self._event(tid, "sla_warning", target=target, percent=st.pct, deadline=ts(st.deadline), ratio=s["sla"]["warning_ratio"])
        self.monitor.record("tickets_sla_warning")
        aud = f"agent:{row['assigned_agent']}" if row["assigned_agent"] else f"team:{row['team'] or 'support'}"
        self._notify(tid, aud, "sla_warning", f"{tid} ({row['priority']}) has used {st.pct}% of its {target.replace('_', ' ')} time; "
                     f"due {self._local(st.deadline)}.", target=target)
        self.alerts.fire("warning", "ticket_sla_warning", f"{tid} at {st.pct}% of {target} SLA")

    def _escalate(self, tid: str, target: str, level: int, step: dict, s: dict, now: datetime) -> None:
        row = self._row(tid)
        new_level = max(row["escalation_level"], level)
        self._update(tid, escalation_level=new_level)
        self._event(tid, "sla_escalated", target=target, level=level, notify=step.get("notify", []), team=step.get("team"))
        self.monitor.record("tickets_escalated")
        for who in step.get("notify", []):
            self._notify(tid, f"lead:{who}", "sla_escalation", f"{tid} breached its {target.replace('_', ' ')} SLA (escalation level {level}).", target=target)
        if step.get("team") and step["team"] in s["teams"] and row["team"] != step["team"]:
            row = self._row(tid)
            dec = routing.route(s, self.cfg.tz, now, row["category"], row["priority"], self._agent_views(s), forced_team=step["team"])
            if dec.status == "assigned":
                self._update(tid, assigned_agent=dec.agent_id, team=dec.team, status="assigned" if row["status"] == "queued" else row["status"],
                             queue_reason=None)
                self.store.execute("UPDATE ticket_agents SET last_assigned_at=? WHERE agent_id=?", (ts(now), dec.agent_id))
                self._event(tid, "escalation_reassigned", agent=dec.agent_id, team=dec.team, previous=row["assigned_agent"])
                self._notify(tid, f"agent:{dec.agent_id}", "escalated_to_you", f"Escalated ticket {tid} assigned to you.")
            else:
                self._event(tid, "escalation_team_unavailable", team=step["team"], reason=dec.reason)
        self._apply_priority(tid, s, now)

    def _info_followups(self, s: dict, now: datetime) -> dict:
        cfg, cal = s["info_requests"], self.cal(s)
        n = {"reminders": 0, "timeouts": 0}
        for r in self.store.query("SELECT * FROM tickets WHERE info_requests>0 AND missing_json!='[]' AND status IN (?,?,?,?,?)", ACTIVE):
            last = parse_ts(r["last_info_request_at"] or r["created_at"])
            waited = cal.minutes_between(last, now)
            sent = r["info_requests"] - 1
            miss = json.loads(r["missing_json"])
            tid = r["ticket_id"]
            if sent < cfg["max_reminders"] and waited >= cfg["reminder_after_minutes"]:
                self._update(tid, info_requests=r["info_requests"] + 1, last_info_request_at=ts(now))
                self._event(tid, "info_reminder", missing=[m["field"] for m in miss], reminder=sent + 1)
                self._notify(tid, "customer", "info_reminder", f"Reminder for ticket {tid}: " + " ".join(m["question"] for m in miss))
                n["reminders"] += 1
            elif r["status"] == "pending_info" and sent >= cfg["max_reminders"] and waited >= cfg["timeout_minutes"]:
                self._update(tid, status="closed_no_response", closed_at=ts(now))
                self._event(tid, "closed_no_response", missing=[m["field"] for m in miss])
                self._notify(tid, "customer", "closed", f"I've closed ticket {tid} because I didn't get the information I asked for. "
                             "Reply any time and I'll reopen it.")
                self.monitor.record("tickets_info_timeout")
                n["timeouts"] += 1
        return n

    def _recompute_all(self, s: dict, now: datetime, reason: str, old_settings: dict | None = None) -> int:
        changed = 0
        for r in self.store.query("SELECT * FROM tickets WHERE status IN (?,?,?,?,?)", ACTIVE):
            tid = r["ticket_id"]
            before = {}
            if old_settings is not None:
                try:
                    ov, ocal = self._ctx(r, old_settings)
                    before = {t: st for t, st in {t: slamod.evaluate(ov, ocal, parse_ts(r["sla_anchor"]), now, r["sla_tier"], t,
                              json.loads(r["pauses_json"] or "[]"), parse_ts(r[k]) if r[k] else None)
                              for t, k in (("first_response", "first_response_at"), ("resolution", "resolved_at"))}.items()}
                except Exception:  # noqa: BLE001
                    before = {}
            self._apply_priority(tid, s, now, force_tier=True)
            r2 = self._row(tid)
            after = self._sla(r2, s, now)
            diffs = {t: {"old": ts(before[t].deadline) if before.get(t) and before[t].deadline else None,
                         "new": ts(after[t].deadline) if after[t].deadline else None}
                     for t in after if before.get(t) and (before[t].deadline != after[t].deadline or before[t].state != after[t].state)}
            if diffs or r["sla_tier"] != r2["sla_tier"]:
                changed += 1
                self._event(tid, "sla_recalculated", reason=reason, deadlines=diffs, tier_old=r["sla_tier"], tier_new=r2["sla_tier"])
            self._sla_check(tid, s, now)
        self._tick_routing(s, now)
        return changed

    # ================================================================== agent-side lifecycle
    def _staff_ticket(self, token: str, perm: str, tid: str, client_id: str):
        p = self.access.authorize(token, perm, client_id, f"ticket:{tid}")
        row = self._row(tid)
        if not row:
            raise ValueError("unknown ticket")
        return p, row

    def respond(self, token: str, ticket_id: str, agent_id: str | None = None, client_id: str = "unknown") -> dict:
        """A human agent sends the first (or any) reply: stops the first-response clock."""
        p, row = self._staff_ticket(token, "tickets:update", ticket_id, client_id)
        with self._lock:
            if row["status"] in TERMINAL or row["status"] == "pending_info":
                raise ValueError(f"cannot respond to a ticket that is {row['status']}")
            s, now = self.settings(), self._now()
            cols = {}
            if not row["first_response_at"]:
                cols["first_response_at"] = ts(now)
            if row["status"] in ("queued", "assigned"):
                cols["status"] = "in_progress"
            if agent_id and not row["assigned_agent"]:
                cols.update(assigned_agent=agent_id)
            if cols:
                self._update(ticket_id, **cols)
            if "first_response_at" in cols:
                st = self._sla(self._row(ticket_id), s, now)["first_response"]
                self._event(ticket_id, "first_response", p.name, elapsed_minutes=round(st.elapsed, 1), state=st.state)
            self._sla_check(ticket_id, s, now)
            return {"ticket_id": ticket_id, "status": self._row(ticket_id)["status"]}

    def set_status(self, token: str, ticket_id: str, status: str, note: str = "", client_id: str = "unknown") -> dict:
        p, row = self._staff_ticket(token, "tickets:update", ticket_id, client_id)
        with self._lock:
            if status not in _STATUS_FLOW.get(row["status"], set()):
                raise ValueError(f"cannot move a {row['status']} ticket to {status}")
            s, now = self.settings(), self._now()
            cols: dict = {"status": status}
            if row["status"] == "pending_customer":
                self._resume(ticket_id, now)
            if status == "pending_customer":
                self._pause(ticket_id, now)
            if status == "resolved":
                cols["resolved_at"] = ts(now)
                if not row["first_response_at"]:
                    cols["first_response_at"] = ts(now)
                self._resume(ticket_id, now)
            if status == "closed":
                cols["closed_at"] = ts(now)
            if status == "queued":
                cols.update(assigned_agent=None, team=None)
            self._update(ticket_id, **cols)
            self._event(ticket_id, "status_changed", p.name, old=row["status"], new=status, note=note[:200])
            if status == "resolved":
                st = self._sla(self._row(ticket_id), s, now)["resolution"]
                self._event(ticket_id, "resolved", p.name, sla_state=st.state, elapsed_minutes=round(st.elapsed, 1))
            self._sla_check(ticket_id, s, now)
            if status == "queued":
                self._route(self._row(ticket_id), s, now)
            return {"ticket_id": ticket_id, "status": self._row(ticket_id)["status"]}

    def assign(self, token: str, ticket_id: str, agent_id: str, client_id: str = "unknown") -> dict:
        p, row = self._staff_ticket(token, "tickets:update", ticket_id, client_id)
        with self._lock:
            a = self.store.one("SELECT * FROM ticket_agents WHERE agent_id=?", (agent_id,))
            if not a:
                raise ValueError("unknown agent")
            if row["status"] in TERMINAL:
                raise ValueError("ticket is closed")
            self._update(ticket_id, assigned_agent=agent_id, team=a["team"], queue_reason=None, next_attempt_at=None,
                         status="assigned" if row["status"] in ("queued", "assigned") else row["status"])
            self._event(ticket_id, "assigned", p.name, agent=agent_id, team=a["team"], reason="manual", previous=row["assigned_agent"])
            return {"ticket_id": ticket_id, "agent": agent_id}

    def override_priority(self, token: str, ticket_id: str, level: str | None, reason: str = "", client_id: str = "unknown") -> dict:
        p, row = self._staff_ticket(token, "tickets:update", ticket_id, client_id)
        if level is not None and level not in PRIORITIES:
            raise ValueError(f"level must be one of {PRIORITIES} or None")
        with self._lock:
            self._update(ticket_id, priority_override=level)
            self._event(ticket_id, "priority_override", p.name, level=level, reason=reason[:200])
            res = self._apply_priority(ticket_id, self.settings(), self._now(), force_tier=True)
            return {"ticket_id": ticket_id, "priority": res["priority"]}

    # ================================================================== views
    def get_ticket(self, token: str, ticket_id: str, customer_id: str | None = None, client_id: str = "unknown") -> dict:
        """customer_id given: the customer's own, minimal view (agent/frontend role). Otherwise the staff view."""
        if customer_id is not None:
            p = self.access.authorize(token, "tickets:own", client_id, f"ticket:{ticket_id}")
            row = self._row(ticket_id)
            if not row or row["customer_id"] != customer_id:
                self.access.audit(p.name, client_id, "tickets.read", f"ticket:{ticket_id}", "denied:not_owner")
                raise Forbidden("ticket not found")
            s, now = self.settings(), self._now()
            st = self._sla(row, s, now)
            return {"ticket_id": ticket_id, "status": row["status"], "category": row["category"].replace("_", " "),
                    "missing": [m["question"] for m in json.loads(row["missing_json"] or "[]")],
                    "respond_by": ts(st["first_response"].deadline) if st["first_response"].deadline else None}
        p, row = self._staff_ticket(token, "tickets:read", ticket_id, client_id)
        s, now = self.settings(), self._now()
        st = self._sla(row, s, now)
        events = self.store.query("SELECT ts, kind, actor, detail_json FROM ticket_events WHERE ticket_id=? ORDER BY id", (ticket_id,))
        out = {k: row[k] for k in ("ticket_id", "customer_id", "status", "category", "family", "severity", "priority", "priority_score",
                                   "sla_tier", "priority_override", "team", "assigned_agent", "queue_reason", "escalation_level",
                                   "contact_count", "info_requests", "group_id", "incident_id", "conversation_id", "case_id",
                                   "created_at", "first_response_at", "resolved_at", "sentiment")}
        out.update(fields=self._fields(row), missing=json.loads(row["missing_json"] or "[]"), priority_detail=json.loads(row["priority_json"] or "{}"),
                   sla={t: x.to_dict() for t, x in st.items()}, pinned_policy=bool(row["pinned_json"]),
                   events=[{**e, "detail": json.loads(e.pop("detail_json"))} for e in events])
        return out

    def list_tickets(self, token: str, status: str | None = None, team: str | None = None, agent: str | None = None,
                     limit: int = 100, client_id: str = "unknown") -> list[dict]:
        self.access.authorize(token, "tickets:read", client_id, "tickets")
        q, params = "SELECT ticket_id, customer_id, status, category, priority, priority_score, team, assigned_agent, queue_reason, " \
                    "escalation_level, created_at FROM tickets WHERE 1=1", []
        for col, val in (("status", status), ("team", team), ("assigned_agent", agent)):
            if val:
                q += f" AND {col}=?"
                params.append(val)
        q += " ORDER BY CASE priority WHEN 'P1' THEN 1 WHEN 'P2' THEN 2 WHEN 'P3' THEN 3 ELSE 4 END, priority_score DESC, created_at LIMIT ?"
        return self.store.query(q, (*params, max(1, min(int(limit), 500))))

    def get_contact(self, token: str, ticket_id: str, client_id: str = "unknown") -> dict:
        """The only place full contact details leave the system; audited and permission-gated (tickets:pii)."""
        p = self.access.authorize(token, "tickets:pii", client_id, f"ticket:{ticket_id}")
        c = self.store.one("SELECT name, email, phone, preferred_channel FROM ticket_contacts WHERE ticket_id=?", (ticket_id,))
        if not c:
            raise ValueError("unknown ticket")
        self.access.audit(p.name, client_id, "tickets.contact_read", f"ticket:{ticket_id}", "ok")
        return c

    def handoff_summary(self, token: str, ticket_id: str, client_id: str = "unknown") -> dict:
        """Masked summary for the human taking over. No contact details, no raw customer text beyond a short,
        sanitised, injection-screened excerpt."""
        p, row = self._staff_ticket(token, "tickets:read", ticket_id, client_id)
        s, now = self.settings(), self._now()
        f = self._fields(row)
        st = {t: x.to_dict() for t, x in self._sla(row, s, now).items()}
        agent = self.store.one("SELECT name FROM ticket_agents WHERE agent_id=?", (row["assigned_agent"],)) if row["assigned_agent"] else None
        related = [r["ticket_id"] for r in self.store.query(
            "SELECT ticket_id FROM tickets WHERE ticket_id!=? AND ((group_id IS NOT NULL AND group_id=?) OR (customer_id=? AND status IN (?,?,?,?,?)))",
            (ticket_id, row["group_id"] or "", row["customer_id"], *ACTIVE))][:10]
        inc = None
        if row["incident_id"]:
            inc = self.store.one("SELECT COUNT(DISTINCT customer_id) n FROM tickets WHERE incident_id=?", (row["incident_id"],))["n"]
        pr = json.loads(row["priority_json"] or "{}")
        extra = {"agent_name": agent["name"] if agent else None, "sentiment_flags": json.loads(row["sentiment_flags"] or "[]"),
                 "related": related, "incident": row["incident_id"], "affected": inc, "reasons": pr.get("reasons", []),
                 "bot": f.get("bot"), "dropped_instruction": f["issue"].get("instruction_text_omitted")}
        flat = {"order": {"order_ids": f["order"]["order_ids"], "invoice_nos": f["order"]["invoice_nos"],
                          "amounts": f["order"]["amounts"], "dates": f["order"]["dates"]},
                "product": f["product"], "issue": f["issue"], "error_codes": f["error_codes"], "evidence": f["evidence"]}
        text = summ.render(row, flat, st, self.cfg.tz, extra)
        text = self.masker(text)                                  # defence in depth: nothing sensitive survives
        names = [n for n in [(self.store.one("SELECT name FROM ticket_contacts WHERE ticket_id=?", (ticket_id,)) or {}).get("name")] if n]
        text = summ.mask_names(text, names)
        self.access.audit(p.name, client_id, "tickets.summary", f"ticket:{ticket_id}", "ok")
        return {"ticket_id": ticket_id, "text": text, "sla": st, "priority": row["priority"], "missing": json.loads(row["missing_json"] or "[]"),
                "related": related}
