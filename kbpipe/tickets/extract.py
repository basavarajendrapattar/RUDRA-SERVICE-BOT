"""Conversation -> issue drafts. Pure functions, no I/O.

Nothing is invented: every value comes from a customer turn, the customer profile, an uploaded file (via the
media case) or an optional CRM hook, and carries its source. Missing mandatory values are reported, never filled."""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from ..media.compare import fmt
from ..media.extract import Extractor, lines_from_text
from .settings import FAMILY

# ----------------------------------------------------------------------------------------------- categories
_PRECEDENCE = ["unauthorized_charge", "double_charge", "payment_failure", "lost_package", "damaged_item",
               "wrong_item", "product_defect", "account_access", "technical_error", "delivery_delay",
               "cancellation", "return_exchange", "refund", "invoice_request"]
_CAT_PATTERNS: dict[str, list[str]] = {
    "unauthorized_charge": [r"unauthori[sz]ed", r"did(?:n'?t| not) (?:authori[sz]e|make)", r"\bfraud", r"\bscam",
                            r"someone (?:else )?(?:used|charged|hacked)", r"account (?:was )?hacked"],
    "double_charge": [r"charged (?:me )?(?:twice|two times|double)", r"double[- ]?charg", r"(?:debited|deducted|billed) twice",
                      r"duplicate (?:payment|charge|debit)", r"paid twice"],
    "payment_failure": [r"payment (?:has )?(?:failed|failure|declined|did(?:n'?t| not) go through|not (?:going|successful))",
                        r"(?:money|amount) (?:was |got |has been )?(?:deducted|debited|cut)", r"transaction (?:failed|declined)",
                        r"charged but (?:no )?order", r"not (?:able|allowed) to pay"],
    "lost_package": [r"\blost\b.{0,20}(?:package|parcel|order|shipment)", r"(?:package|parcel|order|shipment).{0,20}\blost\b",
                     r"marked (?:as )?delivered (?:but|though|yet)", r"never (?:received|arrived|came)"],
    "damaged_item": [r"damag", r"\bbroken", r"\bcracked", r"\bsmashed", r"\btorn\b", r"\bdent(?:ed)?\b", r"\bleak(?:ing|ed|s)?\b",
                     r"arrived (?:in )?(?:bad|poor) (?:condition|shape)"],
    "wrong_item": [r"wrong (?:item|product|size|colou?r|model)", r"different (?:item|product)", r"not what i ordered",
                   r"received .{1,40} instead", r"sent me (?:a |the )?wrong"],
    "product_defect": [r"not working", r"stopped working", r"\bdefective", r"\bfaulty", r"malfunction", r"does(?:n'?t| not) work",
                       r"won'?t (?:turn on|switch on|charge|start|power)", r"\bdead on arrival"],
    "account_access": [r"can(?:'?t|not) (?:log ?in|sign ?in|access my)", r"log ?in (?:problem|issue|fail)", r"locked out",
                       r"(?:reset|forgot) (?:my )?password", r"account (?:is )?(?:locked|blocked|suspended|disabled)",
                       r"otp (?:not|never|isn'?t|is not)"],
    "technical_error": [r"\berror\b", r"\bcrash", r"\bbug\b", r"\bglitch", r"app (?:is )?(?:not|isn'?t) (?:opening|loading|working)",
                        r"(?:screen|page|app) (?:is )?(?:stuck|frozen|freez)", r"\bexception\b"],
    "delivery_delay": [r"not (?:yet )?(?:been )?(?:delivered|received|arrived)", r"hasn'?t (?:arrived|come|been delivered)",
                       r"still (?:waiting|not)", r"\bdelay(?:ed)?\b", r"\blate\b.{0,15}deliver", r"where(?:'?s| is) my (?:order|package|parcel)",
                       r"\btracking\b", r"(?:days|weeks) (?:ago|and)"],
    "cancellation": [r"\bcancel"],
    "return_exchange": [r"\breturn", r"\bexchange", r"\breplace(?:ment)?\b"],
    "refund": [r"\brefund", r"money back", r"reimburs", r"get my money", r"credit (?:back|note)"],
    "invoice_request": [r"\bgst (?:bill|invoice)", r"(?:need|want|send).{0,20}(?:invoice|receipt)"],
}
_CAT_RE = {c: [re.compile(p, re.I) for p in ps] for c, ps in _CAT_PATTERNS.items()}
_SEV_RULES = [("S1", [r"\bfraud", r"unauthori[sz]ed", r"\bhacked", r"\bsmoke\b", r"caught fire|\bfire\b", r"\bburn(?:t|ed|ing)\b",
                      r"electric(?:al)? shock", r"\bunsafe\b", r"\binjur", r"\ballerg(?:ic|y) reaction"]),
              ("S2", [r"double[- ]?charg", r"charged twice", r"money (?:was )?deducted", r"\bnot received\b", r"locked out",
                      r"can(?:'?t|not) (?:log ?in|access)", r"\burgent", r"\bemergency"])]
_CAT_SEV = {"unauthorized_charge": "S1", "double_charge": "S2", "payment_failure": "S2", "lost_package": "S2",
            "account_access": "S2", "damaged_item": "S3", "wrong_item": "S3", "product_defect": "S3",
            "technical_error": "S3", "delivery_delay": "S3", "refund": "S3", "return_exchange": "S3",
            "cancellation": "S3", "invoice_request": "S4", "general": "S4"}


def classify(text: str) -> list[str]:
    return [c for c in _PRECEDENCE if any(p.search(text) for p in _CAT_RE[c])]


def severity_for(category: str, text: str) -> str:
    sev = _CAT_SEV.get(category, "S4")
    for level, pats in _SEV_RULES:
        if any(re.search(p, text, re.I) for p in pats) and level < sev:
            sev = level
    return sev


# ----------------------------------------------------------------------------------------------- sentiment
_NEG = {r"\bangry\b": .6, r"\bfurious\b": .9, r"\bunacceptable\b": .7, r"\bridiculous\b": .6, r"\bterrible\b": .6,
        r"\bworst\b": .7, r"\bawful\b": .6, r"\bdisgust": .7, r"\bfed up\b": .7, r"\bfrustrat": .5, r"\bupset\b": .4,
        r"\bdisappoint": .4, r"\bhorrible\b": .6, r"\bpathetic\b": .6, r"\buseless\b": .6, r"\bscam\b": .7, r"\bcheat": .7,
        r"\bwaste of\b": .5, r"\bnever (?:again|buying|ordering)": .6, r"\bstill (?:waiting|nothing|no)\b": .3,
        r"\bno (?:one|body) (?:is )?(?:responding|replying|helping)": .5, r"\bsick of\b": .6, r"\bworried\b": .3,
        r"\bimmediately\b": .3, r"\basap\b": .3, r"\bthird time\b|\bagain and again\b|\bmultiple times\b": .5}
_POS = {r"\bthank": .3, r"\bappreciate": .3, r"\bgreat\b": .3, r"\bhappy\b": .3, r"\bno worries\b": .3, r"\bplease\b": .1}
_FLAGS = {"legal_threat": r"\blawyer|\blegal action|consumer (?:court|forum)|\bsue\b|\blegal notice|\bcomplain to (?:the )?(?:regulator|rbi|authority)",
          "chargeback_threat": r"\bchargeback|dispute (?:this )?with (?:my )?bank|raise a dispute with",
          "churn_threat": r"\bcancel (?:my )?(?:account|subscription|membership)|\bswitch to\b|\bleaving you|never (?:again|buy|order)",
          "public_complaint": r"\bsocial media|\btwitter\b|\bgoing viral|\bpost (?:a |this )?review|\bone[- ]star|\bconsumer forum",
          "asks_for_manager": r"\bspeak (?:to|with) (?:a |your )?(?:manager|supervisor|human)|\bescalate\b|\bmanager\b"}


def sentiment(texts: list[str]) -> tuple[float, list[str]]:
    """-1 (furious) .. +1 (happy), plus flags. Lexicon based: transparent and deterministic, but English-only and
    blind to sarcasm; pass `sentiment=` from a real model if you have one."""
    if not texts:
        return 0.0, []
    flags = [f for f, p in _FLAGS.items() if any(re.search(p, t, re.I) for t in texts)]
    scores = []
    for i, t in enumerate(texts):
        s = 0.0
        for p, w in _NEG.items():
            if re.search(p, t, re.I):
                s -= w
        for p, w in _POS.items():
            if re.search(p, t, re.I):
                s += w
        letters = [c for c in t if c.isalpha()]
        if len(letters) > 12 and sum(c.isupper() for c in letters) / len(letters) > 0.6:
            s -= 0.3                                           # SHOUTING
        s -= 0.15 * min(3, t.count("!!"))
        scores.append(max(-1.0, min(1.0, s)) * (1.0 + 0.1 * i))    # later turns weigh a little more
    mean = sum(scores) / len(scores)
    worst = min(scores)
    return round(max(-1.0, min(1.0, 0.5 * mean + 0.5 * worst)), 3), flags


# ----------------------------------------------------------------------------------------------- contacts
_EMAIL = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}\b")
_PHONE = re.compile(r"(?<![\d-])(?:\+?\d{1,3}[\s-]?)?(?:\(?\d{2,5}\)?[\s-]?)?\d{3,5}[\s-]?\d{4,5}(?![\d-])")
_NAME = re.compile(r"\b(?i:my name is|this is|i am called|name\s*:)\s+([A-Z][a-z]{1,20}(?:\s+[A-Z][a-z]{1,20}){0,2})\b")
_NOT_NAMES = {"Very", "Really", "Not", "The", "Still", "Calling", "Writing", "Sorry", "Urgent", "Unable"}


def find_emails(text: str) -> list[str]:
    return [m.group(0).lower() for m in _EMAIL.finditer(text)]


def find_phones(text: str) -> list[str]:
    out = []
    for m in _PHONE.finditer(text):
        digits = re.sub(r"\D", "", m.group(0))
        if 10 <= len(digits) <= 13 and not re.fullmatch(r"(\d)\1+", digits):
            out.append(("+" if m.group(0).strip().startswith("+") else "") + digits)
    return out


def find_name(text: str) -> str | None:
    m = _NAME.search(text)
    if m and m.group(1).split()[0] not in _NOT_NAMES:
        return m.group(1)
    return None


# ----------------------------------------------------------------------------------------------- products
_PRODUCT = [re.compile(p, re.I) for p in (
    r"\b(?:ordered|bought|purchased|received|got|delivered)\s+(?:a |an |the |my |this )?(?:new )?"
    r"([A-Za-z0-9][\w\-']*(?:\s+[A-Za-z0-9][\w\-']*){0,4}?)(?=\s+(?:on|from|and|but|which|that|yesterday|last|two|three|\d+\s+days|has|is|was|with|for|order|ORD)\b|[,.;!?]|$)",
    r"\b(?:my|the)\s+(?:new\s+)?([A-Za-z0-9][\w\-']*(?:\s+[A-Za-z0-9][\w\-']*){0,3}?)\s+(?:is|was|has|have|arrived|came|stopped|won'?t|doesn'?t|isn'?t|not)\b",
    r"\bproduct\s*(?:name)?\s*[:\-]\s*([^\n,.;]{3,60})")]
_STOP_PRODUCT = {"name", "for", "email", "number", "address", "order", "package", "parcel", "money", "refund", "item", "items", "product", "payment", "account", "app", "it",
                 "this", "that", "delivery", "shipment", "issue", "problem", "email", "phone", "card", "invoice", "bill"}


def find_products(text: str) -> list[str]:
    out: list[str] = []
    for pat in _PRODUCT:
        for m in pat.finditer(text):
            name = re.sub(r"\s+", " ", m.group(1)).strip(" -'")
            low = name.lower()
            if (len(name) < 3 or low in _STOP_PRODUCT or low.split()[0] in {"a", "an", "the", "my", "your", "our", "wrong", "same"}
                    or any(w in _STOP_PRODUCT and len(low.split()) == 1 for w in low.split())):
                continue
            if name.lower() not in [o.lower() for o in out]:
                out.append(name)
    return out[:3]


# ----------------------------------------------------------------------------------------------- data model
@dataclass
class Sentence:
    text: str
    msg: int
    cats: list = field(default_factory=list)
    orders: dict = field(default_factory=dict)       # canonical value -> display
    errors: dict = field(default_factory=dict)
    skus: dict = field(default_factory=dict)
    products: list = field(default_factory=list)
    amounts: list = field(default_factory=list)       # {"value","display","currency"}
    dates: list = field(default_factory=list)         # {"display","ambiguous","candidates"}
    invoices: dict = field(default_factory=dict)

    @property
    def anchored(self) -> bool:
        return bool(self.cats or self.orders or self.errors or self.skus)


@dataclass
class IssueDraft:
    category: str = "general"
    family: str = "general"
    categories: list = field(default_factory=list)
    severity: str = "S4"
    sentences: list = field(default_factory=list)
    orders: dict = field(default_factory=dict)
    errors: dict = field(default_factory=dict)
    skus: dict = field(default_factory=dict)
    products: list = field(default_factory=list)
    amounts: list = field(default_factory=list)
    dates: list = field(default_factory=list)
    invoices: dict = field(default_factory=dict)
    requested_resolution: str | None = None
    group_index: int = 0


def normalize_messages(messages) -> list[dict]:
    out = []
    for m in messages or []:
        if isinstance(m, str):
            m = {"role": "customer", "text": m}
        role = str(m.get("role", "customer")).lower()
        text = str(m.get("text", ""))[:8000]
        if text.strip():
            out.append({"role": "customer" if role in ("customer", "user") else "bot" if role in ("bot", "assistant") else role,
                        "text": text, "ts": m.get("ts")})
    return out


_SPLIT = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\"'(])|\n+")


def sentences_of(messages: list[dict], extractor: Extractor) -> list[Sentence]:
    out: list[Sentence] = []
    mi = -1
    for m in messages:
        if m["role"] != "customer":
            continue
        mi += 1
        for part in _SPLIT.split(m["text"]):
            part = part.strip()
            if len(part) < 3:
                continue
            s = Sentence(part, mi, cats=classify(part))
            for f in extractor.extract(lines_from_text(part), "message", relaxed_amounts=True):
                if f.kind == "order_id":
                    s.orders[f.value] = f.raw
                elif f.kind == "invoice_no":
                    s.invoices[f.value] = f.raw
                elif f.kind == "error_code":
                    s.errors[f.value] = f.raw
                elif f.kind == "sku":
                    s.skus[f.value] = f.raw
                elif f.kind == "amount":
                    s.amounts.append({"value": f.value, "display": fmt(f), "currency": f.extra.get("currency")})
                elif f.kind == "date":
                    s.dates.append({"display": fmt(f), "ambiguous": bool(f.ambiguous), "candidates": f.extra.get("candidates", [])})
            s.products = find_products(part)
            out.append(s)
    return out


def family_of(cats: list[str]) -> str:
    return FAMILY[cats[0]] if cats else "general"


def build_issues(sents: list[Sentence]) -> list[IssueDraft]:
    """Cluster sentences into issues.
    Same issue  = compatible family and no conflicting order id (so 'charged twice' + 'I want a refund' on one
                  order is ONE issue, while a delivery delay on another order is a separate one).
    Neutral sentences ('It has been 5 days.') stay with the issue they follow."""
    clusters: list[dict] = []
    pending: list[Sentence] = []

    def new(s: Sentence):
        c = {"sents": pending[:] + [s], "fams": set(), "orders": dict(s.orders), "cats": list(s.cats)}
        pending.clear()
        if s.cats:
            c["fams"].add(family_of(s.cats))
        clusters.append(c)
        return c

    for s in sentences_of_iter(sents):
        if not s.anchored:
            if clusters:
                clusters[-1]["sents"].append(s)
            else:
                pending.append(s)
            continue
        fam = family_of(s.cats) if s.cats else None
        target = None
        for c in reversed(clusters):
            conflict = bool(s.orders) and bool(c["orders"]) and not (set(s.orders) & set(c["orders"]))
            if conflict:
                continue
            if fam is None:                                          # order/error/sku only: join the last compatible issue
                target = c
                break
            if fam in c["fams"] or (not c["fams"]):
                target = c
                break
            if set(s.cats) <= _REMEDIES and not s.orders:            # "...and I want a refund": a remedy for the issue before it
                target = c
                break
            if set(s.orders) & set(c["orders"]) and fam == "billing" and "product" in c["fams"]:
                target = c                                           # "damaged ... I want a refund": the refund belongs to the damage
                break
        if target is None:
            new(s)
            continue
        target["sents"].append(s)
        target["orders"].update(s.orders)
        target["cats"] += s.cats
        if fam:
            target["fams"].add(fam)

    drafts = []
    for c in clusters:
        d = IssueDraft(sentences=c["sents"])
        cats = [x for x in _PRECEDENCE if x in c["cats"]]
        d.categories = cats
        d.category = cats[0] if cats else "general"
        d.family = FAMILY[d.category]
        if "refund" in cats and d.category != "refund":
            d.requested_resolution = "refund"
        elif "return_exchange" in cats and d.category != "return_exchange":
            d.requested_resolution = "return_or_replacement"
        text = " ".join(x.text for x in c["sents"])
        d.severity = severity_for(d.category, text)
        for x in c["sents"]:
            d.orders.update(x.orders)
            d.errors.update(x.errors)
            d.skus.update(x.skus)
            d.invoices.update(x.invoices)
            for p in x.products:
                if p.lower() not in [q.lower() for q in d.products]:
                    d.products.append(p)
            for a in x.amounts:
                if a["display"] not in [q["display"] for q in d.amounts]:
                    d.amounts.append(a)
            for dt in x.dates:
                if dt["display"] not in [q["display"] for q in d.dates]:
                    d.dates.append(dt)
        drafts.append(d)
    return _group(drafts)


_REMEDIES = {"refund", "return_exchange", "invoice_request"}


def sentences_of_iter(sents):
    return list(sents)


def _group(drafts: list[IssueDraft]) -> list[IssueDraft]:
    """Related = different issues that share an order, SKU, product name or error code. They get the same
    group_index (and later the same group id) but stay separate tickets. Unrelated issues get their own index."""
    parent = list(range(len(drafts)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i in range(len(drafts)):
        for j in range(i + 1, len(drafts)):
            a, b = drafts[i], drafts[j]
            if (set(a.orders) & set(b.orders) or set(a.skus) & set(b.skus) or set(a.errors) & set(b.errors)
                    or {p.lower() for p in a.products} & {p.lower() for p in b.products}):
                parent[find(i)] = find(j)
    for i, d in enumerate(drafts):
        d.group_index = find(i)
    return drafts


# ----------------------------------------------------------------------------------------------- mandatory fields
FIELD_QUESTIONS = {
    "contact": "What is the best email address or phone number to reach you on?",
    "order_id": "What is the order ID? You'll find it in your confirmation email or under 'My orders'.",
    "product": "Which product is this about? A name or SKU is enough.",
    "amount": "What amount was involved (and in which currency)?",
    "error_code": "What error code or message do you see? A screenshot also works.",
    "evidence": "Could you attach a clear photo, screenshot or invoice that shows the problem?",
    "date": "On what date did this happen?",
    "invoice_no": "What is the invoice number?",
    "issue": "Could you describe what went wrong in a sentence or two?",
}


def present(field_name: str, fields: dict, contact: dict) -> bool:
    o, p, i = fields["order"], fields["product"], fields["issue"]
    return {
        "contact": bool(contact.get("email") or contact.get("phone")),
        "issue": bool(i.get("description")),
        "order_id": bool(o["order_ids"]),
        "invoice_no": bool(o["invoice_nos"]),
        "amount": bool(o["amounts"]),
        "date": bool(o["dates"]),
        "product": bool(p["names"] or p["skus"]),
        "error_code": bool(fields["error_codes"]),
        "evidence": bool(fields["evidence"].get("usable")),
    }[field_name]


def missing_fields(category: str, fields: dict, contact: dict, mandatory: dict) -> list[dict]:
    required = list(mandatory.get("always", [])) + list(mandatory.get("by_category", {}).get(category, []))
    out, seen = [], set()
    for req in required:
        if req in seen:
            continue
        seen.add(req)
        alts = req.split("|")
        if any(present(a, fields, contact) for a in alts):
            continue
        q = " Or ".join(FIELD_QUESTIONS[a].rstrip("?.") + "?" for a in alts[:1]) if len(alts) == 1 else \
            "Please share " + " or ".join({"error_code": "the error code shown", "evidence": "a screenshot or photo of the problem"}.get(a, a) for a in alts) + "."
        if "evidence" in alts and fields["evidence"].get("files") and not fields["evidence"].get("usable"):
            q = "The file you sent was too unclear to read. Could you send another, sharper photo or screenshot?"
        out.append({"field": req, "question": q})
    return out
