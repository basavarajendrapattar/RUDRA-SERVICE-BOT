"""Multilingual conversation service: sessions, context, clarification, corrections, expiry and restoration."""
from __future__ import annotations

import json
import re
import threading
from datetime import timedelta

from ..security import Forbidden
from ..timeutil import parse_ts, ts
from . import lang as L
from . import nlu
from . import settings as cset

ORDER_INTENTS = {"order_status", "refund", "cancel", "return_exchange", "invoice"}
DEFAULT_OPTIONS = ["order_status", "refund", "cancel", "product_info"]
ADDITIVE = {"also", "another", "other", "too", "bhi", "tambien", "aussi", "auch", "tambem", "otro", "otra", "autre", "andere", "outro",
            "outra", "ek", "aur"}
BOTH = {"both", "dono", "ambos", "ambas", "beide", "tous", "tout", "todos", "all"}
_BARE_ORDER = re.compile(r"(?<![\w-])[A-Za-z]{0,4}-?\d{3,}[A-Za-z0-9-]*(?!\w)")
_CUST = re.compile(r"^[\w.@:+-]{1,128}$")


class ChatService:
    def __init__(self, pipeline, knowledge=None, fulfil=None):
        self.p = pipeline
        self.store = pipeline.store
        self.knowledge = knowledge          # callable(question, language, customer_id) -> str | None
        self.fulfil = fulfil                # callable(intent, slots, language, session) -> str | None
        self._locks: dict[str, threading.Lock] = {}
        self._glock = threading.Lock()

    # ------------------------------------------------------------------------------------------ settings
    def settings(self) -> dict:
        row = self.store.get_kv("chat_settings")
        if row:
            return row["settings"]
        s = cset.build(self.p.cfg.chat_settings)
        self.store.set_kv("chat_settings", {"version": 1, "settings": s})
        return s

    def settings_version(self) -> int:
        self.settings()
        return self.store.get_kv("chat_settings")["version"]

    def update_settings(self, token, patch: dict, reason: str = "", client_id: str = "local") -> dict:
        pr = self.p.access.authorize(token, "chat:admin", client_id, "chat-settings")
        new = cset.build(patch, base=self.settings())
        ver = self.settings_version() + 1
        self.store.set_kv("chat_settings", {"version": ver, "settings": new})
        self.p.access.audit(pr.name, client_id, "chat.settings", "chat", "ok", {"version": ver, "reason": reason, "patch": patch})
        return {"version": ver, "settings": new}

    def _lock(self, key: str) -> threading.Lock:
        with self._glock:
            return self._locks.setdefault(key, threading.Lock())

    # ------------------------------------------------------------------------------------------ localisation
    @staticmethod
    def _t(_lang: str, key: str, latin: bool = False, **kw) -> str:
        tab = L.TPL["hi_latn"] if (_lang == "hi" and latin) else L.TPL.get(_lang, L.TPL["en"])
        s = tab.get(key) or L.TPL["en"][key]
        if "name" in kw:
            kw["name"] = f", {kw['name']}" if kw["name"] else ""
        return s.format(**kw)

    @staticmethod
    def _label(lang: str, intent: str, latin: bool = False) -> str:
        tab = L.LABEL["hi_latn"] if (lang == "hi" and latin) else L.LABEL.get(lang, L.LABEL["en"])
        return tab.get(intent) or L.LABEL["en"].get(intent, intent)

    def _names(self, S: dict) -> str:
        return ", ".join(L.NAMES[x] for x in S["languages"])

    # ------------------------------------------------------------------------------------------ session helpers
    def _row(self, sid: str):
        return self.store.one("SELECT * FROM chat_sessions WHERE id=?", (sid,))

    def _active(self, customer: str, channel: str):
        return self.store.one("SELECT * FROM chat_sessions WHERE customer_id=? AND channel=? AND status='active' "
                              "ORDER BY started_at DESC, rowid DESC LIMIT 1", (customer, channel))

    def _last_ended(self, customer: str, channel: str):
        return self.store.one("SELECT * FROM chat_sessions WHERE customer_id=? AND channel=? AND status='ended' AND purged=0 "
                              "ORDER BY ended_at DESC, rowid DESC LIMIT 1", (customer, channel))

    def _create(self, customer: str, channel: str, now, restored_from, st) -> str:
        with self._glock:                       # ids are sequential; the insert shares the lock so concurrent customers cannot collide
            n = self.store.one("SELECT COUNT(*) AS n FROM chat_sessions")["n"]
            sid = f"S{n + 1:06d}"
            self.store.execute("INSERT INTO chat_sessions(id, customer_id, channel, status, started_at, last_active, restored_from, language,"
                               "state_json, turns) VALUES(?,?,?,?,?,?,?,?,?,0)",
                               (sid, customer, channel, "active", ts(now), ts(now), restored_from, st.get("lang"), json.dumps(st)))
        return sid

    def _summary(self, st: dict, turns: int, S: dict) -> dict:
        hist = st.get("history", [])
        topics, counts = [], {}
        for h in hist:
            counts[h["intent"]] = counts.get(h["intent"], 0) + 1
        for h in hist[-5:]:
            if not topics or topics[-1] != {"intent": h["intent"], "order": h.get("order")}:
                topics.append({"intent": h["intent"], "order": h.get("order")})
        sm = {"name": st.get("name"), "language": st.get("lang"), "preferred_language": st.get("pref"), "latin": st.get("latin", False),
              "languages_used": st.get("langs", []), "topics": topics, "intent_counts": counts, "orders": st.get("orders", []),
              "focus": st.get("focus"), "locked": st.get("locked", False), "products": st.get("products", []), "dates": st.get("dates", []),
              "corrections": len(st.get("corrections", [])), "turns": turns,
              "pending": [p["type"] for p in st.get("pending", [])]}
        text = (f"name={sm['name']}; languages={','.join(sm['languages_used'])}; topics="
                + ", ".join(f"{t['intent']}" + (f"({t['order']})" if t["order"] else "") for t in topics)
                + f"; orders={','.join(sm['orders'])}; products={','.join(sm['products'])}; dates={','.join(sm['dates'])}")
        limit = int(S["summary_max_chars"])
        while len(text) > limit and sm["topics"]:
            sm["topics"].pop(0)
            text = text[:limit]
        sm["text"] = text[:limit]
        return sm

    def _expire(self, row, now, S, reason="idle_timeout", at=None) -> str:
        st = json.loads(row["state_json"] or "{}")
        end_at = at or (parse_ts(row["last_active"]) + timedelta(minutes=S["session_idle_minutes"]))
        if reason != "idle_timeout":
            end_at = now
        summ = self._summary(st, row["turns"], S)
        self.store.execute("UPDATE chat_sessions SET status='ended', ended_at=?, end_reason=?, summary_json=? WHERE id=? AND status='active'",
                           (ts(end_at), reason, json.dumps(summ), row["id"]))
        self.p.monitor.record("chat_sessions_expired" if reason == "idle_timeout" else "chat_sessions_closed")
        return row["id"]

    # ------------------------------------------------------------------------------------------ public API
    def message(self, token, customer_id: str, text: str, channel: str = "web", session_id: str | None = None,
                client_id: str = "local") -> dict:
        pr = self.p.access.authorize(token, "chat:message", client_id, f"chat:{customer_id}")
        if not isinstance(customer_id, str) or not _CUST.match(customer_id):
            raise ValueError("customer_id must be 1-128 characters of letters, digits and . @ : + - _")
        if not isinstance(text, str):
            raise ValueError("text must be a string")
        S = self.settings()
        if session_id:
            row = self._row(session_id)
            if row is None or row["customer_id"] != customer_id:
                self.p.access.audit(pr.name, client_id, "chat.session_denied", f"chat:{customer_id}", "denied", {"session": session_id})
                raise Forbidden("session does not belong to this customer")
            channel = row["channel"]
        with self._lock(f"{customer_id}|{channel}"):
            now = self.p.clock.now()
            expired_prev, restored, prior = None, None, None
            row = self._active(customer_id, channel)
            if row and now - parse_ts(row["last_active"]) >= timedelta(minutes=S["session_idle_minutes"]):
                expired_prev = self._expire(row, now, S)
                row = None
            if row is None:
                prior = self._last_ended(customer_id, channel)
                st, restored_from = self._fresh_state(S), None
                if prior and prior["summary_json"]:
                    anchor = parse_ts(prior["last_active"] if S["restore_from"] == "last_activity" else prior["ended_at"])
                    if now - anchor <= timedelta(hours=S["restore_window_hours"]):
                        restored = json.loads(prior["summary_json"])
                        st = self._seed(restored, S)
                        restored_from = prior["id"]
                sid = self._create(customer_id, channel, now, restored_from, st)
                self.p.monitor.record("chat_sessions_started")
                self.p.monitor.record("chat_sessions_restored" if restored else "chat_sessions_fresh")
                row = self._row(sid)
                new = True
            else:
                st, new = json.loads(row["state_json"] or "{}"), False
            sid = row["id"]
            out = self._converse(st, text, S, customer_id, pr.name, restored if new else None)
            seq = row["turns"]
            mask = self.p.masker
            with self.store.tx() as cx:
                cx.execute("INSERT INTO chat_turns(session_id, seq, at, role, text_masked, language, intents_json, entities_json) VALUES(?,?,?,?,?,?,?,?)",
                           (sid, seq + 1, ts(now), "customer", mask(text)[:S["max_message_chars"]], out["language"],
                            json.dumps([i["intent"] for i in out["intents"]]), json.dumps([{"kind": e["kind"], "raw": e["raw"]} for e in out["entities"]])))
                cx.execute("INSERT INTO chat_turns(session_id, seq, at, role, text_masked, language) VALUES(?,?,?,?,?,?)",
                           (sid, seq + 2, ts(now), "bot", mask(out["reply"]), out["language"]))
                cx.execute("DELETE FROM chat_turns WHERE session_id=? AND seq<=?", (sid, seq + 2 - int(S["max_stored_turns"])))
                cx.execute("UPDATE chat_sessions SET last_active=?, language=?, preferred_language=?, state_json=?, turns=? WHERE id=?",
                           (ts(now), st.get("lang"), st.get("pref"), json.dumps(st), seq + 2, sid))
            self.p.monitor.record("chat_messages")
            out["session"] = {"id": sid, "status": "active", "turns": seq + 2, "new": new,
                              "restored_from": row["restored_from"] if new else None, "expired_previous": expired_prev}
            out["restored_summary"] = restored if new else None
            out.setdefault("slots", {k: st[k] for k in ("name", "orders", "focus", "products", "dates")})
            return out

    def end_session(self, token, session_id: str, customer_id: str | None = None, client_id: str = "local") -> dict:
        pr = self.p.access.authorize(token, "chat:message", client_id, f"chat:{session_id}")
        row = self._row(session_id)
        if row is None:
            raise KeyError(session_id)
        if customer_id is not None and row["customer_id"] != customer_id:
            raise Forbidden("session does not belong to this customer")
        with self._lock(f"{row['customer_id']}|{row['channel']}"):
            row = self._row(session_id)
            if row["status"] == "active":
                self._expire(row, self.p.clock.now(), self.settings(), reason="closed")
        self.p.access.audit(pr.name, client_id, "chat.close", session_id, "ok", {})
        return self.session(token, session_id, client_id=client_id) if self._can(token, "chat:read") else {"id": session_id, "status": "ended"}

    def _can(self, token, perm) -> bool:
        try:
            self.p.access.authorize(token, perm, "local", "chat")
            return True
        except Exception:  # noqa: BLE001
            return False

    def session(self, token, session_id: str, client_id: str = "local") -> dict:
        self.p.access.authorize(token, "chat:read", client_id, f"chat:{session_id}")
        row = self._row(session_id)
        if row is None:
            raise KeyError(session_id)
        turns = self.store.query("SELECT seq, at, role, text_masked, language FROM chat_turns WHERE session_id=? ORDER BY seq", (session_id,))
        return {"id": row["id"], "customer_id": row["customer_id"], "channel": row["channel"], "status": row["status"],
                "started_at": row["started_at"], "last_active": row["last_active"], "ended_at": row["ended_at"],
                "end_reason": row["end_reason"], "restored_from": row["restored_from"], "language": row["language"],
                "purged": bool(row["purged"]), "summary": json.loads(row["summary_json"]) if row["summary_json"] else None,
                "state": json.loads(row["state_json"] or "{}"), "turns": [dict(t) for t in turns]}

    def sessions(self, token, customer_id: str | None = None, status: str | None = None, client_id: str = "local") -> list[dict]:
        self.p.access.authorize(token, "chat:read", client_id, "chat")
        q, a = "SELECT id, customer_id, channel, status, started_at, last_active, ended_at, end_reason, restored_from, language, turns, purged FROM chat_sessions WHERE 1=1", []
        if customer_id:
            q += " AND customer_id=?"; a.append(customer_id)
        if status:
            q += " AND status=?"; a.append(status)
        return [dict(r) for r in self.store.query(q + " ORDER BY rowid", tuple(a))]

    def history(self, token, session_id: str, client_id: str = "local") -> list[dict]:
        s = self.session(token, session_id, client_id)
        return s["turns"][-int(self.settings()["context_turns"]):]

    def tick(self) -> dict:
        """Expire idle sessions and erase data that is past both the restore window and the purge age."""
        S, now = self.settings(), self.p.clock.now()
        expired = purged = 0
        cutoff = ts(now - timedelta(minutes=S["session_idle_minutes"]))
        for r in self.store.query("SELECT id, customer_id, channel FROM chat_sessions WHERE status='active' AND last_active<=?", (cutoff,)):
            with self._lock(f"{r['customer_id']}|{r['channel']}"):
                row = self._row(r["id"])
                if row["status"] == "active" and now - parse_ts(row["last_active"]) >= timedelta(minutes=S["session_idle_minutes"]):
                    self._expire(row, now, S)
                    expired += 1
        keep = timedelta(hours=max(S["restore_window_hours"], S["purge_expired_after_hours"]))
        for r in self.store.query("SELECT id, last_active, ended_at FROM chat_sessions WHERE status='ended' AND purged=0"):
            anchor = max(parse_ts(r["last_active"]), parse_ts(r["ended_at"]))
            if now - anchor > keep:
                with self.store.tx() as cx:
                    cx.execute("DELETE FROM chat_turns WHERE session_id=?", (r["id"],))
                    cx.execute("UPDATE chat_sessions SET purged=1, summary_json=NULL, state_json='{}' WHERE id=?", (r["id"],))
                purged += 1
        if purged:
            self.p.monitor.record("chat_purged", purged)
        return {"expired": expired, "purged": purged}

    # ------------------------------------------------------------------------------------------ state
    @staticmethod
    def _fresh_state(S) -> dict:
        return {"lang": None, "latin": False, "pref": None, "name": None, "orders": [], "focus": None, "locked": False,
                "products": [], "dates": [], "last_intent": None, "history": [], "pending": [], "streak": 0,
                "corrections": [], "langs": []}

    def _seed(self, summ: dict, S) -> dict:
        st = self._fresh_state(S)
        for k in ("name", "orders", "focus", "locked", "products", "dates", "latin"):
            if k in summ and summ[k] is not None:
                st[k] = summ[k]
        st["lang"], st["pref"] = summ.get("language"), summ.get("preferred_language")
        st["langs"] = list(summ.get("languages_used", []))
        st["history"] = [{"intent": t["intent"], "order": t.get("order"), "seq": 0} for t in summ.get("topics", [])]
        if st["history"]:
            st["last_intent"] = st["history"][-1]["intent"]
        if st["lang"] not in S["languages"]:
            st["lang"] = None
        if st["pref"] not in S["languages"]:
            st["pref"] = None
        return st

    # ------------------------------------------------------------------------------------------ core dialogue
    def _converse(self, st, text, S, customer_id, actor, restored, forced=None) -> dict:
        res = {"reply": "", "language": None, "languages_detected": [], "mixed": False, "intents": [], "entities": [], "clarification": None,
               "handoff": False, "confidence": {"language": None, "intent": None}, "truncated": False}
        text = text.strip()
        lang_now = st.get("lang") or S["default_language"]
        latin = st.get("latin", False)
        if len(text) > S["max_message_chars"]:
            res.update(reply=self._t(lang_now, "too_long", latin), language=lang_now)
            return res
        if not text:
            res.update(reply=self._t(lang_now, "empty", latin), language=lang_now)
            return res
        lex = nlu.get_lex(S["languages"], S["extra_keywords"] or None)
        an = nlu.analyze(text, lex, S["fuzzy"], prefer=(st.get("lang") or "", S["default_language"]))
        det = an["lang"]
        res["entities"] = [{k: v for k, v in e.items() if k in ("kind", "raw", "norm", "ambiguous")} for e in an["entities"]]
        res["languages_detected"] = [lg for lg, _ in det["langs"]]
        res["mixed"] = det["mixed"]
        res["confidence"]["language"] = det["conf"]
        enabled = set(S["languages"])
        thr_l, thr_i, margin = S["language_confidence_threshold"], S["intent_confidence_threshold"], S["intent_margin"]

        # -------- language resolution
        dl = det["lang"]
        unsupported = det["foreign"] >= 0.5 or (dl is not None and dl not in enabled and det["conf"] >= thr_l)
        mlang, ask_lang = None, False
        if forced:
            mlang = forced
        elif unsupported:
            mlang = lang_now
        elif st.get("pref") and an["switch"] is None:
            mlang = st["pref"]
        elif det["neutral"]:
            mlang = lang_now
        elif an["ling"] <= 2 and st.get("lang") and not (dl and dl != "en" and det["conf"] >= thr_l):
            mlang = st["lang"]
        elif dl in enabled and det["conf"] >= thr_l:
            mlang = dl
        elif st.get("lang") and S["sticky_language"]:
            mlang = st["lang"]
        else:
            confident = any(s["ranked"] and s["ranked"][0][1] >= thr_i for s in an["segments"])
            if confident or not an["ling"] or not det["unknown"] and not det["known"]:
                mlang = dl if dl in enabled else S["default_language"]
            else:
                ask_lang = True
                mlang = S["default_language"]
        if an["switch"] and an["switch"] != "auto" and an["switch"] not in enabled:
            res.update(reply=self._t(lang_now, "unsupported", latin, options=self._names(S)), language=lang_now)
            self.p.monitor.record("chat_clarifications")
            return res
        if unsupported and not forced:
            res.update(reply=self._t(lang_now, "unsupported", latin, options=self._names(S)), language=lang_now)
            return res
        if mlang == "hi":
            hi_latin = det["script"] == "latin" if (dl == "hi" or "hi" in an["detected"]) and not det["neutral"] else st.get("latin", False)
            latin = hi_latin
        elif mlang:
            latin = False
        if st.get("pref") is None and an["switch"] is None and mlang and mlang != st.get("lang") and st.get("lang"):
            self.p.monitor.record("chat_language_switches")

        # -------- explicit switch command
        switch_line = None
        if an["switch"]:
            ask_lang = False                                    # an explicit instruction answers the language question
            if an["switch"] == "auto":
                st["pref"] = None
                switch_line = ("lang_auto", {})
            else:
                st["pref"] = an["switch"]
                mlang = an["switch"]
                if mlang != "hi":
                    latin = False
                switch_line = ("lang_set", {"lang": L.NAMES[mlang]})
            self.p.monitor.record("chat_language_switches")
        if mlang and mlang not in st["langs"]:
            st["langs"].append(mlang)
        pending_lang = [p for p in st["pending"] if p["type"] == "language"]
        if pending_lang and not ask_lang:
            # the customer is answering "which language?"
            original = pending_lang[0]["text"]
            st["pending"] = [p for p in st["pending"] if p["type"] != "language"]
            chosen = an["switch"] if an["switch"] and an["switch"] != "auto" else (dl if dl in enabled and det["conf"] >= thr_l else None)
            if chosen:
                st["pref"] = chosen if an["switch"] else st.get("pref")
                st["lang"], st["latin"] = chosen, det["script"] == "latin" if chosen == "hi" else False
                again = self._converse(st, original, S, customer_id, actor, None, forced=chosen)
                again["entities"] = res["entities"] + [e for e in again["entities"] if e not in res["entities"]]
                return again
        res["language"] = mlang

        if self.p.injector.scan(text).flagged:
            res["reply"] = self._t(mlang or lang_now, "injection", latin)
            return res
        if switch_line and not any(s["ranked"] for s in an["segments"]) and not an["entities"]:
            st["lang"], st["latin"] = mlang, latin
            res["reply"] = self._t(mlang, switch_line[0], latin, **switch_line[1])
            return res
        if ask_lang:
            guess = dl if dl in enabled and dl != S["default_language"] else None
            lines = [self._t(S["default_language"], "ask_lang", False, options=self._names(S))]
            if guess:
                lines.append(self._t(guess, "ask_lang", False, options=self._names(S)))
            st["pending"] = [p for p in st["pending"] if p["type"] != "language"] + [{"type": "language", "text": text}]
            st["streak"] += 1
            self.p.monitor.record("chat_clarifications")
            res.update(reply="\n".join(lines), language=S["default_language"], clarification={"type": "language", "options": list(S["languages"])})
            return self._streak_check(res, st, S, mlang, latin)
        st["lang"], st["latin"] = mlang, latin
        t = lambda k, **kw: self._t(mlang, k, latin, **kw)

        lines: list[str] = []
        if restored and restored.get("topics"):
            topics = ", ".join(self._label(mlang, x["intent"], latin) + (self._t(mlang, "ctx_order", latin, v=x["order"]) if x.get("order") else "")
                               for x in restored["topics"][-3:])
            lines.append(t("welcome_back", name=st.get("name") or "", topics=topics))
        if switch_line:
            lines.append(t(switch_line[0], **switch_line[1]))

        # -------- corrections and slots
        ents = an["entities"]
        dropped: set[str] = set()
        new_pending: list[dict] = []
        new_corr = 0
        for kind in ("order_id", "date", "product", "name"):
            es = [e for e in ents if e["kind"] == kind]
            if not es:
                continue
            cur = {"order_id": st["orders"], "date": st["dates"], "product": st["products"], "name": [st["name"]] if st["name"] else []}[kind]
            neg = [e for e in es if e["negated"]]
            pos = [e for e in es if not e["negated"]]
            additive = bool(ADDITIVE & set(an["ctoks"]))
            trig = bool(cur) and (bool(neg) or (an["correction"] and not additive))
            if not trig:
                continue
            old = new = None
            if neg and pos:
                old, new = neg[0]["raw"], pos[-1]["raw"]
            elif neg:
                dropped.add(neg[0]["id"])
                new_pending.append({"type": "order_id" if kind == "order_id" else "value", "kind": kind, "requests": [],
                                    "old": neg[0]["raw"]})
                continue
            elif len(pos) >= 2:
                old = next((e["raw"] for e in pos if e["raw"] in cur), pos[0]["raw"])
                new = next(e["raw"] for e in reversed(pos) if e["raw"] != old)
            else:
                old, new = cur[-1], pos[0]["raw"]
            if old == new:
                continue
            for e in es:
                dropped.add(e["id"]) if e["raw"] != new else None
            if kind == "name":
                st["name"] = new
            else:
                lst = cur
                if old in lst:
                    lst[lst.index(old)] = new
                else:
                    lst.append(new)
                if kind == "order_id":
                    st["focus"], st["locked"] = new, True
                    for h in st["history"]:
                        if h.get("order") == old:
                            h["order"] = new
            st["corrections"].append({"kind": kind, "old": old, "new": new})
            new_corr += 1
            self.p.monitor.record("chat_corrections")
            fld = L.FIELD.get(mlang, L.FIELD["en"])[kind]
            lines.append(t("corrected_was", field=fld, new=new, old=old) if old else t("corrected", field=fld, new=new))
            dropped.update(e["id"] for e in pos if e["raw"] == new and kind != "order_id")
            if kind != "order_id":
                dropped.add(next(e["id"] for e in pos if e["raw"] == new))
        for e in ents:
            if e["id"] in dropped or e["negated"]:
                continue
            if e["kind"] == "name":
                st["name"] = e["raw"]
            elif e["kind"] == "product" and e["raw"] not in st["products"]:
                st["products"].append(e["raw"])
            elif e["kind"] == "date" and e["raw"] not in st["dates"]:
                st["dates"].append(e["raw"])
        own_orders = [e["raw"] for e in ents if e["kind"] == "order_id" and not e["negated"] and e["id"] not in dropped]

        corrected_now = new_corr > 0

        # -------- pending clarifications from earlier turns
        drafts: list[dict] = []
        resolved_any = False
        keep: list[dict] = []
        for item in st["pending"]:
            if item["type"] == "intent":
                chosen = self._resolve_intent(item, an, thr_i)
                if chosen:
                    resolved_any = True
                    for ch in chosen:
                        drafts.append({"intent": ch, "own": [], "product": None, "date": None, "ref": False, "order": item.get("order")})
                    continue
            elif item["type"] in ("order", "order_id", "value"):
                if item["type"] == "value":
                    # waiting for the correct value of something the customer said was wrong
                    cand = [e["raw"] for e in ents if e["kind"] == item["kind"] and not e["negated"]]
                    if cand:
                        resolved_any = True
                        lst = {"order_id": st["orders"], "date": st["dates"], "product": st["products"]}.get(item["kind"])
                        if lst is not None:
                            lst[lst.index(item["old"]) if item["old"] in lst else len(lst):len(lst) if item["old"] not in lst else lst.index(item["old"]) + 1] = [cand[-1]]
                        elif item["kind"] == "name":
                            st["name"] = cand[-1]
                        lines.append(t("corrected_was", field=L.FIELD.get(mlang, L.FIELD["en"])[item["kind"]], new=cand[-1], old=item["old"]))
                        continue
                else:
                    chosen = self._resolve_order(item, an, text, own_orders)
                    if chosen:
                        resolved_any = True
                        if item["type"] == "order_id" and item.get("old") and item["old"] in st["orders"]:
                            st["orders"][st["orders"].index(item["old"])] = chosen
                            lines.append(t("corrected_was", field=L.FIELD.get(mlang, L.FIELD["en"])["order_id"], new=chosen, old=item["old"]))
                        elif chosen not in st["orders"]:
                            st["orders"].append(chosen)
                        st["focus"], st["locked"] = chosen, True
                        own_orders = [o for o in own_orders if o != chosen]
                        for rq in item.get("requests", []):
                            drafts.append({**rq, "own": [chosen], "ref": False})
                        continue
            keep.append(item)
        st["pending"] = keep + new_pending

        # -------- requests from this message
        clar: list[dict] = []
        used_orders = bool(own_orders)
        for seg in an["segments"]:
            sents = [e for e in ents if e["id"] in seg["ents"] and e["id"] not in dropped and not e["negated"]]
            sown = [e["raw"] for e in sents if e["kind"] == "order_id"]
            prod = next((e["raw"] for e in sents if e["kind"] == "product"), None)
            dat = next((e["raw"] for e in sents if e["kind"] == "date"), None)
            ranked = seg["ranked"]
            if ranked:
                c1 = ranked[0][1]
                c2 = ranked[1][1] if len(ranked) > 1 else 0.0
                res["confidence"]["intent"] = c1
                if c1 >= thr_i and c1 - c2 >= margin:
                    drafts.append({"intent": ranked[0][0], "own": sown, "product": prod, "date": dat, "ref": True, "order": None})
                else:
                    close = [r[0] for r in ranked if r[1] >= c1 - margin][:3] if c1 >= thr_i else [ranked[0][0]]
                    opts = (close + [d for d in DEFAULT_OPTIONS if d not in close])[:3] if len(close) < 2 else close
                    clar.append({"type": "intent", "options": opts, "order": sown[-1] if sown else st["focus"], "own": sown})
            elif sown or prod or dat:
                if (sown or prod or dat) and st.get("last_intent") and not an["social"] and (an["ling"] <= 6):
                    drafts.append({"intent": st["last_intent"], "own": sown, "product": prod, "date": dat, "ref": True, "order": None})
                elif prod and not sown:
                    drafts.append({"intent": "product_info", "own": [], "product": prod, "date": dat, "ref": False, "order": None})
                elif an["ling"] and not an["social"] and not corrected_now:
                    clar.append({"type": "intent", "options": DEFAULT_OPTIONS[:3], "order": sown[-1] if sown else st["focus"], "own": sown})
            elif (an["anaphora"] or an["ordinal"] is not None) and st.get("last_intent") and seg["hi"] > seg["lo"] and not resolved_any:
                drafts.append({"intent": st["last_intent"], "own": [], "product": None, "date": None, "ref": True, "order": None})
        if not drafts and not clar and not resolved_any and not lines[len(lines):]:
            msg_social = an["social"]
            if not msg_social and an["ling"] and not any(e["kind"] == "name" for e in ents) and not switch_line:
                ans = self._kb(text, mlang, customer_id, actor, S) if an["ling"] >= 3 else None
                if ans:
                    drafts.append({"intent": "kb_question", "own": [], "product": None, "date": None, "ref": False, "order": None, "answer": ans})
                else:
                    clar.append({"type": "intent", "options": DEFAULT_OPTIONS[:3], "order": st["focus"], "own": []})
        uniq, seen = [], set()
        for d in drafts:
            key = (d["intent"], tuple(d.get("own") or ()), d.get("answer"))
            if key not in seen:
                seen.add(key); uniq.append(d)
        drafts = uniq
        if len(drafts) > S["max_requests_per_message"]:
            drafts, res["truncated"] = drafts[:S["max_requests_per_message"]], True
        if clar and drafts and any(d.get("order") is None and d["intent"] == "kb_question" for d in drafts):
            clar = []

        requests, order_asks = self._assign(drafts, st, an, own_orders if not drafts else [])
        for item in order_asks:
            st["pending"] = [p for p in st["pending"] if not (p["type"] == item["type"] and p.get("options") == item.get("options"))] + [item]
        for c in clar:
            st["pending"] = [p for p in st["pending"] if p["type"] != "intent"] + [c]

        # -------- compose
        reqs_out = []
        for rq in requests:
            r = self._fulfil(rq, st, mlang, latin)
            reqs_out.append((rq, r))
            st["history"].append({"intent": rq["intent"], "order": rq.get("order"), "seq": 0})
            st["last_intent"] = rq["intent"]
            if rq.get("order"):
                st["focus"] = rq["order"]
        st["history"] = st["history"][-30:]
        if len(reqs_out) > 1:
            lines.append(t("multi_intro", n=len(reqs_out)))
        for i, (rq, r) in enumerate(reqs_out, 1):
            lines.append((f"{i}. " if len(reqs_out) > 1 else "") + r)
            if rq["intent"] == "human_agent":
                res["handoff"] = True
        res["intents"] = [{"intent": rq["intent"], "order": rq.get("order"), "product": rq.get("product"), "date": rq.get("date"),
                           "confidence": res["confidence"]["intent"]} for rq, _ in reqs_out]
        ask_lines = []
        for item in order_asks:
            if item["type"] == "order":
                ask_lines.append(t("which_order", options=", ".join(item["options"])))
            else:
                ask_lines.append(t("ask_order"))
        for c in clar:
            ask_lines.append(t("ask_intent", options=" / ".join(self._label(mlang, o, latin) for o in c["options"])))
        if new_pending:
            ask_lines.append(t("correct_what") if not any(p["type"] == "order_id" for p in new_pending) else t("ask_order"))
        if not requests and not ask_lines and not any(it["type"] in ("intent", "order", "order_id", "value") for it in st["pending"]):
            soc = an["social"]
            name = st.get("name") or ""
            if soc.get("greeting") and not restored:
                lines.append(t("greet", name=name))
            elif soc.get("thanks"):
                lines.append(t("thanks"))
            elif soc.get("bye"):
                lines.append(t("bye", name=name))
            elif soc.get("affirm") or soc.get("deny"):
                lines.append(t("more"))
            elif any(e["kind"] == "name" for e in ents) and not lines:
                lines.append(t("greet", name=name))
            elif not lines:
                lines.append(t("more"))
        lines.extend(ask_lines)
        res["reply"] = "\n".join(lines)
        if ask_lines:
            self.p.monitor.record("chat_clarifications")
            first = (order_asks or clar or [{"type": "value", "options": []}])[0]
            res["clarification"] = {"type": first["type"], "options": first.get("options", [])}
            st["streak"] += 1
        else:
            st["streak"] = 0                                  # only consecutive clarifications count towards the hand-off
        res["language"] = mlang
        res["slots"] = {k: st[k] for k in ("name", "orders", "focus", "products", "dates")}
        return self._streak_check(res, st, S, mlang, latin)

    # ------------------------------------------------------------------------------------------ helpers
    def _streak_check(self, res, st, S, lang, latin):
        res.setdefault("slots", {k: st[k] for k in ("name", "orders", "focus", "products", "dates")})
        if st["streak"] > S["max_clarifications"]:
            res["reply"] = self._t(lang or S["default_language"], "unclear_handoff", latin)
            res["handoff"], res["clarification"] = True, None
            st["pending"], st["streak"] = [], 0
            self.p.monitor.record("chat_handoffs")
        return res

    def _kb(self, text, lang, customer_id, actor, S):
        try:
            if self.knowledge:
                return self.knowledge(text, lang, customer_id)
            r = self.p.answer_question(text, actor, "chat")
            if r and not r.get("escalated") and r.get("text"):
                return r["text"]
        except Exception:  # noqa: BLE001 - the dialogue layer must keep working without the KB
            return None
        return None

    def _resolve_intent(self, item, an, thr):
        opts = item["options"]
        both = bool(BOTH & set(an["ctoks"]))
        for seg in an["segments"]:
            hit = [r[0] for r in seg["ranked"] if r[1] >= thr]
            if hit:
                inside = [h for h in hit if h in opts]
                if inside:
                    return opts if both else [inside[0]]
                return None          # a different, confident request: treat as a new message
        if both:
            return opts
        if an["ordinal"] in (0, 1, -1) and len(opts) >= (2 if an["ordinal"] == 1 else 1):
            return [opts[an["ordinal"]]]
        toks = [t for t in an["ctoks"] if t.isdigit()]
        if len(toks) == 1 and 1 <= int(toks[0]) <= len(opts) and an["ling"] <= 1:
            return [opts[int(toks[0]) - 1]]
        return None

    def _resolve_order(self, item, an, text, own_orders):
        if own_orders:
            return own_orders[-1]
        opts = item.get("options") or []
        m = _BARE_ORDER.search(text)
        if m and (an["ling"] <= 4):
            return m.group(0)
        if an["ordinal"] in (0, 1, -1) and opts:
            try:
                return opts[an["ordinal"]]
            except IndexError:
                return None
        return None

    def _assign(self, drafts, st, an, leftover):
        """Attach orders to drafts; returns (ready requests, clarification items for missing/ambiguous orders)."""
        ready, asks, waiting = [], [], []
        orders = list(st["orders"])
        for own in leftover:
            if own not in orders:
                orders.append(own)
        # orders mentioned in this message become part of the context
        for o in an and [e["raw"] for e in an["entities"] if e["kind"] == "order_id" and not e["negated"]]:
            if o not in st["orders"]:
                st["orders"].append(o)
        orders = list(st["orders"])
        msg_orders = [e["raw"] for e in an["entities"] if e["kind"] == "order_id" and not e["negated"] and e["raw"] in orders]
        if len(set(msg_orders)) == 1:
            st["focus"], st["locked"] = msg_orders[0], True
        elif len(set(msg_orders)) >= 2:
            st["focus"], st["locked"] = msg_orders[-1], False
        for d in drafts:
            if d["intent"] not in ORDER_INTENTS:
                d.setdefault("order", None)
                ready.append(d)
                continue
            if d["own"]:
                for o in dict.fromkeys(d["own"]):
                    ready.append({**d, "order": o, "own": [o]})
                continue
            order, opts = None, None
            focus = st.get("focus")
            if d.get("ref") and an["ordinal"] is not None:
                ordn = an["ordinal"]
                if ordn == "other":
                    cands = [o for o in orders if o != focus]
                    if len(cands) == 1:
                        order = cands[0]
                    elif len(cands) > 1:
                        opts = cands[-4:]
                elif ordn == 1 and len(orders) > 1:
                    order = orders[1]
                elif ordn == -1 and orders:
                    order = orders[-1]
                elif ordn == 0 and orders:
                    order = orders[0]
                else:
                    opts = orders[-4:] or None
            elif focus and (st.get("locked") or len(orders) == 1):
                order = focus
            elif len(orders) >= 2:
                opts = orders[-4:]
            elif len(orders) == 1:
                order = orders[0]
            if order:
                ready.append({**d, "order": order})
                st["focus"] = order
            else:
                waiting.append((d, opts))
        by_opts: dict[tuple, list] = {}
        for d, opts in waiting:
            by_opts.setdefault(tuple(opts or ()), []).append({k: d[k] for k in ("intent", "product", "date")} | {"order": None})
        for opts, rqs in by_opts.items():
            asks.append({"type": "order" if opts else "order_id", "options": list(opts), "requests": rqs})
        return ready, asks

    def _fulfil(self, rq, st, lang, latin) -> str:
        if rq["intent"] == "kb_question":
            return rq.get("answer") or self._t(lang, "kb_unsure", latin)
        if rq["intent"] == "human_agent":
            self.p.monitor.record("chat_handoffs")
            return self._t(lang, "handoff", latin)
        if self.fulfil:
            try:
                out = self.fulfil(rq["intent"], {k: st[k] for k in ("name", "orders", "focus", "products", "dates")} | {"order": rq.get("order")}, lang, st)
                if out:
                    return out
            except Exception:  # noqa: BLE001 - fall back to the acknowledgement
                pass
        ctx = ""
        if rq.get("order"):
            ctx += self._t(lang, "ctx_order", latin, v=rq["order"])
        if rq.get("product"):
            ctx += self._t(lang, "ctx_product", latin, v=rq["product"])
        if rq.get("date"):
            ctx += self._t(lang, "ctx_date", latin, v=rq["date"])
        return self._t(lang, "ack", latin, label=self._label(lang, rq["intent"], latin), ctx=ctx) + " " + self._t(lang, "working", latin)
