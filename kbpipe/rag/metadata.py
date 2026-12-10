"""Document metadata (front matter) parsing and validation, and cleaning of hidden/unsafe constructs."""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date

_FM = re.compile(r"\A﻿?---[ \t]*\n(.*?)\n---[ \t]*(?:\n|\Z)", re.S)
_ID = re.compile(r"[a-z0-9][a-z0-9._-]{0,79}")
_VER = re.compile(r"\d+(?:\.\d+){0,3}")
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
_REGION = re.compile(r"[A-Z]{2}|[A-Z][A-Z0-9_-]{2,19}")
STATUSES = ("published", "draft", "withdrawn")
REQUIRED = ("doc_id", "title", "doc_type", "version", "access_level", "effective_date")
ALL = "*"


class MetadataError(ValueError):
    def __init__(self, errors: list[str]):
        super().__init__("; ".join(errors))
        self.errors = errors


@dataclass
class DocMeta:
    doc_id: str
    title: str
    doc_type: str
    version: str
    access_level: str
    effective_date: date
    expiry_date: date | None = None
    product: list = field(default_factory=lambda: [ALL])
    region: list = field(default_factory=lambda: [ALL])
    policy_key: str = ""
    status: str = "published"
    aliases: list = field(default_factory=list)
    warnings: list = field(default_factory=list)

    @property
    def vtuple(self) -> tuple:
        return version_tuple(self.version)


def version_tuple(v: str) -> tuple:
    parts = [int(x) for x in str(v).split(".")]
    return tuple(parts + [0] * (4 - len(parts)))


def _list(v) -> list[str]:
    if isinstance(v, list):
        items = v
    else:
        items = re.split(r"[,;]", str(v).strip().strip("[]"))
    return [str(x).strip().strip("'\"") for x in items if str(x).strip().strip("'\"")]


def parse_front_matter(text: str) -> tuple[dict, str]:
    """Tiny `key: value` parser (no YAML dependency). Returns (raw metadata, body)."""
    m = _FM.match(text)
    if not m:
        return {}, text
    raw: dict = {}
    for line in m.group(1).splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if ":" not in line:
            raise MetadataError([f"front matter line without ':': {line[:40]!r}"])
        k, v = line.split(":", 1)
        k = k.strip().lower()
        v = re.sub(r"\s+#.*$", "", v).strip()
        if k in raw:
            raise MetadataError([f"duplicate metadata key {k!r}"])
        raw[k] = v
    return raw, text[m.end():]


def validate(raw: dict, levels: list[str], doc_types: list[str]) -> DocMeta:
    errs: list[str] = []
    for k in REQUIRED:
        if not str(raw.get(k, "")).strip():
            errs.append(f"missing required metadata: {k}")
    if errs:
        raise MetadataError(errs)
    doc_id = str(raw["doc_id"]).strip().lower()
    if not _ID.fullmatch(doc_id):
        errs.append("doc_id must be 1-80 chars of [a-z0-9._-]")
    title = str(raw["title"]).strip()
    if not 1 <= len(title) <= 200:
        errs.append("title must be 1-200 characters")
    dt = str(raw["doc_type"]).strip().lower()
    if dt not in doc_types:
        errs.append(f"doc_type must be one of {doc_types}")
    ver = str(raw["version"]).strip().lstrip("vV")
    if not _VER.fullmatch(ver):
        errs.append("version must look like 3 or 2.1")
    lvl = str(raw["access_level"]).strip().lower()
    if lvl not in levels:
        errs.append(f"access_level must be one of {levels}")

    def d(key, required):
        v = str(raw.get(key, "")).strip()
        if not v:
            return None
        if not _DATE.fullmatch(v):
            errs.append(f"{key} must be YYYY-MM-DD")
            return None
        try:
            return date.fromisoformat(v)
        except ValueError:
            errs.append(f"{key} is not a real date: {v}")
            return None
    eff, exp = d("effective_date", True), d("expiry_date", False)
    if eff and exp and exp < eff:
        errs.append("expiry_date is before effective_date")
    status = str(raw.get("status", "published")).strip().lower()
    if status not in STATUSES:
        errs.append(f"status must be one of {STATUSES}")
    region = [x.upper() if x.lower() not in ("*", "all", "global") else ALL for x in _list(raw.get("region", ALL))] or [ALL]
    for r in region:
        if r != ALL and not _REGION.fullmatch(r):
            errs.append(f"invalid region {r!r}")
    product = [ALL if x.lower() in ("*", "all") else x.lower() for x in _list(raw.get("product", ALL))] or [ALL]
    if errs:
        raise MetadataError(errs)
    warnings = []
    if "region" not in raw:
        warnings.append("region not set: treated as all regions")
    if "product" not in raw:
        warnings.append("product not set: treated as all products")
    return DocMeta(doc_id, title, dt, ver, lvl, eff, exp, sorted(set(product)), sorted(set(region)),
                   (str(raw.get("policy_key", "")).strip().lower() or doc_id), status,
                   [a.lower() for a in _list(raw.get("aliases", ""))], warnings)


# ------------------------------------------------------------------------------------------ text cleaning
_COMMENT = re.compile(r"<!--.*?-->", re.S)
_MD_COMMENT = re.compile(r"(?m)^\s*\[//\]:\s*#.*$")
_HIDDEN_HTML = re.compile(r"<(\w+)[^>]*(?:display\s*:\s*none|visibility\s*:\s*hidden|font-size\s*:\s*0|hidden\b|"
                          r"aria-hidden=[\"']true)[^>]*>.*?</\1>", re.S | re.I)
_SCRIPT = re.compile(r"<(script|style)\b.*?</\1>", re.S | re.I)
_INVISIBLE = re.compile(r"[​-‏‪-‮⁠-⁤⁦-⁩﻿­]")
_CTRL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def strip_hidden(text: str) -> tuple[str, int]:
    """Remove constructs that are invisible to a human reader but visible to a model."""
    n = 0
    for rx in (_COMMENT, _MD_COMMENT, _HIDDEN_HTML, _SCRIPT):
        text, k = rx.subn(" ", text)
        n += k
    text, k = _INVISIBLE.subn("", text)
    n += 1 if k else 0
    text = _CTRL.sub("", unicodedata.normalize("NFKC", text))
    return text, n


def html_to_text(text: str) -> str:
    text = re.sub(r"(?i)<br\s*/?>|</(p|div|li|tr|h[1-6])>", "\n", text)
    text = re.sub(r"(?i)<h([1-6])[^>]*>", lambda m: "\n" + "#" * int(m.group(1)) + " ", text)
    text = re.sub(r"<[^>]+>", " ", text)
    import html as _h
    return _h.unescape(text)
