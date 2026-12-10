"""Tenant-bound data access. Every statement carries `org_id = :org`; `Tenant.q` refuses SQL without it."""
from __future__ import annotations

import csv
import io
import json
import re
import secrets
from datetime import timedelta

from ..textproc import BM25Index, chunk_text, tokenize
from ..timeutil import parse_ts, ts
from . import rules as R
from .core import ROLE_PERMS, Conflict, Forbidden, NotFound, PlatformError, hash_password, validate_password

_EMAIL = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,190}\.[^@\s]{2,}$")
CONV_STATUSES = {"ai", "waiting_human", "human", "resolved", "closed"}
TICKET_STATUSES = {"open", "in_progress", "waiting_customer", "resolved", "closed"}
PRIORITIES = ["low", "normal", "high", "urgent"]
_COLS: dict[str, set] = {}


def stem_text(text: str) -> str:
    """Light suffix stripping so 'returned' matches 'return' and 'refunds' matches 'refund' (BM25 is lexical)."""
    out = []
    for w in tokenize(text):
        for suf in ("ing", "ed", "es", "s"):
            if w.endswith(suf) and len(w) - len(suf) >= 4:
                w = w[: -len(suf)]
                break
        out.append(w)
    return " ".join(out)


def _mask_email(e):
    if not e or "@" not in e:
        return e
    a, b = e.split("@", 1)
    return a[:1] + "***@" + b


def _mask_phone(p):
    return ("*" * max(len(p) - 4, 0) + p[-4:]) if p else p


class Tenant:
    def __init__(self, plat, org_id: str):
        self.plat, self.org_id, self.store = plat, org_id, plat.store
        self.users, self.commerce, self.convs = Users(self), Commerce(self), Conversations(self)
        self.tickets, self.actions, self.kb = Tickets(self), Actions(self), Knowledge(self)
        self.config, self.usage, self.analytics = AIConfig(self), Usage(self), Analytics(self)

    # ---- guarded primitives
    def q(self, sql: str, **p) -> list[dict]:
        assert ":org" in sql and "org_id" in sql, "tenant queries must be scoped by org_id"
        return self.store.query(sql, {**p, "org": self.org_id})

    def one(self, sql: str, **p) -> dict | None:
        r = self.q(sql, **p)
        return r[0] if r else None

    def ex(self, sql: str, **p):
        assert ":org" in sql and "org_id" in sql, "tenant statements must be scoped by org_id"
        return self.store.execute(sql, {**p, "org": self.org_id})

    def now(self):
        return self.plat.now()

    def stamp(self):
        return ts(self.plat.now())

    def new_id(self, prefix: str) -> str:
        return f"{prefix}_{secrets.token_hex(6)}"

    def _cols(self, table):
        if table not in _COLS:
            _COLS[table] = {r["name"] for r in self.store.query(f"PRAGMA table_info({table})")}
        return _COLS[table]

    def insert(self, table: str, **row) -> dict:
        row["org_id"] = self.org_id
        bad = set(row) - self._cols(table)
        assert not bad, f"unknown columns {bad}"
        self.store.execute(f"INSERT INTO {table}({','.join(row)}) VALUES({','.join(':' + k for k in row)})", row)
        return row

    def update(self, table: str, id_: str, **fields) -> None:
        if not fields:
            return
        assert not (set(fields) - self._cols(table)), "unknown columns"
        sets = ",".join(f"{k}=:{k}" for k in fields)
        self.ex(f"UPDATE {table} SET {sets} WHERE id=:id AND org_id=:org", id=id_, **fields)

    def get(self, table: str, id_: str) -> dict | None:
        return self.one(f"SELECT * FROM {table} WHERE id=:id AND org_id=:org", id=id_)

    def counter(self, name: str) -> int:
        with self.store.tx() as cx:
            cx.execute("INSERT OR IGNORE INTO p_counters(org_id, name, value) VALUES(?,?,0)", (self.org_id, name))
            cx.execute("UPDATE p_counters SET value=value+1 WHERE org_id=? AND name=?", (self.org_id, name))
            return cx.execute("SELECT value FROM p_counters WHERE org_id=? AND name=?", (self.org_id, name)).fetchone()[0]

    def audit(self, principal, action, resource="-", outcome="ok", detail=None, ip="-"):
        who = principal.user_id or principal.customer_id or "system" if principal else "system"
        self.plat.audit(self.org_id, who, getattr(principal, "role", None) or getattr(principal, "kind", "system"), action, resource, outcome, detail, ip)

    def audit_list(self, page=1, per=50, action=None) -> dict:
        where, p = "org_id=:org", {}
        if action:
            where += " AND action LIKE :a"
            p["a"] = action.replace("%", "") + "%"
        res = self.page("id, at, actor, role, action, resource, outcome, detail_json, ip", "p_audit", where, "id DESC", page, per, **p)
        for r in res["items"]:
            r["detail"] = json.loads(r.pop("detail_json") or "{}")
        return res

    def page(self, select: str, frm: str, where: str, order: str, page: int, per: int, **p) -> dict:
        per = max(1, min(int(per or 25), 100))
        page = max(1, int(page or 1))
        total = self.one(f"SELECT COUNT(*) AS n FROM {frm} WHERE {where}", **p)["n"]
        rows = self.q(f"SELECT {select} FROM {frm} WHERE {where} ORDER BY {order} LIMIT {per} OFFSET {(page - 1) * per}", **p)
        return {"items": rows, "total": total, "page": page, "per_page": per}


# ======================================================================================== users
class Users:
    def __init__(self, t): self.t = t

    def create(self, email, name, role, password) -> dict:
        t = self.t
        if role not in ROLE_PERMS:
            raise PlatformError(f"role must be one of {sorted(ROLE_PERMS)}", "invalid_role")
        if not isinstance(email, str) or not _EMAIL.match(email):
            raise PlatformError("valid email required", "invalid_email")
        validate_password(password)
        if t.one("SELECT 1 FROM p_users WHERE org_id=:org AND email=:e", e=email.lower()):
            raise Conflict("a user with this email already exists", "email_taken")
        uid = t.new_id("usr")
        t.insert("p_users", id=uid, email=email.lower(), name=(name or "")[:120], role=role, pw_hash=hash_password(password), created_at=t.stamp())
        return {"id": uid, "email": email.lower(), "name": name, "role": role, "status": "active"}

    def list(self) -> list[dict]:
        return self.t.q("SELECT id, email, name, role, status, created_at, last_login FROM p_users WHERE org_id=:org ORDER BY created_at")

    def update(self, user_id, role=None, status=None, name=None, password=None) -> dict:
        t = self.t
        u = t.get("p_users", user_id)
        if not u:
            raise NotFound("user not found")
        f = {}
        if role is not None:
            if role not in ROLE_PERMS:
                raise PlatformError("invalid role", "invalid_role")
            f["role"] = role
        if status is not None:
            if status not in ("active", "disabled"):
                raise PlatformError("status must be active or disabled")
            f["status"] = status
        if name is not None:
            f["name"] = name[:120]
        if password is not None:
            validate_password(password)
            f["pw_hash"] = hash_password(password)
        if u["role"] == "owner" and (f.get("role", "owner") != "owner" or f.get("status", "active") != "active"):
            if t.one("SELECT COUNT(*) AS n FROM p_users WHERE org_id=:org AND role='owner' AND status='active'")["n"] <= 1:
                raise Conflict("the last active owner cannot be demoted or disabled", "last_owner")
        t.update("p_users", user_id, **f)
        if f.get("status") == "disabled" or "pw_hash" in f:
            t.ex("UPDATE p_sessions SET revoked=1 WHERE user_id=:u AND org_id=:org", u=user_id)
        return {k: v for k, v in t.get("p_users", user_id).items() if k != "pw_hash"}


# ======================================================================================== commerce
class Commerce:
    def __init__(self, t): self.t = t

    def guest(self, name=None) -> dict:
        t = self.t
        cid = t.new_id("cus")
        t.insert("p_customers", id=cid, external_id=f"guest:{cid}", name=(name or "Guest")[:80], created_at=t.stamp())
        return t.get("p_customers", cid)

    def verify_customer(self, email: str, order_number: str) -> dict | None:
        t = self.t
        return t.one("SELECT c.* FROM p_customers c JOIN p_orders o ON o.customer_id=c.id AND o.org_id=c.org_id "
                     "WHERE c.org_id=:org AND lower(c.email)=:e AND o.number=:n", e=str(email).strip().lower(), n=str(order_number).strip())

    # -- imports (the integration surface: push from the merchant's store/OMS)
    def import_products(self, rows: list[dict]) -> dict:
        t, ok, errs = self.t, 0, []
        for i, r in enumerate(rows):
            try:
                sku, name = str(r["sku"]).strip(), str(r["name"]).strip()
                price = int(r.get("price_cents", 0))
                if not sku or not name or price < 0:
                    raise ValueError("sku, name and a non-negative price_cents are required")
                ex = t.one("SELECT id FROM p_products WHERE org_id=:org AND sku=:s", s=sku)
                vals = dict(name=name, description=str(r.get("description", ""))[:2000], category=r.get("category"), price_cents=price,
                            currency=r.get("currency", "INR"), stock=int(r.get("stock", 0)), active=1 if r.get("active", True) else 0)
                if ex:
                    t.update("p_products", ex["id"], **vals)
                else:
                    t.insert("p_products", id=t.new_id("prd"), sku=sku, **vals)
                ok += 1
            except (KeyError, ValueError, TypeError) as e:
                errs.append({"row": i, "error": str(e)})
        return {"imported": ok, "errors": errs}

    def import_customers(self, rows: list[dict]) -> dict:
        t, ok, errs = self.t, 0, []
        for i, r in enumerate(rows):
            try:
                email = str(r["email"]).strip().lower()
                if not _EMAIL.match(email):
                    raise ValueError("invalid email")
                ex = t.one("SELECT id FROM p_customers WHERE org_id=:org AND email=:e", e=email)
                vals = dict(name=str(r.get("name", ""))[:120], phone=str(r.get("phone", ""))[:30] or None, external_id=r.get("external_id"))
                if ex:
                    t.update("p_customers", ex["id"], **vals)
                else:
                    t.insert("p_customers", id=t.new_id("cus"), email=email, created_at=t.stamp(), **vals)
                ok += 1
            except (KeyError, ValueError, TypeError) as e:
                errs.append({"row": i, "error": str(e)})
        return {"imported": ok, "errors": errs}

    def import_orders(self, rows: list[dict]) -> dict:
        t, ok, errs = self.t, 0, []
        for i, r in enumerate(rows):
            try:
                num = str(r["number"]).strip()
                cust = t.one("SELECT id FROM p_customers WHERE org_id=:org AND lower(email)=:e", e=str(r["customer_email"]).strip().lower())
                if not cust:
                    raise ValueError("unknown customer_email (import customers first)")
                status = r.get("status", "placed")
                if status not in ("placed", "processing", "shipped", "out_for_delivery", "delivered", "cancelled", "returned"):
                    raise ValueError(f"invalid status {status!r}")
                items = r.get("items") or []
                total = int(r["total_cents"])
                with t.store.tx():
                    ex = t.one("SELECT id FROM p_orders WHERE org_id=:org AND number=:n", n=num)
                    vals = dict(customer_id=cust["id"], status=status, payment_status=r.get("payment_status", "paid"), total_cents=total,
                                currency=r.get("currency", "INR"), placed_at=r.get("placed_at") or t.stamp(), delivered_at=r.get("delivered_at"))
                    if ex:
                        oid = ex["id"]
                        t.update("p_orders", oid, **vals)
                        t.ex("DELETE FROM p_order_items WHERE order_id=:o AND org_id=:org", o=oid)
                    else:
                        oid = t.new_id("ord")
                        t.insert("p_orders", id=oid, number=num, **vals)
                    for it in items:
                        prod = t.one("SELECT id FROM p_products WHERE org_id=:org AND sku=:s", s=str(it.get("sku")))
                        t.insert("p_order_items", id=t.new_id("itm"), order_id=oid, product_id=prod["id"] if prod else None, sku=it.get("sku"),
                                 name=str(it.get("name", it.get("sku", "")))[:200], qty=int(it.get("qty", 1)), price_cents=int(it.get("price_cents", 0)))
                    sh = r.get("shipment")
                    if sh:
                        t.ex("DELETE FROM p_shipments WHERE order_id=:o AND org_id=:org", o=oid)
                        t.insert("p_shipments", id=t.new_id("shp"), order_id=oid, carrier=sh.get("carrier"), tracking_no=sh.get("tracking_no"),
                                 status=sh.get("status"), eta=sh.get("eta"), events_json=json.dumps(sh.get("events", [])))
                ok += 1
            except (KeyError, ValueError, TypeError) as e:
                errs.append({"row": i, "error": f"{type(e).__name__}: {e}"})
        return {"imported": ok, "errors": errs}

    # -- reads
    def order(self, number: str, customer_id: str | None = None) -> dict | None:
        t = self.t
        where, p = "o.org_id=:org AND o.number=:n", {"n": str(number).strip()}
        if customer_id:
            where += " AND o.customer_id=:c"
            p["c"] = customer_id
        o = t.one(f"SELECT o.* FROM p_orders o WHERE {where}", **p)
        if not o:
            return None
        o["items"] = t.q("SELECT sku, name, qty, price_cents FROM p_order_items WHERE order_id=:o AND org_id=:org", o=o["id"])
        sh = t.one("SELECT carrier, tracking_no, status, eta, events_json FROM p_shipments WHERE order_id=:o AND org_id=:org", o=o["id"])
        if sh:
            sh["events"] = json.loads(sh.pop("events_json") or "[]")
        o["shipment"] = sh
        return o

    def orders_for(self, customer_id: str, limit=50) -> list[dict]:
        rows = self.t.q("SELECT number, status, payment_status, total_cents, currency, placed_at, delivered_at FROM p_orders "
                        "WHERE org_id=:org AND customer_id=:c ORDER BY placed_at DESC LIMIT :l", c=customer_id, l=limit)
        return rows

    def search_products(self, text: str, limit=5) -> list[dict]:
        words = [w for w in re.findall(r"\w+", text.lower()) if len(w) > 2][:6]
        if not words:
            return []
        rows = self.t.q("SELECT sku, name, description, category, price_cents, currency, stock FROM p_products WHERE org_id=:org AND active=1")
        scored = []
        for r in rows:
            hay = f"{r['name']} {r['category'] or ''} {r['description'] or ''}".lower()
            s = sum((3 if w in r["name"].lower() else 1) for w in words if w in hay)
            if s:
                scored.append((s, r))
        scored.sort(key=lambda x: (-x[0], x[1]["name"]))
        return [r for _, r in scored[:limit]]

    def customers(self, q=None, page=1, per=25, pii=False) -> dict:
        where, p = "org_id=:org AND (external_id IS NULL OR external_id NOT LIKE 'guest:%')", {}
        if q:
            where += " AND (lower(name) LIKE :q OR lower(email) LIKE :q OR id=:id)"
            p.update(q=f"%{q.lower()}%", id=q)
        res = self.t.page("id, name, email, phone, created_at", "p_customers", where, "created_at DESC", page, per, **p)
        for r in res["items"]:
            if not pii:
                r["email"], r["phone"] = _mask_email(r["email"]), _mask_phone(r["phone"])
        return res

    def customer_profile(self, cid: str, pii=False) -> dict:
        t = self.t
        c = t.get("p_customers", cid)
        if not c:
            raise NotFound("customer not found")
        c = {k: c[k] for k in ("id", "name", "email", "phone", "notes", "created_at")}
        if not pii:
            c["email"], c["phone"] = _mask_email(c["email"]), _mask_phone(c["phone"])
        c["orders"] = self.orders_for(cid)
        c["conversations"] = t.q("SELECT id, subject, status, topic, csat, created_at, updated_at FROM p_conversations WHERE org_id=:org AND customer_id=:c ORDER BY updated_at DESC LIMIT 50", c=cid)
        c["tickets"] = t.q("SELECT id, number, subject, category, priority, status, due_at, created_at FROM p_tickets WHERE org_id=:org AND customer_id=:c ORDER BY created_at DESC LIMIT 50", c=cid)
        c["complaints"] = [x for x in c["tickets"] if x["category"] in ("complaint", "damaged", "delivery", "refund", "payment")]
        return c

    def products(self, q=None, page=1, per=25) -> dict:
        where, p = "org_id=:org", {}
        if q:
            where += " AND (lower(name) LIKE :q OR lower(sku) LIKE :q)"
            p["q"] = f"%{q.lower()}%"
        return self.t.page("sku, name, category, price_cents, currency, stock, active", "p_products", where, "name", page, per, **p)

    def orders(self, status=None, page=1, per=25) -> dict:
        where, p = "o.org_id=:org", {}
        if status:
            where += " AND o.status=:s"
            p["s"] = status
        return self.t.page("o.number, o.status, o.payment_status, o.total_cents, o.currency, o.placed_at, c.name AS customer, o.customer_id",
                           "p_orders o JOIN p_customers c ON c.id=o.customer_id AND c.org_id=o.org_id", where, "o.placed_at DESC", page, per, **p)


# ======================================================================================== conversations
class Conversations:
    def __init__(self, t): self.t = t

    def create(self, customer_id: str, channel="web", subject=None) -> dict:
        t = self.t
        cid = t.new_id("cnv")
        now = t.stamp()
        t.insert("p_conversations", id=cid, customer_id=customer_id, channel=channel, status="ai", subject=(subject or "")[:200] or None,
                 created_at=now, updated_at=now)
        t.plat.bus.publish(t.org_id, {"type": "conversation.created", "conversation_id": cid})
        return t.get("p_conversations", cid)

    def get(self, conv_id: str, customer_id: str | None = None) -> dict:
        c = self.t.get("p_conversations", conv_id)
        if not c or (customer_id and c["customer_id"] != customer_id):
            raise NotFound("conversation not found")
        return c

    def add_message(self, conv_id: str, role: str, text: str, author_id=None, meta=None) -> dict:
        t = self.t
        with t.store.tx() as cx:
            seq = cx.execute("SELECT COALESCE(MAX(seq),0)+1 FROM p_messages WHERE org_id=? AND conversation_id=?", (t.org_id, conv_id)).fetchone()[0]
            mid = t.new_id("msg")
            now = t.stamp()
            cx.execute("INSERT INTO p_messages(id, org_id, conversation_id, seq, role, author_id, text, meta_json, created_at) VALUES(?,?,?,?,?,?,?,?,?)",
                       (mid, t.org_id, conv_id, seq, role, author_id, text, json.dumps(meta or {}), now))
            cx.execute("UPDATE p_conversations SET updated_at=? WHERE id=? AND org_id=?", (now, conv_id, t.org_id))
            if role == "customer":
                cx.execute("UPDATE p_conversations SET last_customer_at=? WHERE id=? AND org_id=?", (now, conv_id, t.org_id))
            elif role in ("ai", "agent") and not (meta or {}).get("greeting"):
                row = cx.execute("SELECT first_response_ms, last_customer_at, created_at FROM p_conversations WHERE id=? AND org_id=?", (conv_id, t.org_id)).fetchone()
                if row and row[0] is None:
                    start = row[1] or row[2]                  # response time = reply latency to the customer's message
                    ms = int((parse_ts(now) - parse_ts(start)).total_seconds() * 1000)
                    cx.execute("UPDATE p_conversations SET first_response_ms=? WHERE id=? AND org_id=?", (ms, conv_id, t.org_id))
        m = {"id": mid, "conversation_id": conv_id, "seq": seq, "role": role, "author_id": author_id, "text": text, "meta": meta or {}, "created_at": now}
        t.plat.bus.publish(t.org_id, {"type": "message", "conversation_id": conv_id, "internal": role == "note", "message": m})
        return m

    def messages(self, conv_id: str, after=0, internal=False, limit=500) -> list[dict]:
        sql = "SELECT id, seq, role, author_id, text, meta_json, created_at FROM p_messages WHERE org_id=:org AND conversation_id=:c AND seq>:a"
        if not internal:
            sql += " AND role!='note'"
        rows = self.t.q(sql + " ORDER BY seq LIMIT :l", c=conv_id, a=after, l=limit)
        for r in rows:
            r["meta"] = json.loads(r.pop("meta_json") or "{}")
        return rows

    def history(self, conv_id: str, n=20) -> list[dict]:
        rows = [m for m in self.messages(conv_id) if m["role"] in ("customer", "ai", "agent")]
        return rows[-n:]

    def list(self, status=None, assignee=None, q=None, customer_id=None, escalated=None, page=1, per=25) -> dict:
        where, p = "c.org_id=:org", {}
        for col, val in (("c.status", status), ("c.assignee_id", assignee), ("c.customer_id", customer_id)):
            if val:
                where += f" AND {col}=:{col.split('.')[1]}"
                p[col.split(".")[1]] = val
        if escalated is not None:
            where += " AND c.handed_off=:esc"
            p["esc"] = 1 if escalated else 0
        if q:
            where += (" AND (lower(c.subject) LIKE :q OR lower(cu.name) LIKE :q OR c.id=:cid OR EXISTS (SELECT 1 FROM p_messages m "
                      "WHERE m.org_id=c.org_id AND m.conversation_id=c.id AND m.role!='note' AND lower(m.text) LIKE :q))")
            p.update(q=f"%{q.lower()}%", cid=q)
        return self.t.page("c.id, c.subject, c.status, c.assignee_id, c.handed_off, c.topic, c.csat, c.language, c.channel, c.created_at, c.updated_at, "
                           "c.customer_id, cu.name AS customer_name, (SELECT text FROM p_messages m WHERE m.org_id=c.org_id AND m.conversation_id=c.id "
                           "AND m.role!='note' ORDER BY seq DESC LIMIT 1) AS last_message",
                           "p_conversations c LEFT JOIN p_customers cu ON cu.id=c.customer_id AND cu.org_id=c.org_id", where,
                           "c.updated_at DESC", page, per, **p)

    def set_status(self, conv_id: str, status: str, user_id=None) -> dict:
        t = self.t
        if status not in CONV_STATUSES:
            raise PlatformError(f"status must be one of {sorted(CONV_STATUSES)}", "invalid_status")
        c = self.get(conv_id)
        f = {"status": status, "updated_at": t.stamp()}
        if status in ("resolved", "closed"):
            f["resolved_at"] = t.stamp()
        t.update("p_conversations", conv_id, **f)
        self.add_message(conv_id, "system", f"Conversation marked {status.replace('_', ' ')}", author_id=user_id, meta={"event": "status", "status": status})
        t.plat.bus.publish(t.org_id, {"type": "conversation.updated", "conversation_id": conv_id, "status": status})
        return t.get("p_conversations", conv_id)

    def request_handoff(self, conv_id: str, reason: str) -> dict:
        t = self.t
        c = self.get(conv_id)
        if c["status"] in ("waiting_human", "human"):
            return c
        t.update("p_conversations", conv_id, status="waiting_human", handed_off=1, updated_at=t.stamp())
        self.add_message(conv_id, "system", "Handoff to a human agent requested", meta={"event": "handoff", "reason": reason})
        t.plat.bus.publish(t.org_id, {"type": "handoff", "conversation_id": conv_id, "reason": reason})
        return t.get("p_conversations", conv_id)

    def assign(self, conv_id: str, assignee_id: str | None, by: str) -> dict:
        t = self.t
        self.get(conv_id)
        if assignee_id:
            u = t.get("p_users", assignee_id)
            if not u or u["status"] != "active" or u["role"] not in ("owner", "admin", "agent"):
                raise PlatformError("assignee must be an active agent", "invalid_assignee")
        t.update("p_conversations", conv_id, assignee_id=assignee_id, updated_at=t.stamp())
        self.add_message(conv_id, "system", "Conversation assigned" if assignee_id else "Conversation unassigned", author_id=by,
                         meta={"event": "assign", "assignee_id": assignee_id})
        t.plat.bus.publish(t.org_id, {"type": "conversation.updated", "conversation_id": conv_id})
        return t.get("p_conversations", conv_id)

    def take_over(self, conv_id: str, user_id: str) -> dict:
        t = self.t
        c = self.get(conv_id)
        if c["status"] in ("resolved", "closed"):
            raise Conflict("conversation is already resolved; reopen it first", "conversation_closed")
        t.update("p_conversations", conv_id, status="human", assignee_id=user_id, handed_off=1, updated_at=t.stamp())
        self.add_message(conv_id, "system", "A human agent has joined the conversation", author_id=user_id, meta={"event": "takeover"})
        t.plat.bus.publish(t.org_id, {"type": "conversation.updated", "conversation_id": conv_id})
        return t.get("p_conversations", conv_id)

    def release(self, conv_id: str, user_id: str) -> dict:
        """Hand a conversation back to the AI."""
        t = self.t
        c = self.get(conv_id)
        if c["status"] in ("resolved", "closed"):
            raise Conflict("conversation is resolved; reopen it first", "conversation_closed")
        t.update("p_conversations", conv_id, status="ai", assignee_id=None, updated_at=t.stamp())
        self.add_message(conv_id, "system", "The conversation was returned to the AI assistant", author_id=user_id, meta={"event": "release"})
        t.plat.bus.publish(t.org_id, {"type": "conversation.updated", "conversation_id": conv_id})
        return t.get("p_conversations", conv_id)

    def for_customer(self, customer_id: str) -> list[dict]:
        return self.t.q("SELECT id, subject, status, topic, csat, created_at, updated_at, (SELECT text FROM p_messages m WHERE m.org_id=c.org_id AND "
                        "m.conversation_id=c.id AND m.role IN ('customer','ai','agent') ORDER BY seq DESC LIMIT 1) AS last_message "
                        "FROM p_conversations c WHERE org_id=:org AND customer_id=:c ORDER BY updated_at DESC LIMIT 50", c=customer_id)

    def csat(self, conv_id: str, rating: int, comment: str | None, customer_id: str) -> dict:
        t = self.t
        self.get(conv_id, customer_id)
        if not isinstance(rating, int) or not 1 <= rating <= 5:
            raise PlatformError("rating must be an integer from 1 to 5", "invalid_rating")
        t.update("p_conversations", conv_id, csat=rating)
        t.insert("p_feedback", id=t.new_id("fbk"), conversation_id=conv_id, kind="csat", rating=rating, comment=(comment or "")[:1000], created_at=t.stamp())
        return {"ok": True}

    def message_feedback(self, conv_id: str, message_id: str, up: bool, comment: str | None, customer_id: str) -> dict:
        t = self.t
        self.get(conv_id, customer_id)
        if not t.one("SELECT 1 FROM p_messages WHERE org_id=:org AND id=:m AND conversation_id=:c", m=message_id, c=conv_id):
            raise NotFound("message not found")
        t.insert("p_feedback", id=t.new_id("fbk"), conversation_id=conv_id, message_id=message_id, kind="message", rating=1 if up else -1,
                 comment=(comment or "")[:1000], created_at=t.stamp())
        return {"ok": True}


# ======================================================================================== tickets
class Tickets:
    def __init__(self, t): self.t = t

    def create(self, subject, description, category="other", priority="normal", customer_id=None, conversation_id=None, order_number=None,
               created_by=None) -> dict:
        t = self.t
        if not subject or not str(subject).strip():
            raise PlatformError("subject is required")
        if priority not in PRIORITIES:
            raise PlatformError(f"priority must be one of {PRIORITIES}", "invalid_priority")
        order_id = None
        if order_number:
            o = t.commerce.order(order_number, customer_id)
            if not o:
                raise NotFound("order not found for this customer")
            order_id = o["id"]
        if conversation_id:
            t.convs.get(conversation_id, customer_id if created_by is None else None)
        rules = t.config.get()["rules"]
        tid = t.new_id("tkt")
        now = t.now()
        t.insert("p_tickets", id=tid, number=t.counter("ticket"), customer_id=customer_id, conversation_id=conversation_id, order_id=order_id,
                 subject=str(subject).strip()[:200], description=(description or "")[:4000], category=(category or "other")[:40], priority=priority,
                 due_at=ts(now + timedelta(hours=rules["sla_hours"][priority])), created_at=ts(now), updated_at=ts(now), created_by=created_by)
        t.plat.bus.publish(t.org_id, {"type": "ticket.created", "ticket_id": tid})
        return self.get(tid)

    def get(self, tid: str, customer_id: str | None = None) -> dict:
        r = self.t.one("SELECT tk.*, cu.name AS customer_name, o.number AS order_number FROM p_tickets tk LEFT JOIN p_customers cu ON cu.id=tk.customer_id "
                       "AND cu.org_id=tk.org_id LEFT JOIN p_orders o ON o.id=tk.order_id AND o.org_id=tk.org_id WHERE tk.org_id=:org AND tk.id=:i", i=tid)
        if not r or (customer_id and r["customer_id"] != customer_id):
            raise NotFound("ticket not found")
        r["overdue"] = self._overdue(r)
        return r

    def _overdue(self, r) -> bool:
        return r["status"] not in ("resolved", "closed") and bool(r["due_at"]) and parse_ts(r["due_at"]) < self.t.now()

    def list(self, status=None, priority=None, assignee=None, category=None, overdue=False, customer_id=None, q=None, page=1, per=25) -> dict:
        where, p = "tk.org_id=:org", {}
        for col, key, val in (("tk.status", "s", status), ("tk.priority", "p", priority), ("tk.assignee_id", "a", assignee), ("tk.category", "c", category),
                              ("tk.customer_id", "cu", customer_id)):
            if val:
                where += f" AND {col}=:{key}"
                p[key] = val
        if overdue:
            where += " AND tk.status NOT IN ('resolved','closed') AND tk.due_at<:now"
            p["now"] = self.t.stamp()
        if q:
            where += " AND (lower(tk.subject) LIKE :q OR CAST(tk.number AS TEXT)=:n)"
            p.update(q=f"%{q.lower()}%", n=q.lstrip("#"))
        res = self.t.page("tk.id, tk.number, tk.subject, tk.category, tk.priority, tk.status, tk.assignee_id, tk.due_at, tk.created_at, tk.customer_id, "
                          "cu.name AS customer_name", "p_tickets tk LEFT JOIN p_customers cu ON cu.id=tk.customer_id AND cu.org_id=tk.org_id", where,
                          "CASE tk.priority WHEN 'urgent' THEN 0 WHEN 'high' THEN 1 WHEN 'normal' THEN 2 ELSE 3 END, tk.due_at", page, per, **p)
        for r in res["items"]:
            r["overdue"] = self._overdue(r)
        return res

    def update(self, tid: str, **f) -> dict:
        t = self.t
        cur = self.get(tid)
        up = {}
        if "status" in f:
            if f["status"] not in TICKET_STATUSES:
                raise PlatformError(f"status must be one of {sorted(TICKET_STATUSES)}", "invalid_status")
            up["status"] = f["status"]
            if f["status"] in ("resolved", "closed"):
                up["resolved_at"] = t.stamp()
        if "priority" in f:
            if f["priority"] not in PRIORITIES:
                raise PlatformError("invalid priority", "invalid_priority")
            up["priority"] = f["priority"]
            if "due_at" not in f:
                up["due_at"] = ts(parse_ts(cur["created_at"]) + timedelta(hours=t.config.get()["rules"]["sla_hours"][f["priority"]]))
        if "due_at" in f:
            try:
                parse_ts(f["due_at"])
            except (ValueError, TypeError):
                raise PlatformError("due_at must be UTC like 2026-12-10T09:00:00.000000Z", "invalid_due")
            up["due_at"] = f["due_at"]
        if "assignee_id" in f:
            if f["assignee_id"]:
                u = t.get("p_users", f["assignee_id"])
                if not u or u["status"] != "active":
                    raise PlatformError("assignee must be an active user", "invalid_assignee")
            up["assignee_id"] = f["assignee_id"] or None
        for k in ("category", "subject", "description"):
            if k in f:
                up[k] = str(f[k])[:4000]
        up["updated_at"] = t.stamp()
        t.update("p_tickets", tid, **up)
        t.plat.bus.publish(t.org_id, {"type": "ticket.updated", "ticket_id": tid})
        return self.get(tid)


# ======================================================================================== actions (refund / cancel / return)
class Actions:
    def __init__(self, t): self.t = t

    def request(self, kind: str, order_number: str, customer_id: str, conversation_id: str | None, reason: str, requested_by: str,
                amount_cents: int | None = None, idem_key: str | None = None) -> dict:
        t = self.t
        if idem_key:
            ex = t.one("SELECT * FROM p_actions WHERE org_id=:org AND idem_key=:k", k=idem_key)
            if ex:
                return self._out(ex)
        order = t.commerce.order(order_number, customer_id)
        if not order:
            raise NotFound("order not found")
        existing = t.q("SELECT kind, status FROM p_actions WHERE org_id=:org AND order_id=:o", o=order["id"])
        rules = t.config.get()["rules"]
        res = R.evaluate(kind, order, rules, t.now(), existing, amount_cents)
        aid = t.new_id("act")
        t.insert("p_actions", id=aid, conversation_id=conversation_id, customer_id=customer_id, order_id=order["id"], kind=kind, status=res["decision"],
                 amount_cents=amount_cents if amount_cents is not None else order["total_cents"], reason=(reason or "")[:500], requested_by=requested_by,
                 rule_trace_json=json.dumps(res["trace"]), idem_key=idem_key, created_at=t.stamp())
        t.plat.audit(t.org_id, requested_by, "ai", f"action.{kind}", aid, res["decision"], {"order": order_number, "code": res["code"]})
        row = t.get("p_actions", aid)
        if res["decision"] == "approved":
            self._on_approved(row)
        elif res["decision"] == "pending_approval":
            t.plat.bus.publish(t.org_id, {"type": "action.pending", "action_id": aid, "conversation_id": conversation_id})
        out = self._out(row)
        out["code"] = res["code"]
        out["order"] = order
        return out

    def preview(self, kind: str, order_number: str, customer_id: str, amount_cents: int | None = None) -> dict:
        """Dry-run of the business rules: nothing is written. Used to ask the customer for confirmation."""
        t = self.t
        order = t.commerce.order(order_number, customer_id)
        if not order:
            raise NotFound("order not found")
        existing = t.q("SELECT kind, status FROM p_actions WHERE org_id=:org AND order_id=:o", o=order["id"])
        res = R.evaluate(kind, order, t.config.get()["rules"], t.now(), existing, amount_cents)
        return {**res, "order": order}

    def _on_approved(self, row):
        hook = self.t.plat.hooks.get("action.approved")
        if hook:
            hook(self.t, row)

    def _out(self, r: dict) -> dict:
        r = dict(r)
        r["trace"] = json.loads(r.pop("rule_trace_json") or "[]")
        return r

    def list(self, status=None, page=1, per=25) -> dict:
        where, p = "a.org_id=:org", {}
        if status:
            where += " AND a.status=:s"
            p["s"] = status
        res = self.t.page("a.id, a.kind, a.status, a.amount_cents, a.reason, a.created_at, a.decided_by, a.decided_at, a.conversation_id, a.customer_id, "
                          "o.number AS order_number, a.rule_trace_json", "p_actions a JOIN p_orders o ON o.id=a.order_id AND o.org_id=a.org_id", where,
                          "a.created_at DESC", page, per, **p)
        for r in res["items"]:
            r["trace"] = json.loads(r.pop("rule_trace_json") or "[]")
        return res

    def decide(self, action_id: str, approve: bool, user_id: str, note: str = "") -> dict:
        t = self.t
        a = t.get("p_actions", action_id)
        if not a:
            raise NotFound("action not found")
        if a["status"] != "pending_approval":
            raise Conflict(f"action is already {a['status']}", "already_decided")
        t.update("p_actions", action_id, status="approved" if approve else "rejected", decided_by=user_id, decided_at=t.stamp())
        row = t.get("p_actions", action_id)
        if approve:
            self._on_approved(row)
        if a["conversation_id"]:
            t.convs.add_message(a["conversation_id"], "system", f"Your {a['kind']} request was {'approved' if approve else 'declined'} by our team." + (f" {note}" if note else ""),
                                author_id=user_id, meta={"event": "action_decided", "action_id": action_id, "approved": approve})
        t.plat.audit(t.org_id, user_id, "staff", "action.decide", action_id, "approved" if approve else "rejected", {"note": note})
        return self._out(row)


# ======================================================================================== knowledge base
class Knowledge:
    TYPES = ("faq", "policy", "product", "shipping", "returns", "troubleshooting", "other")
    _cache: dict = {}

    def __init__(self, t): self.t = t

    def _check(self, title, doc_type, content):
        if not title or not str(title).strip() or len(title) > 200:
            raise PlatformError("title is required (max 200 chars)")
        if doc_type not in self.TYPES:
            raise PlatformError(f"doc_type must be one of {list(self.TYPES)}", "invalid_type")
        if not isinstance(content, str) or not content.strip() or len(content) > 200_000:
            raise PlatformError("content is required (max 200 KB)")
        if self.t.plat.injector.scan(content).flagged:
            raise PlatformError("content contains instruction-like text aimed at the AI and was rejected", "injection_detected")

    def create(self, title, doc_type, content, user_id, note="initial version") -> dict:
        t = self.t
        self._check(title, doc_type, content)
        did = t.new_id("doc")
        now = t.stamp()
        t.insert("p_kb_docs", id=did, title=title.strip(), doc_type=doc_type, current_version=1, created_at=now, updated_at=now, updated_by=user_id)
        t.insert("p_kb_versions", id=t.new_id("ver"), doc_id=did, version=1, content=content, note=note, created_at=now, created_by=user_id)
        return self.get(did)

    def update(self, doc_id, content, user_id, note="", title=None) -> dict:
        t = self.t
        d = t.get("p_kb_docs", doc_id)
        if not d:
            raise NotFound("document not found")
        self._check(title or d["title"], d["doc_type"], content)
        v = d["current_version"] + 1
        now = t.stamp()
        t.insert("p_kb_versions", id=t.new_id("ver"), doc_id=doc_id, version=v, content=content, note=note[:300], created_at=now, created_by=user_id)
        t.update("p_kb_docs", doc_id, current_version=v, updated_at=now, updated_by=user_id, **({"title": title.strip()} if title else {}))
        return self.get(doc_id)

    def publish(self, doc_id, user_id, version=None) -> dict:
        t = self.t
        d = t.get("p_kb_docs", doc_id)
        if not d:
            raise NotFound("document not found")
        v = version or d["current_version"]
        if not t.one("SELECT 1 FROM p_kb_versions WHERE org_id=:org AND doc_id=:d AND version=:v", d=doc_id, v=v):
            raise NotFound("version not found")
        t.update("p_kb_docs", doc_id, status="published", published_version=v, indexing_status="queued", index_error=None, updated_at=t.stamp(), updated_by=user_id)
        t.plat.enqueue(t.org_id, "kb.index", {"doc_id": doc_id, "version": v})
        return self.get(doc_id)

    def archive(self, doc_id, user_id) -> dict:
        t = self.t
        if not t.get("p_kb_docs", doc_id):
            raise NotFound("document not found")
        t.update("p_kb_docs", doc_id, status="archived", indexing_status="none", updated_at=t.stamp(), updated_by=user_id)
        t.ex("DELETE FROM p_kb_chunks WHERE doc_id=:d AND org_id=:org", d=doc_id)
        t.counter("kb_gen")
        return self.get(doc_id)

    def index(self, doc_id: str, version: int) -> None:
        t = self.t
        v = t.one("SELECT content FROM p_kb_versions WHERE org_id=:org AND doc_id=:d AND version=:v", d=doc_id, v=version)
        d = t.get("p_kb_docs", doc_id)
        if not v or not d or d["published_version"] != version:
            return                                                    # superseded while queued
        try:
            words = t.config.get()["retrieval"]["chunk_words"]
            chunks = chunk_text(v["content"], words) or [v["content"]]
            with t.store.tx() as cx:
                cx.execute("DELETE FROM p_kb_chunks WHERE org_id=? AND doc_id=?", (t.org_id, doc_id))
                for i, c in enumerate(chunks):
                    cx.execute("INSERT INTO p_kb_chunks(org_id, doc_id, version, idx, text) VALUES(?,?,?,?,?)", (t.org_id, doc_id, version, i, c))
            t.update("p_kb_docs", doc_id, indexing_status="indexed", index_error=None)
            t.counter("kb_gen")
        except Exception as exc:  # noqa: BLE001
            t.update("p_kb_docs", doc_id, indexing_status="failed", index_error=str(exc)[:300])
            raise

    def get(self, doc_id: str, with_content=False) -> dict:
        t = self.t
        d = t.get("p_kb_docs", doc_id)
        if not d:
            raise NotFound("document not found")
        d["versions"] = t.q("SELECT version, note, created_at, created_by FROM p_kb_versions WHERE org_id=:org AND doc_id=:d ORDER BY version DESC", d=doc_id)
        if with_content:
            d["content"] = t.one("SELECT content FROM p_kb_versions WHERE org_id=:org AND doc_id=:d AND version=:v", d=doc_id, v=d["current_version"])["content"]
        return d

    def list(self, status=None, doc_type=None, q=None) -> list[dict]:
        where, p = "org_id=:org", {}
        for col, val in (("status", status), ("doc_type", doc_type)):
            if val:
                where += f" AND {col}=:{col}"
                p[col] = val
        if q:
            where += " AND lower(title) LIKE :q"
            p["q"] = f"%{q.lower()}%"
        return self.t.q(f"SELECT id, title, doc_type, status, current_version, published_version, indexing_status, index_error, updated_at FROM p_kb_docs WHERE {where} ORDER BY updated_at DESC", **p)

    def search(self, query: str, k=None) -> list[dict]:
        t = self.t
        cfg = t.config.get()["retrieval"]
        gen = t.one("SELECT value FROM p_counters WHERE org_id=:org AND name='kb_gen'")
        key = (t.org_id, gen["value"] if gen else 0)
        if key not in Knowledge._cache:
            rows = t.q("SELECT c.doc_id, c.version, c.idx, c.text, d.title, d.doc_type FROM p_kb_chunks c JOIN p_kb_docs d ON d.id=c.doc_id AND d.org_id=c.org_id "
                       "WHERE c.org_id=:org AND d.status='published'")
            Knowledge._cache = {kk: vv for kk, vv in Knowledge._cache.items() if kk[0] != t.org_id}
            Knowledge._cache[key] = _Index(rows)
        hits = Knowledge._cache[key].search(query, k or cfg["top_k"], cfg["min_score"])
        return [{"score": round(s, 3), "doc_id": c["doc_id"], "title": c["title"], "doc_type": c["doc_type"], "version": c["version"], "text": c["text"]} for s, c in hits]


_GENERIC = {"policy", "policies", "information", "info", "details", "rules", "terms", "rule", "detail", "question", "help", "need", "want", "tell", "know"}


def _stem(w: str) -> str:
    """Light suffix stripper (plural/tense/trailing-e unification), applied to documents and questions alike."""
    if w.endswith("ies") and len(w) > 4:
        w = w[:-3] + "y"
    elif w.endswith("ing") and len(w) > 5:
        w = w[:-3]
    elif w.endswith("ed") and len(w) > 4:
        w = w[:-2]
    elif w.endswith("es") and len(w) > 4 and w[-3] in "sxz" or w.endswith(("ches", "shes")):
        w = w[:-2]
    elif w.endswith("s") and not w.endswith("ss") and len(w) > 3:
        w = w[:-1]
    if len(w) > 3 and w[-1] == w[-2] and w[-1] not in "ls":
        w = w[:-1]
    return w[:-1] if len(w) > 3 and w.endswith("e") else w


_GENERIC_STEMS = None


def _terms(text: str, drop_generic=False) -> list[str]:
    from ..textproc import tokenize
    out = [_stem(x) for x in tokenize(text)]
    global _GENERIC_STEMS
    if _GENERIC_STEMS is None:
        _GENERIC_STEMS = {_stem(g) for g in _GENERIC}
    return [x for x in out if not (drop_generic and x in _GENERIC_STEMS)]


class _Index:
    """Per-tenant passage index. Terms are stemmed and the document title counts as part of every passage.
    Relevance is corpus-size independent: the idf-weighted share of the question's informative terms that the passage contains (0..1);
    BM25 only orders passages with equal coverage."""

    def __init__(self, rows: list[dict]):
        self.rows = rows
        self.shadow = [{"text": " ".join(_terms(r["title"] + " " + r["text"]))} for r in rows]
        self.bm25 = BM25Index(self.shadow)
        self.sets = [set(tf) for tf in self.bm25.tfs]
        self.max_idf = max(self.bm25.idf.values(), default=1.0)

    def search(self, query: str, k: int, min_score: float) -> list[tuple[float, dict]]:
        q = set(_terms(query, drop_generic=True))
        if not q or not self.rows:
            return []
        w = {x: self.bm25.idf.get(x, self.max_idf) for x in q}
        total = sum(w.values())
        order = {id(c): i for i, (_, c) in enumerate(self.bm25.search(" ".join(q), len(self.rows)))}
        scored = []
        for i, terms in enumerate(self.sets):
            cov = sum(wt for x, wt in w.items() if x in terms) / total
            if cov > 0 and cov >= min_score:
                scored.append((cov, -order.get(id(self.shadow[i]), len(self.rows)), i))
        scored.sort(reverse=True)
        return [(cov, self.rows[i]) for cov, _, i in scored[:k]]


# ======================================================================================== AI configuration
class AIConfig:
    def __init__(self, t): self.t = t

    @staticmethod
    def defaults() -> dict:
        return {
            "model": {"provider": "offline", "name": "offline-rules-1", "temperature": 0.2, "max_tokens": 700, "timeout_s": 30},
            "system_prompt": ("You are a customer support assistant for {org_name}. Answer only from the approved knowledge base and from tool results. "
                              "Never state an order status, tracking detail, refund or payment outcome that a tool did not return. Ask for clarification when "
                              "a request is ambiguous. Offer a human agent when you cannot help."),
            "tone": "friendly",
            "retrieval": {"top_k": 3, "min_score": 0.6, "chunk_words": 90},
            "behaviour": {"greeting": "Hi! How can I help you today?", "max_clarifications": 2, "handoff_on_negative": True,
                          "max_failed_answers": 2, "handoff_keywords": ["human", "agent", "representative", "real person"]},
            "rules": dict(R.DEFAULT_RULES),
        }

    def get(self) -> dict:
        r = self.t.one("SELECT config_json, version FROM p_ai_config WHERE org_id=:org ORDER BY version DESC LIMIT 1")
        cfg = json.loads(r["config_json"]) if r else self.defaults()
        cfg["version"] = r["version"] if r else 0
        return cfg

    def validate(self, cfg: dict) -> dict:
        d = self.defaults()
        out = {}
        for k, dv in d.items():
            v = cfg.get(k, dv)
            if isinstance(dv, dict):
                if not isinstance(v, dict) or set(v) - set(dv):
                    raise PlatformError(f"{k}: unknown or missing keys (allowed: {sorted(dv)})", "invalid_config")
                v = {**dv, **v}
            out[k] = v
        m, r, rt = out["model"], out["rules"], out["retrieval"]
        if m["provider"] not in ("offline", "anthropic"):
            raise PlatformError("model.provider must be offline or anthropic", "invalid_config")
        if not isinstance(m["name"], str) or not m["name"] or not 0 <= float(m["temperature"]) <= 1 or not 1 <= int(m["max_tokens"]) <= 4096:
            raise PlatformError("model: name, temperature (0-1) and max_tokens (1-4096) are required", "invalid_config")
        if not isinstance(out["system_prompt"], str) or not 20 <= len(out["system_prompt"]) <= 6000:
            raise PlatformError("system_prompt must be 20-6000 characters", "invalid_config")
        if self.t.plat.injector.scan(out["system_prompt"]).flagged and False:
            pass
        if out["tone"] not in ("friendly", "formal", "concise", "empathetic"):
            raise PlatformError("tone must be friendly, formal, concise or empathetic", "invalid_config")
        if not 1 <= int(rt["top_k"]) <= 10 or not 0 <= float(rt["min_score"]) <= 1 or not 30 <= int(rt["chunk_words"]) <= 400:
            raise PlatformError("retrieval: top_k 1-10, min_score 0-1, chunk_words 30-400", "invalid_config")
        if int(r["return_window_days"]) < 0 or int(r["refund_auto_limit_cents"]) < 0 or r["outside_window"] not in ("review", "deny"):
            raise PlatformError("rules: return_window_days/refund_auto_limit_cents must be >= 0; outside_window review|deny", "invalid_config")
        if set(r["sla_hours"]) != set(PRIORITIES) or any(float(v) <= 0 for v in r["sla_hours"].values()):
            raise PlatformError("rules.sla_hours needs positive hours for low, normal, high, urgent", "invalid_config")
        return out

    def save(self, cfg: dict, user_id, note="") -> dict:
        t = self.t
        out = self.validate(cfg)
        cur = t.one("SELECT COALESCE(MAX(version),0) AS v FROM p_ai_config WHERE org_id=:org")["v"]
        t.insert("p_ai_config", version=cur + 1, config_json=json.dumps(out), updated_by=user_id, created_at=t.stamp(), note=note[:300])
        return {**out, "version": cur + 1}

    def versions(self) -> list[dict]:
        return self.t.q("SELECT version, updated_by, created_at, note FROM p_ai_config WHERE org_id=:org ORDER BY version DESC LIMIT 50")

    def get_version(self, version: int) -> dict:
        r = self.t.one("SELECT config_json FROM p_ai_config WHERE org_id=:org AND version=:v", v=int(version))
        if not r:
            raise NotFound("configuration version not found")
        return json.loads(r["config_json"])

    def set_secret(self, name: str, value: str) -> None:
        t = self.t
        t.ex("INSERT INTO p_secrets(org_id, name, value_enc, updated_at) VALUES(:org,:n,:v,:u) ON CONFLICT(org_id, name) DO UPDATE SET value_enc=:v, updated_at=:u",
             n=name, v=t.plat.encrypt(value), u=t.stamp())

    def has_secret(self, name: str) -> bool:
        return bool(self.t.one("SELECT 1 FROM p_secrets WHERE org_id=:org AND name=:n", n=name))

    def secret(self, name: str) -> str | None:
        r = self.t.one("SELECT value_enc FROM p_secrets WHERE org_id=:org AND name=:n", n=name)
        return self.t.plat.decrypt(r["value_enc"]) if r else None


# ======================================================================================== usage & analytics
class Usage:
    def __init__(self, t): self.t = t

    def record(self, kind, provider, model, in_tok, out_tok, latency_ms, ok=True, error=None, conversation_id=None):
        t = self.t
        t.insert("p_usage", at=t.stamp(), kind=kind, provider=provider, model=model, input_tokens=int(in_tok), output_tokens=int(out_tok),
                 latency_ms=int(latency_ms), ok=1 if ok else 0, error=(error or "")[:300] or None, conversation_id=conversation_id)

    def summary(self, days=30) -> dict:
        t = self.t
        since = ts(t.now() - timedelta(days=days))
        tot = t.one("SELECT COUNT(*) AS calls, COALESCE(SUM(input_tokens),0) AS input_tokens, COALESCE(SUM(output_tokens),0) AS output_tokens, "
                    "COALESCE(AVG(latency_ms),0) AS avg_latency_ms, COALESCE(SUM(1-ok),0) AS errors FROM p_usage WHERE org_id=:org AND at>=:s", s=since)
        by_model = t.q("SELECT provider, model, COUNT(*) AS calls, SUM(input_tokens) AS input_tokens, SUM(output_tokens) AS output_tokens, SUM(1-ok) AS errors "
                       "FROM p_usage WHERE org_id=:org AND at>=:s GROUP BY provider, model", s=since)
        daily = t.q("SELECT substr(at,1,10) AS day, COUNT(*) AS calls, SUM(input_tokens+output_tokens) AS tokens, SUM(1-ok) AS errors FROM p_usage "
                    "WHERE org_id=:org AND at>=:s GROUP BY day ORDER BY day", s=since)
        return {**tot, "avg_latency_ms": round(tot["avg_latency_ms"]), "by_model": by_model, "daily": daily}

    def feedback(self, limit=50) -> dict:
        t = self.t
        rows = t.q("SELECT f.kind, f.rating, f.comment, f.conversation_id, f.message_id, f.created_at, m.text AS message_text FROM p_feedback f "
                   "LEFT JOIN p_messages m ON m.id=f.message_id AND m.org_id=f.org_id WHERE f.org_id=:org ORDER BY f.created_at DESC LIMIT :l", l=limit)
        s = t.one("SELECT SUM(kind='message' AND rating>0) AS up, SUM(kind='message' AND rating<0) AS down, AVG(CASE WHEN kind='csat' THEN rating END) AS csat "
                  "FROM p_feedback WHERE org_id=:org")
        return {"items": rows, "thumbs_up": s["up"] or 0, "thumbs_down": s["down"] or 0, "csat": round(s["csat"], 2) if s["csat"] else None}

    def errors(self, limit=50) -> list[dict]:
        return self.t.q("SELECT at, provider, model, error, conversation_id FROM p_usage WHERE org_id=:org AND ok=0 ORDER BY id DESC LIMIT :l", l=limit)


class Analytics:
    def __init__(self, t): self.t = t

    def _since(self, days):
        return ts(self.t.now() - timedelta(days=days))

    def overview(self, days=30) -> dict:
        t, s = self.t, self._since(days)
        c = t.one("SELECT COUNT(*) AS total, SUM(status IN ('ai','waiting_human','human')) AS active, SUM(status IN ('resolved','closed')) AS resolved, "
                  "SUM(handed_off) AS escalated, SUM(status IN ('resolved','closed') AND handed_off=0) AS ai_resolved, "
                  "AVG(first_response_ms) AS avg_first_response_ms, AVG(csat) AS csat, COUNT(csat) AS csat_n "
                  "FROM p_conversations WHERE org_id=:org AND created_at>=:s", s=s)
        total = c["total"] or 0
        unresolved = t.one("SELECT COUNT(*) AS n FROM p_conversations WHERE org_id=:org AND status IN ('waiting_human','human') AND updated_at>=:s", s=s)["n"]
        tk = t.one("SELECT COUNT(*) AS open, SUM(due_at<:now) AS overdue FROM p_tickets WHERE org_id=:org AND status NOT IN ('resolved','closed')", now=t.stamp())
        pend = t.one("SELECT COUNT(*) AS n FROM p_actions WHERE org_id=:org AND status='pending_approval'")["n"]
        queue = t.one("SELECT COUNT(*) AS n FROM p_conversations WHERE org_id=:org AND status='waiting_human'")["n"]
        return {"days": days, "total_conversations": total, "active_conversations": c["active"] or 0, "resolved_conversations": c["resolved"] or 0,
                "unresolved_issues": unresolved, "escalated": c["escalated"] or 0,
                "avg_response_time_ms": round(c["avg_first_response_ms"]) if c["avg_first_response_ms"] is not None else None,
                "csat": round(c["csat"], 2) if c["csat"] is not None else None, "csat_responses": c["csat_n"],
                "ai_resolution_rate": round((c["ai_resolved"] or 0) / total, 3) if total else None,
                "human_escalation_rate": round((c["escalated"] or 0) / total, 3) if total else None,
                "open_tickets": tk["open"] or 0, "overdue_tickets": tk["overdue"] or 0, "pending_actions": pend, "waiting_for_agent": queue}

    def volume(self, days=30) -> list[dict]:
        return self.t.q("SELECT substr(created_at,1,10) AS day, COUNT(*) AS conversations, SUM(handed_off) AS escalated, AVG(csat) AS csat FROM p_conversations "
                        "WHERE org_id=:org AND created_at>=:s GROUP BY day ORDER BY day", s=self._since(days))

    def issues(self, days=30) -> dict:
        t, s = self.t, self._since(days)
        return {"topics": t.q("SELECT COALESCE(topic,'unclassified') AS topic, COUNT(*) AS n FROM p_conversations WHERE org_id=:org AND created_at>=:s GROUP BY topic ORDER BY n DESC LIMIT 12", s=s),
                "ticket_categories": t.q("SELECT category, COUNT(*) AS n FROM p_tickets WHERE org_id=:org AND created_at>=:s GROUP BY category ORDER BY n DESC LIMIT 12", s=s),
                "product_complaints": t.q("SELECT i.name AS product, i.sku, COUNT(DISTINCT tk.id) AS tickets FROM p_tickets tk JOIN p_order_items i ON i.order_id=tk.order_id AND i.org_id=tk.org_id "
                                         "WHERE tk.org_id=:org AND tk.created_at>=:s AND tk.category IN ('complaint','damaged','defect','delivery','refund','return') "
                                         "GROUP BY i.sku, i.name ORDER BY tickets DESC LIMIT 10", s=s)}

    def agents(self, days=30) -> list[dict]:
        t, s = self.t, self._since(days)
        return t.q("SELECT u.id, u.name, u.role, "
                   "(SELECT COUNT(*) FROM p_conversations c WHERE c.org_id=u.org_id AND c.assignee_id=u.id AND c.created_at>=:s) AS conversations, "
                   "(SELECT COUNT(*) FROM p_conversations c WHERE c.org_id=u.org_id AND c.assignee_id=u.id AND c.status IN ('resolved','closed') AND c.created_at>=:s) AS resolved, "
                   "(SELECT AVG(c.csat) FROM p_conversations c WHERE c.org_id=u.org_id AND c.assignee_id=u.id AND c.created_at>=:s) AS csat, "
                   "(SELECT COUNT(*) FROM p_tickets k WHERE k.org_id=u.org_id AND k.assignee_id=u.id AND k.status IN ('resolved','closed') AND k.created_at>=:s) AS tickets_resolved, "
                   "(SELECT COUNT(*) FROM p_tickets k WHERE k.org_id=u.org_id AND k.assignee_id=u.id AND k.status NOT IN ('resolved','closed')) AS tickets_open "
                   "FROM p_users u WHERE u.org_id=:org AND u.role IN ('owner','admin','agent') ORDER BY conversations DESC", s=s)

    def ai(self, days=30) -> dict:
        t, s = self.t, self._since(days)
        fb = t.one("SELECT SUM(rating>0) AS up, SUM(rating<0) AS down FROM p_feedback WHERE org_id=:org AND kind='message' AND created_at>=:s", s=s)
        g = t.one("SELECT SUM(json_extract(meta_json,'$.guard_rejected')) AS rejected, SUM(json_extract(meta_json,'$.kb_used')) AS kb_used, COUNT(*) AS replies "
                  "FROM p_messages WHERE org_id=:org AND role='ai' AND created_at>=:s", s=s)
        return {**self.overview(days), "thumbs_up": fb["up"] or 0, "thumbs_down": fb["down"] or 0, "guard_rejections": g["rejected"] or 0,
                "kb_grounded_replies": g["kb_used"] or 0, "ai_replies": g["replies"] or 0, "usage": t.usage.summary(days)}

    def export_csv(self, kind: str, days=30) -> str:
        t, s = self.t, self._since(days)
        if kind == "conversations":
            rows = t.q("SELECT c.id, c.created_at, c.status, c.topic, c.handed_off, c.csat, c.first_response_ms, cu.name AS customer FROM p_conversations c "
                       "LEFT JOIN p_customers cu ON cu.id=c.customer_id AND cu.org_id=c.org_id WHERE c.org_id=:org AND c.created_at>=:s ORDER BY c.created_at", s=s)
        elif kind == "tickets":
            rows = t.q("SELECT number, created_at, subject, category, priority, status, due_at, resolved_at, assignee_id FROM p_tickets WHERE org_id=:org AND created_at>=:s ORDER BY created_at", s=s)
        else:
            raise PlatformError("kind must be conversations or tickets", "invalid_kind")
        buf = io.StringIO()
        w = csv.writer(buf)
        if rows:
            w.writerow(rows[0].keys())
            for r in rows:
                w.writerow(["'" + str(v) if isinstance(v, str) and v[:1] in "=+-@" else v for v in r.values()])   # CSV-injection safe
        return buf.getvalue()
