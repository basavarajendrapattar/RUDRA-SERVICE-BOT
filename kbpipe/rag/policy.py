"""Which documents may be used at all, and which version of a policy applies.

Order matters and is fixed:  access  ->  status  ->  date (future / expired / superseded)  ->  scope (region, product)
->  per-policy version selection.  Nothing here looks at the question text; ranking only ever sees what survives."""
from __future__ import annotations

import json
import re
from collections import defaultdict
from datetime import date

from .metadata import version_tuple


def load_rows(store) -> list[dict]:
    out = []
    for r in store.query("SELECT * FROM rag_docs"):
        r = dict(r)
        r["effective"] = date.fromisoformat(r["effective_date"])
        r["expiry"] = date.fromisoformat(r["expiry_date"]) if r["expiry_date"] else None
        r["regions"] = json.loads(r["region"]) if r["region"] else ["*"]
        r["products"] = json.loads(r["product"]) if r["product"] else ["*"]
        r["aliases"] = json.loads(r["aliases_json"] or "[]")
        r["vt"] = version_tuple(r["version"])
        out.append(r)
    return out


def is_expired(r: dict, d: date, inclusive: bool) -> bool:
    if r["expiry"] is None:
        return False
    return d > r["expiry"] if inclusive else d >= r["expiry"]


def eligible(rows: list[dict], s: dict, d: date, rank: int) -> tuple[list[dict], dict]:
    """Documents that may be quoted for a question about date `d` by someone cleared up to `rank`."""
    counts = defaultdict(int)
    by_doc: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        if r["access_rank"] > rank:
            counts["access"] += 1
        elif r["status"] != "published":
            counts["status"] += 1
        else:
            by_doc[r["doc_id"]].append(r)
    out = []
    for versions in by_doc.values():
        started = [v for v in versions if v["effective"] <= d]
        counts["future"] += len(versions) - len(started)
        if not started:
            continue
        cur = max(started, key=lambda v: (v["effective"], v["vt"]))     # newest version in force on d supersedes the rest
        counts["superseded"] += len(started) - 1
        if is_expired(cur, d, s["expiry_inclusive"]):
            counts["expired"] += 1                                      # never fall back to an older version
            continue
        out.append(cur)
    return out, dict(counts)


def inactive(rows: list[dict], s: dict, d: date, rank: int) -> list[dict]:
    """Authorised, published documents that are not in force on `d` (expired or not yet effective)."""
    live = {(r["doc_id"], r["version"]) for r in eligible(rows, s, d, rank)[0]}
    return [r for r in rows if r["access_rank"] <= rank and r["status"] == "published"
            and (r["doc_id"], r["version"]) not in live and (r["expiry"] or r["effective"]) and
            (r["effective"] > d or is_expired(r, d, s["expiry_inclusive"]))]


def _expand(values: list[str], groups: dict) -> set[str]:
    out = set()
    for v in values:
        out.add(v)
        out.update(x.upper() for x in groups.get(v, []))
    return out


def scope_match(r: dict, s: dict, region: str | None, product: str | None) -> bool:
    if region and "*" not in r["regions"]:
        want = {region}
        if region in s["region_groups"]:
            want |= {x.upper() for x in s["region_groups"][region]}
        if not (_expand(r["regions"], s["region_groups"]) & want):
            return False
    if product and "*" not in r["products"] and product not in r["products"]:
        return False
    return True


def select(rows: list[dict], s: dict, region: str | None, product: str | None) -> tuple[list[dict], dict]:
    """Apply scope, then pick the version of each policy that applies. `rows` come from eligible()."""
    info = {"needs_region": {}, "needs_product": {}, "conflicts": {}, "scope_dropped": 0}
    pool = [r for r in rows if scope_match(r, s, region, product)]
    info["scope_dropped"] = len(rows) - len(pool)
    groups: dict[str, list[dict]] = defaultdict(list)
    for r in pool:
        groups[r["policy_key"]].append(r)
    out = []
    for key, docs in groups.items():
        by_scope: dict[tuple, list[dict]] = defaultdict(list)
        for r in docs:
            by_scope[(tuple(sorted(r["regions"])), tuple(sorted(r["products"])))].append(r)
        picked = []
        for scope_docs in by_scope.values():
            newest = max(r["effective"] for r in scope_docs)
            top = [r for r in scope_docs if r["effective"] == newest]
            if len({r["doc_id"] for r in top}) > 1:                      # same scope, same day, different documents
                info["conflicts"].setdefault(key, []).extend(sorted(r["doc_id"] for r in top))
                continue
            picked.append(max(top, key=lambda r: r["vt"]))
        if not picked:
            continue
        if s["prefer_specific_scope"] and (region or product):
            def spec(r):
                return (bool(region) and "*" not in r["regions"]) + (bool(product) and "*" not in r["products"])
            best = max(spec(r) for r in picked)
            picked = [r for r in picked if spec(r) == best]
        if not region and len({tuple(sorted(r["regions"])) for r in picked}) > 1:
            info["needs_region"][key] = sorted({x for r in picked for x in r["regions"] if x != "*"})
        if not product and len({tuple(sorted(r["products"])) for r in picked}) > 1:
            info["needs_product"][key] = sorted({x for r in picked for x in r["products"] if x != "*"})
        out.extend(picked)
    return out, info


# ---------------------------------------------------------------------------------------------- claim conflicts
_CLAIM = re.compile(r"(?<![\w.])(?:(?:rs\.?|inr|usd|eur|gbp|\$|€|£|₹)\s*)?(\d[\d,]*(?:\.\d+)?)\s*"
                    r"(%|percent|days?|business days?|working days?|hours?|hrs?|weeks?|months?|years?|minutes?|mins?|"
                    r"gb|mb|tb|rupees|dollars|euros|usd|inr)?", re.I)


def claims(text: str) -> dict[str, set[str]]:
    """{unit: {numbers}} found in a piece of text, e.g. {'day': {'30'}}."""
    out: dict[str, set[str]] = defaultdict(set)
    for m in _CLAIM.finditer(text):
        unit = (m.group(2) or "").lower().replace("business ", "").replace("working ", "")
        unit = {"percent": "%", "hrs": "hour", "hr": "hour", "mins": "minute", "min": "minute"}.get(unit.rstrip("s") if unit not in ("%",) else unit,
                                                                                                 unit.rstrip("s"))
        if unit:
            out[unit].add(m.group(1).replace(",", ""))
    return out


def resolve_claim_conflicts(evidences: list[dict], authority: dict, content_overlap) -> tuple[list[dict], list[dict]]:
    """Drop evidence whose numeric claim contradicts a stronger / newer source about the same thing.
    `evidences`: dicts with text, doc (row), score. Returns (kept, dropped-with-reason). Equal authority and equal date
    leaves both in place: the caller treats that as an unresolved conflict."""
    dropped, drop_ids = [], set()
    for i, a in enumerate(evidences):
        for b in evidences[i + 1:]:
            if a["doc"]["doc_id"] == b["doc"]["doc_id"] or id(a) in drop_ids or id(b) in drop_ids:
                continue
            ca, cb = claims(a["text"]), claims(b["text"])
            clash = [u for u in ca.keys() & cb.keys() if ca[u] != cb[u] and not (ca[u] & cb[u])]
            if not clash or content_overlap(a["text"], b["text"]) < 0.3:
                continue
            ra, rb = authority.get(a["doc"]["doc_type"], 0), authority.get(b["doc"]["doc_type"], 0)
            if ra != rb:
                lose, win = (b, a) if ra > rb else (a, b)
            elif a["doc"]["effective"] != b["doc"]["effective"]:
                lose, win = (b, a) if a["doc"]["effective"] > b["doc"]["effective"] else (a, b)
            else:
                a["unresolved"] = b["unresolved"] = True
                continue
            drop_ids.add(id(lose))
            dropped.append({"dropped": lose["doc"]["doc_id"], "kept": win["doc"]["doc_id"], "units": clash})
    return [e for e in evidences if id(e) not in drop_ids], dropped
