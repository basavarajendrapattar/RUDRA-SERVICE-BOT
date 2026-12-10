"""LLM providers behind one small interface.

Canonical message format is Anthropic-style: {"role": "user"|"assistant", "content": str | [blocks]} with blocks of type
text / tool_use / tool_result. `Completion` carries text, tool calls and token usage.
"""
from __future__ import annotations

import json
import os
import re
import socket
import urllib.error
import urllib.request
from dataclasses import dataclass, field

from ..chat import nlu


class ProviderError(Exception):
    def __init__(self, message, retryable=False, status=None):
        super().__init__(message)
        self.retryable, self.status = retryable, status


@dataclass
class Completion:
    text: str = ""
    tool_calls: list = field(default_factory=list)       # [{"id","name","input"}]
    input_tokens: int = 0
    output_tokens: int = 0
    stop: str = "end"


class Provider:
    name = "base"

    def complete(self, system: str, messages: list, tools: list, max_tokens: int, temperature: float, timeout: float,
                 context: dict | None = None) -> Completion:
        raise NotImplementedError


# ------------------------------------------------------------------------------------------------ Anthropic
class AnthropicProvider(Provider):
    name = "anthropic"
    VERSION = "2023-06-01"

    def __init__(self, api_key: str, model: str, base_url: str | None = None):
        if not api_key:
            raise ProviderError("Anthropic API key is not configured for this organisation")
        self.key, self.model = api_key, model
        # The endpoint is deployment configuration (environment), never tenant-editable: an admin-chosen URL would be an SSRF vector.
        self.base = (base_url or os.environ.get("KB_ANTHROPIC_BASE_URL") or "https://api.anthropic.com").rstrip("/")

    def complete(self, system, messages, tools, max_tokens, temperature, timeout, context=None) -> Completion:
        body = {"model": self.model, "max_tokens": max_tokens, "temperature": temperature, "system": system, "messages": messages}
        if tools:
            body["tools"] = tools
        req = urllib.request.Request(self.base + "/v1/messages", data=json.dumps(body).encode(), method="POST",
                                     headers={"content-type": "application/json", "x-api-key": self.key, "anthropic-version": self.VERSION})
        last = None
        for attempt in range(2):                                   # one retry for transient failures
            try:
                with urllib.request.urlopen(req, timeout=timeout) as r:
                    data = json.loads(r.read().decode())
                break
            except urllib.error.HTTPError as e:
                retry = e.code in (429, 500, 502, 503, 529)
                last = ProviderError(f"provider returned HTTP {e.code}", retryable=retry, status=e.code)
                if not retry:
                    raise last
            except (urllib.error.URLError, socket.timeout, TimeoutError, ConnectionError) as e:
                last = ProviderError(f"provider unreachable: {type(e).__name__}", retryable=True)
            except json.JSONDecodeError:
                raise ProviderError("provider returned invalid JSON")
        else:
            raise last
        text, calls = [], []
        for b in data.get("content", []):
            if b.get("type") == "text":
                text.append(b.get("text", ""))
            elif b.get("type") == "tool_use":
                calls.append({"id": b["id"], "name": b["name"], "input": b.get("input") or {}})
        u = data.get("usage") or {}
        return Completion("".join(text).strip(), calls, int(u.get("input_tokens", 0)), int(u.get("output_tokens", 0)), data.get("stop_reason", "end"))


# ------------------------------------------------------------------------------------------------ Offline
_STOP = set("the a an is are was were be to of and or in on for my your our you i we it this that with at by from have has had do does did can could would "
            "will what when where how why which who please about tell me know want need get".split())


_INFO = re.compile(r"\b(policy|policies|how (long|many|much|do|does|can)|what (is|are|if)|when (can|do|will)|do you|are (returns|refunds)|eligible|allowed|window|\?)", re.I)
_ACTION = re.compile(r"\b(i want|i need|i'd like|i would like|i wish|please (refund|return|cancel)|(refund|return|cancel) (it|this|that|my|the)|start a|submit|process my|raise a)\b", re.I)


def _sentences(text: str) -> list[str]:
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n+", text) if s.strip()]


def best_sentences(text: str, query: str, n=2) -> str:
    q = {w for w in re.findall(r"\w+", query.lower()) if w not in _STOP and len(w) > 2}
    ss = _sentences(text)
    scored = sorted(range(len(ss)), key=lambda i: (-len(q & set(re.findall(r"\w+", ss[i].lower()))), i))
    keep = sorted(scored[:n])
    return " ".join(ss[i] for i in keep)[:600]


class OfflineProvider(Provider):
    """Deterministic, rules-based stand-in used for tests, demos and as a safe default when no LLM key is configured.
    It does exactly what a well-behaved model would: choose tools from the customer's intent, then phrase only tool results.
    Replies are English; use a real provider for free-form multilingual generation."""
    name = "offline"

    def __init__(self, langs=("en", "hi", "es", "fr", "de", "pt", "kn", "ta", "te")):
        self.lex = nlu.get_lex(tuple(langs))

    # ---- decision
    def complete(self, system, messages, tools, max_tokens, temperature, timeout, context=None) -> Completion:
        ctx = context or {}
        last = messages[-1]
        inp = len(system) // 4 + sum(len(json.dumps(m["content"])) for m in messages) // 4
        if ctx.get("action_result"):
            c = Completion(self._compose_action(ctx["action_result"]))
        elif isinstance(last["content"], list) and any(b.get("type") == "tool_result" for b in last["content"]):
            c = Completion(self._compose(messages, ctx))
        else:
            c = self._decide(last["content"] if isinstance(last["content"], str) else "", ctx)
        c.input_tokens, c.output_tokens = inp, max(1, (len(c.text) + len(json.dumps(c.tool_calls))) // 4)
        return c

    def _decide(self, text: str, ctx: dict) -> Completion:
        a = nlu.analyze(text, self.lex)
        orders = [e["raw"] for e in a["entities"] if e["kind"] == "order_id" and not e["negated"]]
        order = orders[-1] if orders else ctx.get("last_order")
        calls = []

        def call(name, **kw):
            calls.append({"id": f"off_{len(calls)}", "name": name, "input": kw})

        if ctx.get("declined_pending"):
            return Completion("No problem. I haven't taken any action. Is there anything else I can help with?")
        social = a["social"]
        intents = []
        for seg in a["segments"]:
            if seg["ranked"] and seg["ranked"][0][1] >= 0.45 and seg["ranked"][0][0] not in intents:
                intents.append(seg["ranked"][0][0])
        if social.get("greet") and not intents:
            return Completion(ctx.get("greeting") or "Hi! How can I help you today?")
        if social.get("thanks") and not intents:
            return Completion("You're welcome! Let me know if there's anything else.")
        for it in intents:
            if it == "human_agent":
                call("handoff_to_human", reason="customer asked for a human")
            elif it in ("refund", "return_exchange", "cancel"):
                tool = {"refund": "request_refund", "return_exchange": "request_return", "cancel": "request_cancellation"}[it]
                if not orders and (a["question"] or _INFO.search(text)) and not _ACTION.search(text):
                    call("search_knowledge", query=text)           # "what is your refund policy?" is informational, even mid-conversation about an order
                    continue
                if not order:
                    return Completion("Happy to help with that. Which order is it for? Please share the order number from your confirmation email.")
                call(tool, order_number=order, reason=text[:300])
            elif it == "order_status":
                if order:
                    call("lookup_order", order_number=order)
                elif ctx.get("verified"):
                    call("list_my_orders")
                else:
                    return Completion("I can check that for you. Please share your order number, and I'll need to verify your identity with the email on the order.")
            elif it == "product_info":
                call("search_products", query=text)
                call("search_knowledge", query=text)
            else:                                                  # payment_issue, invoice, account_access
                call("search_knowledge", query=text)
        if not calls:
            call("search_knowledge", query=text)
        return Completion(tool_calls=calls, stop="tool_use")

    # ---- phrasing: only from tool results
    def _compose_action(self, r: dict) -> str:
        kind = {"refund": "refund", "return": "return", "cancel": "cancellation"}.get(r.get("kind"), "request")
        n = r.get("order_number")
        st, code = r.get("status"), r.get("code")
        if r.get("error"):
            return r.get("message") or "I couldn't complete that request. A team member can help; would you like me to hand this over?"
        if st == "approved":
            return f"Done. Your {kind} request for order {n} is approved. We'll confirm the next steps here as soon as it is processed."
        if st == "pending_approval":
            return f"I've submitted your {kind} request for order {n} to our team for review. A human agent has to approve it, and you'll get an update in this chat."
        return self._denial(kind, n, code)

    @staticmethod
    def _denial(kind, n, code) -> str:
        why = {"duplicate": "there is already an open request for that order",
               "not_cancellable": "the order has already moved past the point where it can be cancelled",
               "not_paid": "I can't see a captured payment on that order",
               "bad_amount": "the amount isn't valid for that order",
               "cancelled": "the order was cancelled",
               "not_delivered": "the order hasn't been delivered yet",
               "outside_window": "it is outside the return window"}.get(code, "it doesn't meet our policy")
        return f"I'm not able to start a {kind} for order {n} because {why}. I can connect you with a team member or open a ticket if you'd like."

    def _compose(self, messages: list, ctx: dict) -> str:
        names = {}
        for m in messages:
            if m["role"] == "assistant" and isinstance(m["content"], list):
                for b in m["content"]:
                    if b.get("type") == "tool_use":
                        names[b["id"]] = b["name"]
        query = next((m["content"] for m in reversed(messages) if m["role"] == "user" and isinstance(m["content"], str)), "")
        out = []
        for b in messages[-1]["content"]:
            if b.get("type") != "tool_result":
                continue
            r, name = json.loads(b["content"]), names.get(b["tool_use_id"], "")
            out.append(self._phrase(name, r, query))
        return "\n\n".join(x for x in out if x)

    def _phrase(self, name: str, r: dict, query: str) -> str:
        if r.get("error") == "verification_required":
            return "To share order details I first need to verify your identity. Please use the verify option with the email on the order and your order number."
        if r.get("error") == "not_found":
            return "I couldn't find that order on your account. Could you double-check the number?"
        if r.get("error"):
            return r.get("message", "I couldn't complete that.")
        if name == "lookup_order":
            o = r
            s = f"Order {o['order_number']}: status is {o['status'].replace('_', ' ')}, payment is {o['payment_status']}, total {o['total']}."
            if o.get("items"):
                s += " Items: " + ", ".join(f"{i['name']} x{i['qty']}" for i in o["items"]) + "."
            sh = o.get("shipment")
            if sh:
                s += f" Shipment via {sh.get('carrier') or 'the carrier'}" + (f", tracking {sh['tracking_no']}" if sh.get("tracking_no") else "")
                s += f", status {sh.get('status') or 'unknown'}" + (f", estimated delivery {sh['eta']}" if sh.get("eta") else "") + "."
                if sh.get("events"):
                    e = sh["events"][-1]
                    s += f" Latest update: {e.get('status') or e.get('event') or ''} {('at ' + e['location']) if e.get('location') else ''}".rstrip() + "."
            return s
        if name == "list_my_orders":
            if not r["orders"]:
                return "I don't see any orders on your account yet."
            return "Here are your recent orders: " + "; ".join(f"{o['number']} ({o['status'].replace('_', ' ')}, {o['total']})" for o in r["orders"][:5]) + ". Which one do you mean?"
        if name in ("request_refund", "request_return", "request_cancellation"):
            if r.get("needs_confirmation"):
                kind = {"refund": "refund", "return": "return", "cancel": "cancellation"}[r["action"]]
                extra = " It will need approval from our team." if r.get("requires_review") else ""
                return f"I can submit a {kind} request for order {r['order_number']} ({r['order_total']}).{extra} Shall I go ahead? Reply yes to confirm or no to cancel."
            return self._denial({"request_refund": "refund", "request_return": "return", "request_cancellation": "cancellation"}[name], r.get("order_number"), r.get("code"))
        if name == "search_knowledge":
            if not r["results"]:
                return "I don't have verified information on that yet. I can connect you with a team member or open a support ticket. Which would you prefer?"
            return best_sentences(r["results"][0]["text"], query)
        if name == "search_products":
            if not r["products"]:
                return ""
            return "Here's what I found: " + "; ".join(f"{p['name']} at {p['price']}" + (" (in stock)" if p["in_stock"] else " (out of stock)") for p in r["products"][:3]) + "."
        if name == "create_ticket":
            return f"I've opened ticket #{r['number']} with {r['priority']} priority. We aim to resolve it by {r['due_at'][:10]}."
        if name == "handoff_to_human":
            return "I've asked a human agent to join this conversation. They'll reply here shortly."
        return ""


def make_provider(tenant, factory=None) -> Provider:
    cfg = tenant.config.get()["model"]
    if factory:
        p = factory(tenant, cfg)
        if p:
            return p
    if cfg["provider"] == "anthropic":
        return AnthropicProvider(tenant.config.secret("anthropic_api_key") or "", cfg["name"])
    return OfflineProvider()
