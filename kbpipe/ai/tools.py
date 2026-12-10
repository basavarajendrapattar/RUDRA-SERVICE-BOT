"""Tools the model may call.

Security model: the model supplies only *arguments*. The customer, organisation and conversation come from the authenticated
session (ToolContext), so an injected prompt cannot read someone else's order. Consequential actions are staged by the tool and
executed by the orchestrator only after the customer's explicit confirmation on the next turn."""
from __future__ import annotations

from dataclasses import dataclass, field

from ..saas.core import NotFound, PlatformError

SYMBOL = {"INR": "₹", "USD": "$", "EUR": "€", "GBP": "£"}
CATEGORIES = {"delivery", "damaged", "defect", "refund", "return", "payment", "account", "product", "complaint", "other"}


def money(cents, cur="INR") -> str:
    return f"{SYMBOL.get(cur, cur + ' ')}{(cents or 0) / 100:,.2f}"


@dataclass
class ToolContext:
    tenant: object
    customer_id: str
    conversation_id: str
    verified: bool
    state: dict
    rules: dict
    results: list = field(default_factory=list)       # every tool result this turn (feeds the verifier)
    kb_hits: int = 0


def _need_verified(ctx):
    if ctx.rules.get("require_verified_for_orders", True) and not ctx.verified:
        return {"error": "verification_required", "message": "The customer must verify their identity (email and order number) first."}


def _order_view(o: dict) -> dict:
    cur = o.get("currency", "INR")
    sh = o.get("shipment")
    return {"order_number": o["number"], "status": o["status"], "payment_status": o["payment_status"], "total": money(o["total_cents"], cur),
            "total_cents": o["total_cents"], "placed_at": o["placed_at"], "delivered_at": o["delivered_at"],
            "items": [{"name": i["name"], "sku": i["sku"], "qty": i["qty"], "price": money(i["price_cents"], cur)} for i in o["items"]],
            "shipment": ({"carrier": sh["carrier"], "tracking_no": sh["tracking_no"], "status": sh["status"], "eta": sh["eta"], "events": sh["events"][-3:]} if sh else None)}


def lookup_order(ctx, a):
    if (e := _need_verified(ctx)):
        return e
    o = ctx.tenant.commerce.order(str(a.get("order_number", "")), ctx.customer_id)
    if not o:
        return {"error": "not_found", "message": "No order with that number exists on this customer's account."}
    ctx.state["last_order"] = o["number"]
    return _order_view(o)


def list_my_orders(ctx, a):
    if (e := _need_verified(ctx)):
        return e
    rows = ctx.tenant.commerce.orders_for(ctx.customer_id, 5)
    return {"orders": [{"number": r["number"], "status": r["status"], "total": money(r["total_cents"], r["currency"]), "placed_at": r["placed_at"]} for r in rows]}


def search_knowledge(ctx, a):
    hits = ctx.tenant.kb.search(str(a.get("query", ""))[:300])
    ctx.kb_hits += len(hits)
    return {"results": [{"title": h["title"], "doc_id": h["doc_id"], "text": h["text"][:900]} for h in hits]}


def search_products(ctx, a):
    rows = ctx.tenant.commerce.search_products(str(a.get("query", ""))[:200])
    return {"products": [{"sku": r["sku"], "name": r["name"], "price": money(r["price_cents"], r["currency"]), "price_cents": r["price_cents"],
                          "in_stock": r["stock"] > 0, "description": (r["description"] or "")[:300]} for r in rows]}


def _stage(kind):
    def fn(ctx, a):
        if (e := _need_verified(ctx)):
            return e
        number = str(a.get("order_number", "")).strip()
        amount = a.get("amount_cents")
        if kind == "refund" and amount is not None and not isinstance(amount, int):
            return {"error": "invalid", "message": "amount_cents must be an integer"}
        try:
            prev = ctx.tenant.actions.preview(kind, number, ctx.customer_id, amount)
        except NotFound:
            return {"error": "not_found", "message": "No order with that number exists on this customer's account."}
        order = prev["order"]
        if prev["decision"] == "denied":                          # nothing to confirm: record the refusal and tell the customer why
            res = ctx.tenant.actions.request(kind, number, ctx.customer_id, ctx.conversation_id, str(a.get("reason", ""))[:500], "ai", amount)
            return {"decision": "denied", "code": prev["code"], "order_number": number, "action_id": res["id"]}
        ctx.state["pending"] = {"kind": kind, "order_number": number, "reason": str(a.get("reason", ""))[:500], "amount_cents": amount}
        return {"needs_confirmation": True, "action": kind, "order_number": number, "order_total": money(order["total_cents"], order["currency"]),
                "requires_review": prev["decision"] == "pending_approval",
                "instruction": "Ask the customer to confirm. Do not say the request has been made until it is confirmed."}
    return fn


def create_ticket(ctx, a):
    cat = a.get("category", "other")
    pri = a.get("priority", "normal")
    if pri not in ("low", "normal", "high"):
        pri = "normal"
    order_number = a.get("order_number") or None
    if order_number and (e := _need_verified(ctx)):
        return e
    try:
        t = ctx.tenant.tickets.create(str(a.get("subject", ""))[:200], str(a.get("description", ""))[:4000], cat if cat in CATEGORIES else "other", pri,
                                      ctx.customer_id, ctx.conversation_id, order_number, created_by="ai")
    except (NotFound, PlatformError) as e:
        return {"error": "invalid", "message": str(e)}
    return {"ticket_id": t["id"], "number": t["number"], "priority": t["priority"], "due_at": t["due_at"], "status": t["status"]}


def handoff_to_human(ctx, a):
    ctx.tenant.convs.request_handoff(ctx.conversation_id, str(a.get("reason", ""))[:300])
    ctx.state["handoff"] = True
    return {"handoff": True}


def _schema(props, required=()):
    return {"type": "object", "properties": props, "required": list(required)}


_S = {"type": "string"}
TOOLS = {
    "lookup_order": ("Get status, payment status, items and shipment for ONE of the customer's own orders. Use for order status and tracking questions.",
                     _schema({"order_number": _S}, ["order_number"]), lookup_order),
    "list_my_orders": ("List the customer's recent orders when they have not said which order they mean.", _schema({}), list_my_orders),
    "search_knowledge": ("Search the approved knowledge base (policies, shipping, returns, FAQs, product docs). Answer policy questions only from these results.",
                         _schema({"query": _S}, ["query"]), search_knowledge),
    "search_products": ("Search the product catalogue by name or description.", _schema({"query": _S}, ["query"]), search_products),
    "request_refund": ("Start a refund request for an order. This only STAGES the request; the customer must confirm before anything happens.",
                       _schema({"order_number": _S, "reason": _S, "amount_cents": {"type": "integer"}}, ["order_number", "reason"]), _stage("refund")),
    "request_return": ("Start a return request for a delivered order. Stages only; the customer must confirm.",
                       _schema({"order_number": _S, "reason": _S}, ["order_number", "reason"]), _stage("return")),
    "request_cancellation": ("Request cancellation of an order that has not shipped. Stages only; the customer must confirm.",
                             _schema({"order_number": _S, "reason": _S}, ["order_number", "reason"]), _stage("cancel")),
    "create_ticket": ("Open a support ticket for a problem you cannot resolve in chat.",
                      _schema({"subject": _S, "description": _S, "category": {"type": "string", "enum": sorted(CATEGORIES)},
                               "priority": {"type": "string", "enum": ["low", "normal", "high"]}, "order_number": _S}, ["subject", "description"]), create_ticket),
    "handoff_to_human": ("Transfer the conversation to a human agent. Use when the customer asks, or for sensitive or unresolved issues.",
                         _schema({"reason": _S}, ["reason"]), handoff_to_human),
}


def specs() -> list[dict]:
    return [{"name": n, "description": d, "input_schema": s} for n, (d, s, _) in TOOLS.items()]


def run(ctx: ToolContext, name: str, args: dict) -> dict:
    if name not in TOOLS:
        res = {"error": "unknown_tool", "message": f"no tool named {name}"}
    else:
        try:
            res = TOOLS[name][2](ctx, args if isinstance(args, dict) else {})
        except Exception as exc:  # noqa: BLE001  a tool failure must never crash the conversation
            ctx.tenant.plat.audit(ctx.tenant.org_id, "ai", "ai", f"tool.{name}", ctx.conversation_id, "error", {"error": type(exc).__name__})
            res = {"error": "tool_failed", "message": "That lookup failed. Offer to connect the customer with a human agent."}
    ctx.results.append({"tool": name, "result": res})
    return res


def execute_pending(ctx: ToolContext) -> dict:
    """Runs a staged action after the customer confirmed. Idempotent per (conversation, action, order)."""
    p = ctx.state.pop("pending", None)
    if not p:
        return {"error": "nothing_pending", "message": "There is nothing waiting for confirmation."}
    key = f"{ctx.conversation_id}:{p['kind']}:{p['order_number']}"
    try:
        r = ctx.tenant.actions.request(p["kind"], p["order_number"], ctx.customer_id, ctx.conversation_id, p["reason"], "ai", p["amount_cents"], key)
    except (NotFound, PlatformError) as e:
        res = {"error": "failed", "message": str(e)}
    else:
        res = {"kind": p["kind"], "order_number": p["order_number"], "status": r["status"], "code": r.get("code"), "action_id": r["id"]}
    ctx.results.append({"tool": "execute_confirmed_action", "result": res})
    return res
