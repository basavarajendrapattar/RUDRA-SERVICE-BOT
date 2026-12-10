"""Configurable business rules for consequential actions. Pure functions: the model never decides these outcomes."""
from __future__ import annotations

from datetime import timedelta

from ..timeutil import parse_ts

DEFAULT_RULES = {
    "return_window_days": 30,
    "refund_auto_limit_cents": 500000,            # at or below -> approved automatically; above -> human approval
    "outside_window": "review",                   # review (human decides) | deny
    "cancel_auto": True,
    "cancellable_statuses": ["placed", "processing"],
    "require_verified_for_orders": True,
    "sla_hours": {"urgent": 4, "high": 8, "normal": 24, "low": 72},
}


def _step(trace, rule, ok, detail):
    trace.append({"rule": rule, "passed": ok, "detail": detail})
    return ok


def evaluate(kind: str, order: dict, rules: dict, now, existing: list[dict], amount_cents: int | None = None) -> dict:
    """Returns {decision: approved|pending_approval|denied, code, trace}. Codes are stable keys the reply templates map to."""
    trace: list[dict] = []
    amount = order["total_cents"] if amount_cents is None else amount_cents
    dup = [a for a in existing if a["kind"] == kind and a["status"] in ("pending_approval", "approved")]
    if not _step(trace, "no_duplicate_request", not dup, f"{len(dup)} open {kind} request(s) for this order"):
        return {"decision": "denied", "code": "duplicate", "trace": trace}
    status, paid = order["status"], order.get("payment_status")
    if kind == "cancel":
        ok = status in rules["cancellable_statuses"]
        if not _step(trace, "cancellable_status", ok, f"order status is {status}; cancellable: {rules['cancellable_statuses']}"):
            return {"decision": "denied", "code": "not_cancellable", "trace": trace}
        return {"decision": "approved" if rules["cancel_auto"] else "pending_approval", "code": "cancel_ok", "trace": trace}
    if kind in ("refund", "return"):
        if kind == "refund":
            if not _step(trace, "payment_captured", paid in ("paid", "partially_refunded"), f"payment status is {paid}"):
                return {"decision": "denied", "code": "not_paid", "trace": trace}
            if not _step(trace, "amount_within_order_total", 0 < amount <= order["total_cents"], f"amount {amount} vs total {order['total_cents']}"):
                return {"decision": "denied", "code": "bad_amount", "trace": trace}
        if status == "cancelled":
            if kind == "return":
                _step(trace, "order_not_cancelled", False, "order was cancelled")
                return {"decision": "denied", "code": "cancelled", "trace": trace}
        elif status != "delivered":
            _step(trace, "order_delivered", False, f"order status is {status}")
            return {"decision": "denied", "code": "not_delivered", "trace": trace}
        else:
            ref = parse_ts(order["delivered_at"]) if order.get("delivered_at") else None
            within = ref is not None and now - ref <= timedelta(days=rules["return_window_days"])
            if not _step(trace, "within_return_window", within, f"delivered {order.get('delivered_at')}, window {rules['return_window_days']} days"):
                if rules["outside_window"] == "deny":
                    return {"decision": "denied", "code": "outside_window", "trace": trace}
                return {"decision": "pending_approval", "code": "outside_window_review", "trace": trace}
        if kind == "refund":
            auto = amount <= rules["refund_auto_limit_cents"]
            _step(trace, "within_auto_approval_limit", auto, f"amount {amount} vs limit {rules['refund_auto_limit_cents']}")
            return {"decision": "approved" if auto else "pending_approval", "code": "refund_ok" if auto else "refund_review", "trace": trace}
        return {"decision": "approved", "code": "return_ok", "trace": trace}
    return {"decision": "denied", "code": "unsupported", "trace": trace}
