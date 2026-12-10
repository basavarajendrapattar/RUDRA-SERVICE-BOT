"""Customer-facing endpoints. The customer is always the authenticated session's customer, never a request parameter."""
from __future__ import annotations

import hashlib
import os
import queue
import secrets
import threading
import time
from collections import defaultdict
from pathlib import Path

from ..ai.orchestrator import Orchestrator
from ..saas.core import Forbidden, NotFound, PlatformError
from ..saas.tenant import PRIORITIES
from ..ai.tools import CATEGORIES
from .http import MAX_UPLOAD, Raw, Stream

_locks: dict = defaultdict(threading.Lock)
_locks_guard = threading.Lock()
MAGIC = [(b"\x89PNG\r\n\x1a\n", "image/png", "png"), (b"\xff\xd8\xff", "image/jpeg", "jpg"), (b"GIF8", "image/gif", "gif"),
         (b"%PDF-", "application/pdf", "pdf")]


def conv_lock(conv_id: str) -> threading.Lock:
    with _locks_guard:
        return _locks[conv_id]


def sniff(data: bytes):
    for sig, mime, ext in MAGIC:
        if data.startswith(sig):
            return mime, ext
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp", "webp"
    return None


def public_message(m: dict) -> dict:
    return {"id": m["id"], "seq": m["seq"], "role": m["role"], "text": m["text"], "created_at": m["created_at"], "meta": {
        k: v for k, v in (m.get("meta") or {}).items() if k in ("event", "attachment", "greeting", "escalation", "approved")}}


def chunks(text: str, n=3):
    words = text.split(" ")
    for i in range(0, len(words), n):
        yield " ".join(words[i:i + n]) + (" " if i + n < len(words) else "")


def register(r, plat):
    delay = float(os.environ.get("KB_STREAM_DELAY_MS", "12")) / 1000

    def own_conv(req, cid):
        return req.tenant.convs.get(cid, req.principal.customer_id)

    # ---- identity
    def verify(req):
        return plat.upgrade_customer_session(req.token, req.text("email", max=254), req.text("order_number", max=60), req.ip)

    # ---- conversations
    def list_convs(req):
        return {"items": req.tenant.convs.for_customer(req.principal.customer_id)}

    def create_conv(req):
        t = req.tenant
        c = t.convs.create(req.principal.customer_id, "web", req.text("subject", max=200, required=False))
        t.convs.add_message(c["id"], "ai", t.config.get()["behaviour"]["greeting"], meta={"greeting": 1})
        return 201, {"id": c["id"], "status": c["status"]}

    def get_messages(req, id):
        c = own_conv(req, id)
        after = req.qint("after", 0, 0)
        return {"conversation": {"id": c["id"], "status": c["status"], "assigned": bool(c["assignee_id"]), "csat": c["csat"]},
                "messages": [public_message(m) for m in req.tenant.convs.messages(id, after)]}

    def post_message(req, id):
        own_conv(req, id)
        text = req.text("text", max=4000)
        t, p = req.tenant, req.principal
        orch = Orchestrator(t)
        if "text/event-stream" in req.headers.get("accept", ""):
            q: queue.Queue = queue.Queue()

            def work():
                try:
                    with conv_lock(id):
                        res = orch.respond(id, p.customer_id, p.verified, text, lambda ev, d: q.put((ev, d)))
                    q.put(("done", {"mode": res["mode"], "handoff": res["handoff"]}))
                except PlatformError as e:
                    q.put(("error", {"code": e.code, "message": str(e)}))
                except Exception:  # noqa: BLE001
                    plat_log = __import__("logging").getLogger("kbpipe.api")
                    plat_log.exception("stream failure")
                    q.put(("error", {"code": "internal_error", "message": "something went wrong"}))
                q.put(None)

            threading.Thread(target=work, daemon=True).start()

            def gen():
                deadline = time.monotonic() + 120
                while time.monotonic() < deadline:
                    try:
                        item = q.get(timeout=10)
                    except queue.Empty:
                        yield None
                        continue
                    if item is None:
                        return
                    ev, d = item
                    if ev == "message":
                        yield "message", public_message(d)
                    elif ev == "final":
                        for ch in chunks(d["text"]):
                            yield "token", {"text": ch}
                            if delay:
                                time.sleep(delay)
                        yield "final", public_message(d)
                    else:
                        yield ev, d
            return Stream(gen())
        with conv_lock(id):
            res = orch.respond(id, p.customer_id, p.verified, text)
        return {"mode": res["mode"], "handoff": res["handoff"], "message": public_message(res["message"]) if res["message"] else None}

    def events(req, id):
        own_conv(req, id)
        bus = plat.bus
        sub = bus.subscribe(req.principal.org_id, id)

        def gen():
            end = time.monotonic() + 1800
            yield "ready", {"conversation_id": id}
            while time.monotonic() < end:
                try:
                    e = sub.get(timeout=15)
                except queue.Empty:
                    yield None
                    continue
                if e["type"] == "message":
                    if e["message"]["role"] in ("agent", "system", "ai"):
                        yield "message", public_message(e["message"])
                elif e["type"] in ("conversation.updated", "handoff"):
                    c = req.tenant.get("p_conversations", id)
                    yield "status", {"status": c["status"], "assigned": bool(c["assignee_id"])}
        return Stream(gen(), lambda: bus.unsubscribe(sub))

    def handoff(req, id):
        own_conv(req, id)
        c = req.tenant.convs.request_handoff(id, "customer requested a human")
        return {"status": c["status"]}

    def csat(req, id):
        return req.tenant.convs.csat(id, req.integer("rating", lo=1, hi=5), req.text("comment", max=1000, required=False), req.principal.customer_id)

    def msg_feedback(req, id, mid):
        up = req.json.get("up")
        if not isinstance(up, bool):
            raise PlatformError("'up' must be true or false", "validation_error")
        return req.tenant.convs.message_feedback(id, mid, up, req.text("comment", max=1000, required=False), req.principal.customer_id)

    # ---- orders & tickets
    def orders(req):
        if not req.principal.verified:
            raise Forbidden("verify your identity to see your orders", "verification_required")
        return {"items": req.tenant.commerce.orders_for(req.principal.customer_id)}

    def order(req, number):
        if not req.principal.verified:
            raise Forbidden("verify your identity to see your orders", "verification_required")
        o = req.tenant.commerce.order(number, req.principal.customer_id)
        if not o:
            raise NotFound("order not found")
        return {k: o[k] for k in ("number", "status", "payment_status", "total_cents", "currency", "placed_at", "delivered_at", "items", "shipment")}

    def tickets(req):
        rows = req.tenant.tickets.list(customer_id=req.principal.customer_id, per=50)["items"]
        return {"items": [{k: x[k] for k in ("id", "number", "subject", "category", "priority", "status", "due_at", "created_at")} for x in rows]}

    def create_ticket(req):
        cat = req.choice("category", CATEGORIES, required=False, default="other")
        order_no = req.text("order_number", max=60, required=False)
        if order_no and not req.principal.verified:
            raise Forbidden("verify your identity to attach an order", "verification_required")
        tk = req.tenant.tickets.create(req.text("subject", max=200), req.text("description", max=4000, required=False, default="") or "", cat, "normal",
                                       req.principal.customer_id, req.text("conversation_id", max=40, required=False), order_no)
        return 201, {"id": tk["id"], "number": tk["number"], "status": tk["status"], "due_at": tk["due_at"]}

    def ticket(req, id):
        x = req.tenant.tickets.get(id, req.principal.customer_id)
        return {k: x[k] for k in ("id", "number", "subject", "description", "category", "priority", "status", "due_at", "created_at", "order_number")}

    # ---- uploads
    def upload(req, id):
        t = req.tenant
        c = own_conv(req, id)
        data = req.raw
        if not data or len(data) > MAX_UPLOAD:
            raise PlatformError(f"file must be between 1 byte and {MAX_UPLOAD // 1_000_000} MB", "invalid_upload")
        kind = sniff(data)
        if not kind:
            raise PlatformError("only PNG, JPEG, GIF, WebP images and PDF documents are accepted", "unsupported_file_type")
        mime, ext = kind
        name = os.path.basename(req.q("filename", "attachment") or "attachment")[:80]
        name = "".join(ch for ch in name if ch.isalnum() or ch in " ._-") or "attachment"
        uid = "upl_" + secrets.token_hex(8)
        d = Path(plat.state_dir) / "uploads" / t.org_id
        d.mkdir(parents=True, exist_ok=True)
        path = d / f"{uid}.{ext}"
        path.write_bytes(data)
        t.insert("p_uploads", id=uid, conversation_id=id, customer_id=req.principal.customer_id, filename=name, mime=mime, size=len(data),
                 sha256=hashlib.sha256(data).hexdigest(), path=str(path), created_at=t.stamp())
        t.convs.add_message(id, "customer", f"Attached: {name}", meta={"attachment": {"id": uid, "name": name, "mime": mime, "size": len(data)}})
        if c["status"] == "ai":
            t.convs.add_message(id, "ai", "Thanks, I've attached that for our team to review. Tell me what it shows, or ask for a human agent if you'd like someone to look now.")
        t.plat.audit(t.org_id, req.principal.customer_id, "customer", "upload.create", uid, "ok", {"mime": mime, "size": len(data)}, req.ip)
        return 201, {"id": uid, "name": name, "mime": mime, "size": len(data)}

    def get_upload(req, id):
        t = req.tenant
        u = t.get("p_uploads", id)
        if not u:
            raise NotFound("file not found")
        if req.principal.kind == "customer":
            if u["customer_id"] != req.principal.customer_id:
                raise NotFound("file not found")
        elif not req.principal.can("conv:read"):
            raise Forbidden("you do not have permission to do this")
        body = Path(u["path"]).read_bytes()
        disp = "inline" if u["mime"].startswith("image/") else "attachment"
        return Raw(body, u["mime"], 200, {"Content-Disposition": f'{disp}; filename="{u["filename"]}"', "Content-Security-Policy": "sandbox; default-src 'none'"})

    a = r.add
    C = "customer"
    a("POST", "/api/v1/customer/verify", verify, auth=C, rate="auth")
    a("GET", "/api/v1/customer/conversations", list_convs, auth=C)
    a("POST", "/api/v1/customer/conversations", create_conv, auth=C)
    a("GET", "/api/v1/customer/conversations/{id}/messages", get_messages, auth=C)
    a("POST", "/api/v1/customer/conversations/{id}/messages", post_message, auth=C, rate="chat")
    a("GET", "/api/v1/customer/conversations/{id}/events", events, auth=C)
    a("POST", "/api/v1/customer/conversations/{id}/handoff", handoff, auth=C)
    a("POST", "/api/v1/customer/conversations/{id}/feedback", csat, auth=C)
    a("POST", "/api/v1/customer/conversations/{id}/messages/{mid}/feedback", msg_feedback, auth=C)
    a("POST", "/api/v1/customer/conversations/{id}/uploads", upload, auth=C, rate="upload", body_limit=MAX_UPLOAD + 1024)
    a("GET", "/api/v1/customer/orders", orders, auth=C)
    a("GET", "/api/v1/customer/orders/{number}", order, auth=C)
    a("GET", "/api/v1/customer/tickets", tickets, auth=C)
    a("POST", "/api/v1/customer/tickets", create_ticket, auth=C)
    a("GET", "/api/v1/customer/tickets/{id}", ticket, auth=C)
    a("GET", "/api/v1/uploads/{id}", get_upload, auth="any")
