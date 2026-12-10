"""Staff console endpoints. Tenant and identity come from the session; every route is permission-gated (see ROLE_PERMS)."""
from __future__ import annotations

import queue
import time

from ..saas.core import Conflict, NotFound, PlatformError
from ..saas.tenant import CONV_STATUSES, PRIORITIES, TICKET_STATUSES, Knowledge
from .http import Raw, Stream
from .routes_customer import public_message

DAYS = dict(lo=1, hi=365)


def register(r, plat):
    # ------------------------------------------------------------------ overview & analytics
    def overview(req):
        t = req.tenant
        days = req.qint("days", 30, 1, 365)
        queue_ = t.convs.list(status="waiting_human", per=10)["items"]
        pending = t.actions.list(status="pending_approval", per=10)["items"]
        return {**t.analytics.overview(days), "queue": queue_, "pending_approvals": pending, "volume": t.analytics.volume(days)}

    def analytics(req, name):
        t, days = req.tenant, req.qint("days", 30, 1, 365)
        fn = {"volume": t.analytics.volume, "issues": t.analytics.issues, "agents": t.analytics.agents, "ai": t.analytics.ai}.get(name)
        if not fn:
            raise NotFound("unknown report")
        return {"report": name, "days": days, "data": fn(days)}

    def export(req, kind):
        csv_text = req.tenant.analytics.export_csv(kind, req.qint("days", 30, 1, 365))
        req.tenant.audit(req.principal, "report.export", kind, ip=req.ip)
        return Raw(csv_text.encode(), "text/csv; charset=utf-8", 200, {"Content-Disposition": f'attachment; filename="{kind}.csv"'})

    # ------------------------------------------------------------------ conversations
    def convs(req):
        esc = req.q("escalated")
        return req.tenant.convs.list(req.q("status"), req.q("assignee"), req.q("q"), req.q("customer"), None if esc is None else esc == "1",
                                     req.qint("page", 1), req.qint("per_page", 25, 1, 100))

    def conv_detail(req, id):
        t = req.tenant
        c = t.convs.get(id)
        cust = t.get("p_customers", c["customer_id"]) if c["customer_id"] else None
        pii = req.principal.can("cust:pii")
        from ..saas.tenant import _mask_email
        return {"conversation": {k: c[k] for k in ("id", "subject", "status", "assignee_id", "handed_off", "topic", "csat", "channel", "language", "created_at", "updated_at", "first_response_ms")},
                "customer": {"id": cust["id"], "name": cust["name"], "email": cust["email"] if pii else _mask_email(cust["email"]),
                             "verified": not (cust["external_id"] or "").startswith("guest:")} if cust else None,
                "messages": t.convs.messages(id, internal=True),
                "actions": [a for a in t.actions.list(per=100)["items"] if a["conversation_id"] == id],
                "tickets": t.q("SELECT id, number, subject, status, priority FROM p_tickets WHERE org_id=:org AND conversation_id=:c", c=id)}

    def _ensure_human(t, id, uid):
        if t.convs.get(id)["status"] in ("ai", "waiting_human"):
            t.convs.take_over(id, uid)

    def reply(req, id):
        t = req.tenant
        _ensure_human(t, id, req.principal.user_id)
        m = t.convs.add_message(id, "agent", req.text("text", max=4000), author_id=req.principal.user_id)
        return 201, {"message": m}

    def note(req, id):
        t = req.tenant
        t.convs.get(id)
        return 201, {"message": t.convs.add_message(id, "note", req.text("text", max=4000), author_id=req.principal.user_id)}

    def set_status(req, id):
        c = req.tenant.convs.set_status(id, req.choice("status", CONV_STATUSES), req.principal.user_id)
        req.tenant.audit(req.principal, "conversation.status", id, detail={"status": c["status"]}, ip=req.ip)
        return {"status": c["status"]}

    def assign(req, id):
        c = req.tenant.convs.assign(id, req.text("assignee_id", max=40, required=False), req.principal.user_id)
        req.tenant.audit(req.principal, "conversation.assign", id, detail={"assignee": c["assignee_id"]}, ip=req.ip)
        return {"assignee_id": c["assignee_id"]}

    def takeover(req, id):
        c = req.tenant.convs.take_over(id, req.principal.user_id)
        req.tenant.audit(req.principal, "conversation.takeover", id, ip=req.ip)
        return {"status": c["status"], "assignee_id": c["assignee_id"]}

    def release(req, id):
        c = req.tenant.convs.release(id, req.principal.user_id)
        return {"status": c["status"]}

    # ------------------------------------------------------------------ customers / tickets / actions
    def customers(req):
        return req.tenant.commerce.customers(req.q("q"), req.qint("page", 1), req.qint("per_page", 25, 1, 100), req.principal.can("cust:pii"))

    def customer(req, id):
        t = req.tenant
        pii = req.principal.can("cust:pii")
        if pii:
            t.audit(req.principal, "customer.view_pii", id, ip=req.ip)
        return t.commerce.customer_profile(id, pii)

    def tickets(req):
        return req.tenant.tickets.list(req.q("status"), req.q("priority"), req.q("assignee"), req.q("category"), req.q("overdue") == "1",
                                       req.q("customer"), req.q("q"), req.qint("page", 1), req.qint("per_page", 25, 1, 100))

    def ticket_create(req):
        t = req.tenant
        tk = t.tickets.create(req.text("subject", max=200), req.text("description", max=4000, required=False, default="") or "",
                              req.text("category", max=40, required=False, default="other") or "other", req.choice("priority", PRIORITIES, required=False, default="normal"),
                              req.text("customer_id", max=40, required=False), req.text("conversation_id", max=40, required=False),
                              req.text("order_number", max=60, required=False), created_by=req.principal.user_id)
        if req.json.get("assignee_id"):
            tk = t.tickets.update(tk["id"], assignee_id=req.text("assignee_id", max=40))
        t.audit(req.principal, "ticket.create", tk["id"], ip=req.ip)
        return 201, tk

    def ticket_get(req, id):
        return req.tenant.tickets.get(id)

    def ticket_patch(req, id):
        allowed = {}
        for k in ("status", "priority", "assignee_id", "category", "due_at", "subject", "description"):
            if k in req.json:
                allowed[k] = req.json[k]
        if "status" in allowed:
            req.choice("status", TICKET_STATUSES)
        out = req.tenant.tickets.update(id, **allowed)
        req.tenant.audit(req.principal, "ticket.update", id, detail=list(allowed), ip=req.ip)
        return out

    def actions(req):
        return req.tenant.actions.list(req.q("status"), req.qint("page", 1), req.qint("per_page", 25, 1, 100))

    def action_decide(req, id):
        approve = req.json.get("approve")
        if not isinstance(approve, bool):
            raise PlatformError("'approve' must be true or false", "validation_error")
        return req.tenant.actions.decide(id, approve, req.principal.user_id, req.text("note", max=500, required=False, default="") or "")

    def products(req):
        return req.tenant.commerce.products(req.q("q"), req.qint("page", 1), req.qint("per_page", 25, 1, 100))

    def orders(req):
        return req.tenant.commerce.orders(req.q("status"), req.qint("page", 1), req.qint("per_page", 25, 1, 100))

    def import_(req, kind):
        rows = req.json.get("rows")
        if not isinstance(rows, list) or not rows or len(rows) > 2000:
            raise PlatformError("'rows' must be a list of 1-2000 records", "validation_error")
        c = req.tenant.commerce
        res = {"products": c.import_products, "customers": c.import_customers, "orders": c.import_orders}[kind](rows)
        req.tenant.audit(req.principal, f"import.{kind}", kind, detail={"imported": res["imported"], "errors": len(res["errors"])}, ip=req.ip)
        return res

    # ------------------------------------------------------------------ knowledge base
    def kb_list(req):
        return {"items": req.tenant.kb.list(req.q("status"), req.q("type"), req.q("q")), "types": list(Knowledge.TYPES)}

    def kb_create(req):
        d = req.tenant.kb.create(req.text("title", max=200), req.choice("doc_type", Knowledge.TYPES), req.text("content", max=200000), req.principal.user_id)
        req.tenant.audit(req.principal, "kb.create", d["id"], ip=req.ip)
        return 201, d

    def kb_get(req, id):
        return req.tenant.kb.get(id, with_content=True)

    def kb_update(req, id):
        d = req.tenant.kb.update(id, req.text("content", max=200000), req.principal.user_id, req.text("note", max=300, required=False, default="") or "",
                                 req.text("title", max=200, required=False))
        req.tenant.audit(req.principal, "kb.update", id, detail={"version": d["current_version"]}, ip=req.ip)
        return d

    def kb_publish(req, id):
        d = req.tenant.kb.publish(id, req.principal.user_id, req.integer("version", lo=1, required=False))
        req.tenant.audit(req.principal, "kb.publish", id, detail={"version": d["published_version"]}, ip=req.ip)
        return d

    def kb_archive(req, id):
        d = req.tenant.kb.archive(id, req.principal.user_id)
        req.tenant.audit(req.principal, "kb.archive", id, ip=req.ip)
        return d

    def kb_version(req, id, ver):
        t = req.tenant
        v = t.one("SELECT version, content, note, created_at FROM p_kb_versions WHERE org_id=:org AND doc_id=:d AND version=:v", d=id, v=int(ver))
        if not v:
            raise NotFound("version not found")
        return v

    def kb_search(req):
        return {"results": req.tenant.kb.search(req.text("query", max=300))}

    # ------------------------------------------------------------------ AI management
    def ai_config_get(req):
        t = req.tenant
        cfg = t.config.get()
        if not req.principal.can("ai:write"):
            cfg.pop("system_prompt", None)                  # prompts are restricted to administrators
        cfg["api_key_set"] = t.config.has_secret("anthropic_api_key")
        return cfg

    def ai_config_put(req):
        t = req.tenant
        body = {k: v for k, v in req.json.items() if k != "version" and k != "api_key_set"}
        if body.get("model", {}).get("provider") == "anthropic" and not t.config.has_secret("anthropic_api_key"):
            raise PlatformError("save the Anthropic API key before selecting that provider", "api_key_missing")
        cur = {k: v for k, v in t.config.get().items() if k != "version"}
        merged = {k: ({**cur[k], **v} if isinstance(v, dict) and isinstance(cur.get(k), dict) else v) for k, v in body.items()}
        cfg = t.config.save({**cur, **merged}, req.principal.user_id,
                            req.text("note", max=300, required=False, default="") if "note" in req.json else "")
        t.audit(req.principal, "ai.config.update", "config", detail={"version": cfg["version"], "sections": sorted(body)}, ip=req.ip)
        return cfg

    def ai_versions(req):
        return {"items": req.tenant.config.versions()}

    def ai_rollback(req):
        t = req.tenant
        old = t.config.get_version(req.integer("version", lo=1))
        cfg = t.config.save(old, req.principal.user_id, f"rollback to v{req.json['version']}")
        t.audit(req.principal, "ai.config.rollback", "config", detail={"to": req.json["version"], "new": cfg["version"]}, ip=req.ip)
        return cfg

    def ai_secret(req):
        key = req.text("anthropic_api_key", max=300)
        if len(key) < 20 or any(ch.isspace() for ch in key):
            raise PlatformError("that does not look like a valid API key", "validation_error")
        req.tenant.config.set_secret("anthropic_api_key", key)
        req.tenant.audit(req.principal, "ai.secret.set", "anthropic_api_key", ip=req.ip)
        return {"api_key_set": True}

    def ai_usage(req):
        return req.tenant.usage.summary(req.qint("days", 30, 1, 365))

    def ai_errors(req):
        return {"items": req.tenant.usage.errors(50)}

    def ai_feedback(req):
        return req.tenant.usage.feedback(100)

    # ------------------------------------------------------------------ users, audit, events
    def users(req):
        return {"items": req.tenant.users.list()}

    def user_create(req):
        u = req.tenant.users.create(req.text("email", max=254), req.text("name", max=120, required=False, default="") or "",
                                    req.choice("role", ("admin", "agent", "analyst") if req.principal.role == "admin" else ("owner", "admin", "agent", "analyst")),
                                    req.text("password", max=200))
        req.tenant.audit(req.principal, "user.create", u["id"], detail={"role": u["role"]}, ip=req.ip)
        return 201, u

    def user_patch(req, id):
        t = req.tenant
        target = t.get("p_users", id)
        if not target:
            raise NotFound("user not found")
        if req.principal.role == "admin" and (target["role"] == "owner" or req.json.get("role") == "owner"):
            raise PlatformError("only an owner can change owners", "forbidden")
        u = t.users.update(id, req.text("role", max=20, required=False), req.text("status", max=20, required=False), req.text("name", max=120, required=False),
                           req.text("password", max=200, required=False))
        t.audit(req.principal, "user.update", id, detail=[k for k in req.json if k != "password"], ip=req.ip)
        return u

    def audit_log(req):
        return req.tenant.audit_list(req.qint("page", 1), req.qint("per_page", 50, 1, 100), req.q("action"))

    def org_events(req):
        bus = plat.bus
        sub = bus.subscribe(req.principal.org_id)

        def gen():
            end = time.monotonic() + 1800
            yield "ready", {}
            while time.monotonic() < end:
                try:
                    e = sub.get(timeout=15)
                except queue.Empty:
                    yield None
                    continue
                slim = {k: v for k, v in e.items() if k != "message"}
                if e["type"] == "message":
                    slim["role"] = e["message"]["role"]
                yield e["type"], slim
        return Stream(gen(), lambda: bus.unsubscribe(sub))

    a = r.add
    S = "staff"
    a("GET", "/api/v1/staff/overview", overview, auth=S, perm="conv:read")
    a("GET", "/api/v1/staff/analytics/{name}", analytics, auth=S, perm="analytics:read")
    a("GET", "/api/v1/staff/export/{kind}", export, auth=S, perm="analytics:read", rate="export")
    a("GET", "/api/v1/staff/conversations", convs, auth=S, perm="conv:read")
    a("GET", "/api/v1/staff/conversations/{id}", conv_detail, auth=S, perm="conv:read")
    a("POST", "/api/v1/staff/conversations/{id}/reply", reply, auth=S, perm="conv:write")
    a("POST", "/api/v1/staff/conversations/{id}/notes", note, auth=S, perm="conv:write")
    a("POST", "/api/v1/staff/conversations/{id}/status", set_status, auth=S, perm="conv:write")
    a("POST", "/api/v1/staff/conversations/{id}/assign", assign, auth=S, perm="conv:assign")
    a("POST", "/api/v1/staff/conversations/{id}/takeover", takeover, auth=S, perm="conv:write")
    a("POST", "/api/v1/staff/conversations/{id}/release", release, auth=S, perm="conv:write")
    a("GET", "/api/v1/staff/customers", customers, auth=S, perm="cust:read")
    a("GET", "/api/v1/staff/customers/{id}", customer, auth=S, perm="cust:read")
    a("GET", "/api/v1/staff/tickets", tickets, auth=S, perm="ticket:read")
    a("POST", "/api/v1/staff/tickets", ticket_create, auth=S, perm="ticket:write")
    a("GET", "/api/v1/staff/tickets/{id}", ticket_get, auth=S, perm="ticket:read")
    a("PATCH", "/api/v1/staff/tickets/{id}", ticket_patch, auth=S, perm="ticket:write")
    a("GET", "/api/v1/staff/actions", actions, auth=S, perm="action:read")
    a("POST", "/api/v1/staff/actions/{id}/decide", action_decide, auth=S, perm="action:decide")
    a("GET", "/api/v1/staff/products", products, auth=S, perm="cust:read")
    a("GET", "/api/v1/staff/orders", orders, auth=S, perm="cust:read")
    a("POST", "/api/v1/staff/import/{kind}", import_, auth=S, perm="data:import", body_limit=5_000_000)
    a("GET", "/api/v1/staff/kb/docs", kb_list, auth=S, perm="kb:read")
    a("POST", "/api/v1/staff/kb/docs", kb_create, auth=S, perm="kb:write")
    a("GET", "/api/v1/staff/kb/docs/{id}", kb_get, auth=S, perm="kb:read")
    a("PUT", "/api/v1/staff/kb/docs/{id}", kb_update, auth=S, perm="kb:write")
    a("POST", "/api/v1/staff/kb/docs/{id}/publish", kb_publish, auth=S, perm="kb:write")
    a("POST", "/api/v1/staff/kb/docs/{id}/archive", kb_archive, auth=S, perm="kb:write")
    a("GET", "/api/v1/staff/kb/docs/{id}/versions/{ver}", kb_version, auth=S, perm="kb:read")
    a("POST", "/api/v1/staff/kb/search", kb_search, auth=S, perm="kb:read")
    a("GET", "/api/v1/staff/ai/config", ai_config_get, auth=S, perm="ai:read")
    a("PUT", "/api/v1/staff/ai/config", ai_config_put, auth=S, perm="ai:write")
    a("GET", "/api/v1/staff/ai/config/versions", ai_versions, auth=S, perm="ai:write")
    a("POST", "/api/v1/staff/ai/config/rollback", ai_rollback, auth=S, perm="ai:write")
    a("PUT", "/api/v1/staff/ai/secret", ai_secret, auth=S, perm="ai:write")
    a("GET", "/api/v1/staff/ai/usage", ai_usage, auth=S, perm="ai:read")
    a("GET", "/api/v1/staff/ai/errors", ai_errors, auth=S, perm="ai:read")
    a("GET", "/api/v1/staff/ai/feedback", ai_feedback, auth=S, perm="ai:read")
    a("GET", "/api/v1/staff/users", users, auth=S, perm="users:manage")
    a("POST", "/api/v1/staff/users", user_create, auth=S, perm="users:manage")
    a("PATCH", "/api/v1/staff/users/{id}", user_patch, auth=S, perm="users:manage")
    a("GET", "/api/v1/staff/audit", audit_log, auth=S, perm="audit:read")
    a("GET", "/api/v1/staff/events", org_events, auth=S, perm="conv:read")
