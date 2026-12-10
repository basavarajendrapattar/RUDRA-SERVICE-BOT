"""Compare what the customer *said* with what the files *show*.

The comparison never chooses a side when they disagree and never fills a gap: it produces clarification
requests instead. A field read with low OCR confidence, or from a low-quality image, can neither confirm
nor contradict a claim - it can only trigger a request for a clearer file.
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from datetime import date

from .extract import EVIDENCE_NEEDED, REQUIRED_FIELDS, Field

_REASON_TEXT = {
    "blurry": "is too blurry",
    "low_resolution": "has too low a resolution",
    "too_dark": "is too dark",
    "low_ocr_confidence": "is not clear enough to read reliably",
    "blank": "appears to be blank",
}
_KIND_TEXT = {"order_id": "order ID", "date": "date", "amount": "amount", "error_code": "error code",
              "sku": "product/model code", "product": "product"}
_PRIMARY_ROLES = {"total", "paid", "due", "refund", "amount"}
_CONFUSABLE = str.maketrans({"O": "0", "Q": "0", "D": "0", "I": "1", "L": "1", "S": "5", "B": "8", "Z": "2", "G": "6"})


@dataclass
class EvidenceDoc:
    upload_id: str
    label: str                     # "file 1", shown to the customer instead of any file name
    kind: str                      # document | photo
    quality_low: bool
    quality_reasons: list = field(default_factory=list)
    fields: list = field(default_factory=list)      # list[Field]


@dataclass
class Clarification:
    code: str
    question: str
    kinds: list = field(default_factory=list)
    files: list = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class Comparison:
    items: list = field(default_factory=list)            # per-claim outcomes
    clarifications: list = field(default_factory=list)   # list[Clarification]
    confirmed: dict = field(default_factory=dict)        # kind -> list of confirmed display values
    evidence_only: dict = field(default_factory=dict)    # kind -> values seen in trusted evidence only

    @property
    def verified(self) -> bool:
        return not self.clarifications

    def to_dict(self) -> dict:
        return {"items": self.items, "clarifications": [c.to_dict() for c in self.clarifications],
                "confirmed": self.confirmed, "evidence_only": self.evidence_only}


# ------------------------------------------------------------------------------------------ equality
def _lev1(a: str, b: str) -> bool:
    if a == b:
        return True
    if abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        return sum(x != y for x, y in zip(a, b)) <= 1
    short, long_ = (a, b) if len(a) < len(b) else (b, a)
    return any(long_[:i] + long_[i + 1:] == short for i in range(len(long_)))


def _id_relation(claim: str, ev: Field) -> str:
    if claim == ev.value:
        return "equal"
    if claim.translate(_CONFUSABLE) == ev.value.translate(_CONFUSABLE) and len(claim) == len(ev.value):
        return "near"                               # e.g. an O read where a 0 may be
    if ev.confidence < 0.9 and _lev1(claim, ev.value):
        return "near"
    return "different"


def _date_set(f: Field) -> set[str]:
    return set(f.extra.get("candidates") or [f.value])


def _date_relation(claim: Field, ev: Field) -> str:
    a, b = _date_set(claim), _date_set(ev)
    if a & b:
        return "equal"
    md = lambda s: {x[-5:] for x in s}              # noqa: E731 - compare month-day when a year is missing
    if (claim.extra.get("partial") or ev.extra.get("partial")) and md(a) & md(b):
        return "equal"
    return "different"


def _amount_relation(claim: Field, ev: Field) -> str:
    if claim.value != ev.value:
        return "different"
    c1, c2 = claim.extra.get("currency"), ev.extra.get("currency")
    if c1 and c2 and c1 != c2:
        return "currency"
    return "equal"


def _code_relation(claim: Field, ev: Field) -> str:
    if claim.value == ev.value:
        return "equal"
    da, db = re.sub(r"\D", "", claim.value), re.sub(r"\D", "", ev.value)
    pa, pb = re.sub(r"\d", "", claim.value), re.sub(r"\d", "", ev.value)
    if da and da == db and (not pa or not pb):
        return "equal"                              # "4021" vs "E4021"
    return "different"


_REL = {"order_id": lambda c, e: _id_relation(c.value, e), "date": _date_relation,
        "amount": _amount_relation, "error_code": _code_relation,
        "sku": lambda c, e: "equal" if c.value == e.value else "different"}


# ------------------------------------------------------------------------------------------ display
def fmt(f: Field) -> str:
    if f.kind == "date":
        v = f.value
        try:
            if v.startswith("--"):
                return date(2024, int(v[2:4]), int(v[5:7])).strftime("%d %b")
            return date.fromisoformat(v).strftime("%d %b %Y")
        except ValueError:
            return f.raw
    if f.kind == "amount":
        cur = f.extra.get("currency")
        n = float(f.value)
        s = f"{n:,.2f}"
        return f"{cur} {s}" if cur else s
    return f.raw if f.kind in ("order_id", "error_code", "sku") else f.value


def _fmt_date_pair(f: Field) -> str:
    if f.ambiguous and len(f.extra.get("candidates", [])) > 1:
        return " or ".join(date.fromisoformat(c).strftime("%d %b %Y") for c in f.extra["candidates"][:2])
    return fmt(f)


# ------------------------------------------------------------------------------------------ main
def compare(claims: dict[str, list[Field]], docs: list[EvidenceDoc], intent: str, cfg) -> Comparison:
    min_conf = cfg.ocr_field_min_confidence / 100.0
    cmp = Comparison()
    trusted_docs = [d for d in docs if not d.quality_low]

    def trusted(kind):                                  # (doc, field) usable as proof
        return [(d, f) for d in trusted_docs for f in d.fields if f.kind == kind and f.confidence >= min_conf]

    def untrusted(kind):                                # read, but not reliable enough to decide anything
        return [(d, f) for d in docs for f in d.fields if f.kind == kind
                and (d.quality_low or f.confidence < min_conf)]

    # ---- 1. low-quality files always get a request for a better one -------------------------
    needed_kinds = _needed_kinds(claims, intent)
    for d in docs:
        if d.quality_low:
            why = ", ".join(_REASON_TEXT.get(r, r) for r in d.quality_reasons if r in _REASON_TEXT) or \
                "is not clear enough"
            what = ", ".join(_KIND_TEXT[k] for k in needed_kinds if k in _KIND_TEXT)
            hint = f" Please make sure the {what} is clearly visible." if what else ""
            cmp.clarifications.append(Clarification(
                "low_quality",
                f"I couldn't read {d.label} reliably: it {why.split(', ')[0] if why else 'is unclear'}"
                f"{' (and ' + ', '.join(why.split(', ')[1:]) + ')' if ',' in why else ''}. "
                f"Could you upload a clearer photo or the original PDF?{hint}",
                list(needed_kinds), [d.upload_id]))

    # ---- 2. claim-by-claim comparison -------------------------------------------------------
    for kind in ("order_id", "date", "amount", "error_code", "sku"):
        for claim in claims.get(kind, []):
            cmp.items.append(_compare_claim(kind, claim, trusted(kind), untrusted(kind), docs, cmp, min_conf))

    # ---- 3. evidence that contradicts itself ------------------------------------------------
    claimed_order_matched = any(i["kind"] == "order_id" and i["status"] == "match" for i in cmp.items)
    if claimed_order_matched:                       # the customer told us which order: other files are not used
        want = {f.value for f in claims.get("order_id", [])}
        other = [d.label for d in trusted_docs
                 if any(f.kind == "order_id" and f.confidence >= min_conf for f in d.fields)
                 and not ({f.value for f in d.fields if f.kind == "order_id"} & want)]
        if other:
            cmp.evidence_only["ignored_files"] = other
    order_sets = [(d, {f.value for f in d.fields if f.kind == "order_id" and f.confidence >= min_conf})
                  for d in ([] if claimed_order_matched else trusted_docs)]
    order_sets = [(d, s) for d, s in order_sets if s]
    for i in range(len(order_sets)):
        for j in range(i + 1, len(order_sets)):
            if order_sets[i][1].isdisjoint(order_sets[j][1]):
                cmp.clarifications.append(Clarification(
                    "evidence_conflict",
                    f"{order_sets[i][0].label} and {order_sets[j][0].label} show different order IDs. "
                    f"Which order is your question about? If one of the files is the wrong one, please upload "
                    f"the correct file.", ["order_id"], [order_sets[i][0].upload_id, order_sets[j][0].upload_id]))
                break

    # ---- 4. required information (from message OR reliable evidence) ------------------------
    have = {k for k in claims if claims[k]} | {k for k in ("order_id", "date", "amount", "error_code")
                                                 if trusted(k)}
    for kind in REQUIRED_FIELDS.get(intent, []):
        if kind not in have and not any(c.code in (f"unverified_{kind}",) for c in cmp.clarifications) \
                and not any(c.code == "low_quality" for c in cmp.clarifications):
            cmp.clarifications.append(Clarification(
                f"missing_{kind}", _missing_text(kind, bool(docs)), [kind]))
    need = EVIDENCE_NEEDED.get(intent)
    if need:
        if not docs:
            cmp.clarifications.append(Clarification("need_evidence", f"To look into this, please upload {need}.", []))
        elif intent == "damaged_product" and not any(d.kind == "photo" and not d.quality_low for d in docs) \
                and not any(c.code == "low_quality" for c in cmp.clarifications):
            cmp.clarifications.append(Clarification(
                "need_photo", "Please upload a clear photo of the product showing the damage or the label.", []))

    # ---- 5. what the files showed (summary, only reliable values) ---------------------------
    claimed_vals = {(k, f.value) for k, fs in claims.items() for f in fs}
    for kind in ("order_id", "date", "amount", "error_code", "sku", "product"):
        seen, vals = set(), []
        for d, f in trusted(kind) if kind != "product" else [(d, f) for d in trusted_docs for f in d.fields
                                                              if f.kind == "product" and f.confidence >= min_conf]:
            if kind == "amount" and f.label not in _PRIMARY_ROLES:
                continue
            if (kind, f.value) in claimed_vals or f.value in seen:
                continue
            seen.add(f.value)
            vals.append(_fmt_date_pair(f) if kind == "date" else fmt(f))
        if vals:
            cmp.evidence_only[kind] = vals[:6]
    return cmp


def _needed_kinds(claims, intent) -> list[str]:
    kinds = [k for k in ("order_id", "amount", "date", "error_code") if claims.get(k)]
    for k in REQUIRED_FIELDS.get(intent, []):
        if k not in kinds:
            kinds.append(k)
    return kinds


def _missing_text(kind: str, has_files: bool) -> str:
    base = {"order_id": "your order ID", "amount": "the amount involved", "error_code": "the error code you see"}
    if has_files:
        return (f"I couldn't find {base.get(kind, 'the ' + _KIND_TEXT.get(kind, kind))} in your message or the "
                f"files. Could you type it, or upload a file where it is clearly visible?")
    return f"Could you share {base.get(kind, 'the ' + _KIND_TEXT.get(kind, kind))}, or upload a file that shows it?"


def _compare_claim(kind: str, claim: Field, trusted_f, untrusted_f, docs, cmp: Comparison, min_conf: float) -> dict:
    rel = _REL[kind]
    shown = _fmt_date_pair(claim) if kind == "date" else fmt(claim)
    item = {"kind": kind, "claim": shown, "status": "", "evidence": []}
    name = _KIND_TEXT[kind]
    if not docs:
        item["status"] = "no_evidence"
        return item
    results = [(d, f, rel(claim, f)) for d, f in trusted_f]

    equal = [(d, f) for d, f, r in results if r == "equal"]
    if equal:
        if kind == "amount" and all(f.label not in _PRIMARY_ROLES for _, f in equal):
            item["note"] = f"matches a line on {equal[0][0].label} (not the total)"
        item["status"] = "match"
        item["evidence"] = [fmt(f) for _, f in equal][:3]
        cmp.confirmed.setdefault(kind, []).append(shown)
        return item

    # A low-confidence read can never CONTRADICT a claim, but when it exactly equals what the customer said,
    # two independent sources agree, which is good evidence (OCR errors rarely land on the claimed value).
    # Reads from low-quality files are excluded: a blurred file confirms nothing.
    agree = [(d, f) for d, f in untrusted_f if not d.quality_low and rel(claim, f) == "equal"]
    if agree:
        item["status"] = "match"
        item["note"] = f"read from {agree[0][0].label} with lower confidence, but it agrees with your message"
        if kind == "amount" and all(f.label not in _PRIMARY_ROLES for _, f in agree):
            item["note"] += " (a line item, not the total)"
        item["evidence"] = [fmt(f) for _, f in agree][:3]
        cmp.confirmed.setdefault(kind, []).append(shown)
        return item

    near = [(d, f) for d, f, r in results if r == "near"]
    if near:
        d, f = near[0]
        item["status"] = "near"
        cmp.clarifications.append(Clarification(
            f"confirm_{kind}", f"The {name} in {d.label} looks very close to the one you gave ({shown}) but "
                               f"I can't be sure it's identical. Could you double-check it, or upload a clearer copy?",
            [kind], [d.upload_id]))
        return item

    cur = [(d, f) for d, f, r in results if r == "currency"]
    if cur:
        d, f = cur[0]
        item["status"] = "conflict"
        item["evidence"] = [fmt(f)]
        cmp.clarifications.append(Clarification(
            "conflict_amount", f"You mentioned {shown}, but {d.label} shows {fmt(f)} - a different currency. "
                               f"Which is correct?", ["amount"], [d.upload_id]))
        return item

    comparable = results
    if kind == "amount":                             # a conflict needs a primary amount to contradict
        comparable = [(d, f, r) for d, f, r in results if f.label in _PRIMARY_ROLES]
    if comparable:
        d, f, _ = comparable[0]
        item["status"] = "conflict"
        item["evidence"] = list(dict.fromkeys(fmt(x) if kind != "date" else _fmt_date_pair(x)
                                             for _, x, _ in comparable))[:3]
        seen_txt = " / ".join(item["evidence"])
        cmp.clarifications.append(Clarification(
            f"conflict_{kind}",
            f"Your message gives {name} {shown}, but {d.label} shows {seen_txt}. I can't tell which is right - "
            f"could you confirm the correct {name}, or upload the correct file?", [kind], [d.upload_id]))
        return item

    if untrusted_f:                                   # read something, but not reliably
        d, _ = untrusted_f[0]
        item["status"] = "unverified"
        if not any(c.code == "low_quality" and d.upload_id in c.files for c in cmp.clarifications):
            cmp.clarifications.append(Clarification(
                f"unverified_{kind}", f"I couldn't read the {name} in {d.label} with enough certainty to check it "
                                      f"against what you told me. Could you upload a clearer copy?",
                [kind], [d.upload_id]))
        return item

    if kind == "sku":                                 # product codes are often absent from invoices: no ask
        item["status"] = "not_in_evidence"
        return item
    item["status"] = "not_found"
    cmp.clarifications.append(Clarification(
        f"not_found_{kind}", f"I couldn't find the {name} {shown} in the file(s) you sent. Could you upload the "
                             f"page or screenshot where it appears, or double-check the value?",
        [kind], [d.upload_id for d in docs][:3]))
    return item
