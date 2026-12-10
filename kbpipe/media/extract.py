"""Field extraction from customer messages and OCR text.

Rules that matter for correctness:
  * A value is only returned if it is literally present in the text. Nothing is defaulted, completed or
    "corrected" (an O is never turned into a 0).
  * Every value carries the confidence of the OCR words it came from (messages and PDF text layers = 1.0).
  * Ambiguous dates (05/12/2026) are flagged, never silently resolved.
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation

KINDS = ("order_id", "invoice_no", "date", "amount", "product", "sku", "error_code")


@dataclass
class Field:
    kind: str
    value: str                    # normalised form used for comparison
    raw: str                      # exactly as it appeared
    confidence: float = 1.0       # 0..1 (min OCR word confidence over the matched words)
    source: str = "message"       # message | ocr | text_layer
    label: str | None = None      # e.g. "order date", "grand total"
    ambiguous: bool = False
    extra: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        d = asdict(self)
        d["confidence"] = round(self.confidence, 3)
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "Field":
        return cls(**d)


@dataclass
class TextLine:
    text: str
    spans: list | None = None     # [(start, end, conf 0-100)], None for exact text

    def conf(self, start: int, end: int) -> float:
        if not self.spans:
            return 1.0
        hits = [c for s, e, c in self.spans if s < end and e > start]
        return (min(hits) / 100.0) if hits else 0.0


def lines_from_page(page) -> list[TextLine]:
    return [TextLine(ln.text, ln.spans()) for ln in page.lines]


def lines_from_text(text: str) -> list[TextLine]:
    return [TextLine(t) for t in text.splitlines() if t.strip()]


# ------------------------------------------------------------------------------------------- dates
_MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}
_MON = r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|" \
       r"sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
_DATE_ISO = re.compile(r"(?<![\d/])(?P<y>(?:19|20)\d{2})[-/.](?P<m>\d{1,2})[-/.](?P<d>\d{1,2})(?![\d/])")
_DATE_NUM = re.compile(r"(?<![\d/.])(?P<a>\d{1,2})[-/.](?P<b>\d{1,2})[-/.](?P<y>(?:19|20)\d{2})(?![\d/])")
_DATE_DMON = re.compile(rf"(?i)(?<![\w])(?P<d>\d{{1,2}})(?:st|nd|rd|th)?[\s\-]*(?P<mon>{_MON})\b\.?,?(?:[\s\-]*(?P<y>(?:19|20)\d{{2}}))?")
_DATE_MOND = re.compile(rf"(?i)\b(?P<mon>{_MON})\b\.?[\s\-]*(?P<d>\d{{1,2}})(?:st|nd|rd|th)?\b(?:,?[\s\-]*(?P<y>(?:19|20)\d{{2}}))?")
_DATE_LABELS = [("order date", r"order(?:ed)?\s*(?:date|on)?"), ("invoice date", r"invoice\s*date"),
                ("delivery date", r"deliver\w*"), ("purchase date", r"(?:date\s*of\s*)?purchas\w*|bought"),
                ("due date", r"due"), ("date", r"date[d]?|on")]


def _mkdate(y: int, m: int, d: int) -> date | None:
    try:
        return date(y, m, d)
    except ValueError:
        return None


def _label_before(text: str, start: int, table: list[tuple[str, str]], window: int = 28) -> str | None:
    seg = text[max(0, start - window):start].lower()
    best = None
    for name, pat in table:
        for m in re.finditer(pat, seg):
            if best is None or m.end() > best[0]:
                best = (m.end(), name)
    return best[1] if best else None


# ------------------------------------------------------------------------------------------- amounts
_AMT = re.compile(
    r"(?i)(?<![\w.,/#-])(?P<cur>₹|Rs\.?|INR|US\$|USD|\$|€|EUR|£|GBP)?\s?"
    r"(?P<num>\d{1,3}(?:,\d{2,3})+(?:\.\d{1,2})?|\d+(?:\.\d{1,2})?)(?![\w/%-])"
    # a suffix currency ("1499 Rs") must not steal the prefix of the NEXT number ("1 Rs. 1,499.00")
    r"(?:\s?(?P<suf>(?:rupees?|rs\b|inr|usd|dollars?|euros?)(?!\.?\s?\d)\.?))?")
_AMT_LABELS = [
    ("subtotal", r"sub\s*total"), ("total", r"grand\s*total|total\s*(?:amount|payable|paid|due)?|net\s*payable"),
    ("paid", r"amount\s*(?:paid|charged|debited|deducted)|paid|charged|debited|deducted|payment\s*of"),
    ("due", r"amount\s*(?:due|payable)|balance(?:\s*due)?|payable|due"),
    ("refund", r"refund(?:ed|\s*of)?|credited"), ("tax", r"gst|cgst|sgst|igst|vat|tax"),
    ("discount", r"discount|coupon|offer"), ("shipping", r"shipping|delivery\s*(?:charge|fee)|fee"),
    ("item", r"price|mrp|rate|cost|worth|unit"), ("amount", r"amount|bill|billed|invoice\s*value")]
_CUR = {"₹": "INR", "rs": "INR", "rs.": "INR", "inr": "INR", "rupee": "INR", "rupees": "INR",
        "$": "USD", "usd": "USD", "us$": "USD", "dollar": "USD", "dollars": "USD",
        "€": "EUR", "eur": "EUR", "euro": "EUR", "euros": "EUR", "£": "GBP", "gbp": "GBP"}


def normalise_amount(num: str) -> str | None:
    try:
        d = Decimal(num.replace(",", ""))
    except InvalidOperation:
        return None
    return format(d.quantize(Decimal("0.01")), "f")


# ------------------------------------------------------------------------------------------- codes
_ORDER_LABELED = re.compile(r"(?i)\border\s*(?:id|no\.?|number|#|ref(?:erence)?)\s*[:#\-]?\s*(?P<v>[A-Z0-9][A-Z0-9\-_/]{4,24})")
_INVOICE_LABELED = re.compile(r"(?i)\binvoice\s*(?:id|no\.?|number|#)\s*[:#\-]?\s*(?P<v>[A-Z0-9][A-Z0-9\-_/]{3,24})")
_INVOICE_BARE = re.compile(r"\bINV[-_]?[A-Z0-9][A-Z0-9-]{3,20}\b")
_ERR_LABELED = re.compile(
    r"(?i)\b(?:error|err|fault|failure|exception)\b\s*(?:code|no\.?|number|#)?\s*[:#=\-]?\s*"
    r"(?P<v>0x[0-9a-f]{4,8}\b|[a-z]{0,6}[-_]?\d{3,8}\b|[a-z]{2,8}[-_][a-z0-9_]{2,24}\b)")
_ERR_BARE = [
    re.compile(r"\b(?:ERR|ERROR|PAY|PGW|TXN|E)[-_ ]?\d{3,6}\b"),
    re.compile(r"\bERR_[A-Z0-9_]{4,}\b"),
    re.compile(r"\b0x[0-9A-Fa-f]{6,8}\b"),
]
_ERR_HTTP = re.compile(r"(?i)\b(?:HTTP\s*)?(?P<c>[45]\d\d)\s+(?:Bad Request|Unauthorized|Forbidden|Not Found|"
                       r"Method Not Allowed|Request Timeout|Too Many Requests|Internal Server Error|Bad Gateway|"
                       r"Service Unavailable|Gateway Timeout)\b")
_SKU = re.compile(r"(?<![\w-])(?=[A-Za-z0-9-]*[A-Za-z])(?=[A-Za-z0-9-]*\d)[A-Za-z]{1,6}-?\d{2,6}[A-Za-z]{0,3}(?![\w-])")
_SKU_LABELED = re.compile(r"(?i)\b(?:sku|model(?:\s*(?:no|number))?|part\s*(?:no|number)?|item\s*code|"
                          r"serial(?:\s*(?:no|number))?|s/n)\s*[:#\-]?\s*(?P<v>[A-Z0-9][A-Z0-9\-/]{3,23})")
_SKU_EXCLUDE_PREFIX = ("RS", "INR", "USD", "EUR", "GBP", "ORD", "INV", "ERR", "HTTP", "TXN", "PAY", "PGW", "OD")
_PRODUCT_LABELED = re.compile(r"(?i)\b(?:product(?:\s*name)?|item(?:\s*name)?|description)\s*[:\-]\s*(?P<v>[^\n|]{3,80})")
_ITEMS_START = re.compile(r"(?i)\b(?:item|items|description|product)\b.*\b(?:qty|quantity|price|amount|rate)\b")
_ITEMS_END = re.compile(r"(?i)^\s*(?:sub\s*total|total|grand\s*total|gst|cgst|sgst|igst|tax|shipping|discount)\b")
_NUMERICISH = re.compile(r"^(?:[\d,.]+|Rs\.?|INR|₹|\$|€|£|x|X|[0-9]+x)$")


class Extractor:
    def __init__(self, cfg):
        self.cfg = cfg
        self._order_pats = [re.compile(p, re.I) for p in cfg.order_id_patterns]

    # ----------------------------------------------------------------------------- public
    def extract(self, lines: list[TextLine], source: str, relaxed_amounts: bool = False) -> list[Field]:
        out: list[Field] = []
        in_items = False
        for ln in lines:
            taken: list[tuple[int, int]] = []
            out += self._dates(ln, source, taken)
            out += self._orders(ln, source, taken)
            out += self._invoice_numbers(ln, source, taken)
            out += self._errors(ln, source, taken)
            out += self._skus(ln, source, taken)
            out += self._amounts(ln, source, taken, relaxed_amounts)
            # product table / labeled product lines (documents only)
            if source != "message":
                if _ITEMS_END.search(ln.text):
                    in_items = False
                if in_items:
                    out += self._product_row(ln, source)
                if _ITEMS_START.search(ln.text):
                    in_items = True
                out += self._product_labeled(ln, source)
        return out

    # ----------------------------------------------------------------------------- helpers
    @staticmethod
    def _free(taken, s, e) -> bool:
        return all(e <= a or s >= b for a, b in taken)

    def _dates(self, ln: TextLine, source: str, taken) -> list[Field]:
        t, out = ln.text, []

        def emit(m, cands, partial=False):
            s, e = m.start(), m.end()
            if not cands or not self._free(taken, s, e):
                return
            taken.append((s, e))
            iso = [c.isoformat() if isinstance(c, date) else c for c in cands]
            amb = len(iso) > 1
            out.append(Field("date", iso[0], m.group(0), ln.conf(s, e), source,
                             _label_before(t, s, _DATE_LABELS), amb,
                             {"candidates": iso, "partial": partial}))

        for m in _DATE_ISO.finditer(t):
            d = _mkdate(int(m["y"]), int(m["m"]), int(m["d"]))
            emit(m, [d] if d else [])
        for m in _DATE_NUM.finditer(t):
            a, b, y = int(m["a"]), int(m["b"]), int(m["y"])
            dmy, mdy = _mkdate(y, b, a), _mkdate(y, a, b)
            cands = []
            for c in ((dmy, mdy) if self.cfg.date_order == "dmy" else (mdy, dmy)):
                if c and c not in cands:
                    cands.append(c)
            emit(m, cands)
        for pat in (_DATE_DMON, _DATE_MOND):
            for m in pat.finditer(t):
                mon = _MONTHS[m["mon"].lower()[:3]]
                d = int(m["d"])
                if m["y"]:
                    emit(m, [x for x in [_mkdate(int(m["y"]), mon, d)] if x])
                elif 1 <= d <= 31 and _mkdate(2024, mon, d):     # day-month without a year: partial
                    emit(m, [f"--{mon:02d}-{d:02d}"], partial=True)
        return out

    def _orders(self, ln: TextLine, source: str, taken) -> list[Field]:
        t, out = ln.text, []
        seen: set[str] = set()

        def add(s, e, raw, label=None):
            norm = re.sub(r"[^A-Z0-9]", "", raw.upper())
            if norm in seen or not self._free(taken, s, e):
                return
            seen.add(norm)
            taken.append((s, e))
            out.append(Field("order_id", norm, raw, ln.conf(s, e), source, label))

        for m in _ORDER_LABELED.finditer(t):
            v = m["v"]
            if re.search(r"\d", v) and not re.fullmatch(r"(?i)(?:please|number|details|status)", v):
                add(m.start("v"), m.end("v"), v, "labeled")
        for pat in self._order_pats:
            for m in pat.finditer(t):
                add(m.start(), m.end(), m.group(0), "pattern")
        return out

    def _invoice_numbers(self, ln: TextLine, source: str, taken) -> list[Field]:
        t, out = ln.text, []
        for pat in (_INVOICE_LABELED, _INVOICE_BARE):
            for m in pat.finditer(t):
                g = "v" if "v" in pat.groupindex else 0
                s, e = m.start(g), m.end(g)
                if self._free(taken, s, e):
                    taken.append((s, e))
                    raw = m.group(g)
                    out.append(Field("invoice_no", re.sub(r"[^A-Z0-9]", "", raw.upper()), raw, ln.conf(s, e), source))
        return out

    def _errors(self, ln: TextLine, source: str, taken) -> list[Field]:
        t, out = ln.text, []

        def add(s, e, raw, value=None):
            if self._free(taken, s, e):
                taken.append((s, e))
                v = value or re.sub(r"[-_\s]", "", raw.upper())
                out.append(Field("error_code", v, raw, ln.conf(s, e), source))

        for m in _ERR_LABELED.finditer(t):
            raw = m["v"]
            if re.fullmatch(r"(?i)(?:code|number|message|occurred|detected)", raw):
                continue
            add(m.start("v"), m.end("v"), raw)
        for pat in _ERR_BARE:
            for m in pat.finditer(t):
                add(m.start(), m.end(), m.group(0))
        for m in _ERR_HTTP.finditer(t):
            add(m.start(), m.end(), m.group(0), f"HTTP{m['c']}")
        return out

    def _skus(self, ln: TextLine, source: str, taken) -> list[Field]:
        t, out, seen = ln.text, [], set()

        def add(s, e, raw):
            norm = re.sub(r"[^A-Z0-9]", "", raw.upper())
            if (norm in seen or not self._free(taken, s, e) or not 4 <= len(norm) <= 16
                    or norm.startswith(_SKU_EXCLUDE_PREFIX) or not re.search(r"\d", norm)
                    or not re.search(r"[A-Z]", norm)):
                return
            seen.add(norm)
            out.append(Field("sku", norm, raw, ln.conf(s, e), source))

        for m in _SKU_LABELED.finditer(t):
            add(m.start("v"), m.end("v"), m["v"])
        for m in _SKU.finditer(t):
            add(m.start(), m.end(), m.group(0))
        return out

    def _amounts(self, ln: TextLine, source: str, taken, relaxed: bool) -> list[Field]:
        t, out = ln.text, []
        for m in _AMT.finditer(t):
            s, e = m.start(), m.end()
            if not self._free(taken, s, e):
                continue
            cur_raw = (m["cur"] or m["suf"] or "").strip()
            role = _label_before(t, m.start("num"), [(n, p) for n, p in _AMT_LABELS], window=34)
            if not cur_raw and not role:
                continue                                   # a bare number is not an amount
            norm = normalise_amount(m["num"])
            if norm is None:
                continue
            taken.append((s, e))
            cur = _CUR.get(cur_raw.lower().rstrip(".") if cur_raw else "", None) or _CUR.get(cur_raw.lower())
            out.append(Field("amount", norm, m.group(0).strip(), ln.conf(s, e), source, role, False,
                             {"currency": cur}))
        return out

    @staticmethod
    def _clean_name(text: str) -> str | None:
        toks = text.split()
        while toks and _NUMERICISH.match(toks[-1]):
            toks.pop()
        name = " ".join(toks).strip(" -:|")
        return name if len(name) >= 3 and re.search(r"[A-Za-z]{2}", name) else None

    def _product_row(self, ln: TextLine, source: str) -> list[Field]:
        if _ITEMS_START.search(ln.text):
            return []
        name = self._clean_name(ln.text)
        if not name:
            return []
        return [Field("product", re.sub(r"\s+", " ", name.lower()), name, ln.conf(0, len(ln.text)), source)]

    def _product_labeled(self, ln: TextLine, source: str) -> list[Field]:
        out = []
        for m in _PRODUCT_LABELED.finditer(ln.text):
            name = self._clean_name(m["v"])
            if name:
                out.append(Field("product", re.sub(r"\s+", " ", name.lower()), name,
                                 ln.conf(m.start("v"), m.end("v")), source))
        return out


# ------------------------------------------------------------------------------------------- intent
_INTENTS = [
    ("damaged_product", r"damag|broken|cracked|defect|faulty|not working|stopped working|dead on arrival|wrong item|missing part|scratched"),
    ("payment_issue", r"charged|deducted|debited|twice|double|overcharg|payment (?:failed|declined|issue|not)|transaction|billing"),
    ("refund", r"refund|money back|return|reimburs|cancel"),
    ("delivery_issue", r"deliver|shipp|tracking|not received|hasn'?t arrived|where is my|late"),
    ("technical_error", r"error|crash|bug|login|log in|sign in|failed|exception|not loading|glitch"),
    ("invoice_query", r"invoice|receipt|gst|bill"),
]
REQUIRED_FIELDS = {"refund": ["order_id"], "payment_issue": ["amount"], "damaged_product": ["order_id"],
                   "delivery_issue": ["order_id"], "technical_error": ["error_code"], "invoice_query": ["order_id"]}
EVIDENCE_NEEDED = {"payment_issue": "a payment screenshot or invoice", "damaged_product": "a photo of the product"}


def classify_intent(message: str) -> str:
    low = (message or "").lower()
    for name, pat in _INTENTS:
        if re.search(pat, low):
            return name
    return "other"
