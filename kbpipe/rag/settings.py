"""Static RAG settings (override through Config.rag_settings)."""
from __future__ import annotations

import copy

DEFAULTS: dict = {
    "access_levels": ["public", "customer", "agent", "internal"],      # lowest -> highest
    "role_levels": {"agent": "customer", "operator": "agent", "auditor": "internal", "admin": "internal"},
    "future_lookup_min_level": "internal",       # who may ask about policies not yet in force
    "authority": {"policy": 4, "product_doc": 3, "troubleshooting": 2, "faq": 1},
    "prefer_specific_scope": True,               # region/product specific policy beats the global one of the same key
    "expiry_inclusive": True,                    # expiry_date is the LAST day a document is valid
    "region_groups": {},                         # {"EU": ["DE", "FR", ...]}
    "top_k": 4,
    "chunk_words": 90,
    "min_query_coverage": 0.5,                   # share of the question's content words found in the best chunk
    "ambiguity_margin": 0.85,                    # a runner-up this close to the best score makes the question ambiguous
    "support_threshold": 0.8,                    # share of an answer sentence's words found in its cited chunk
    "max_question_chars": 1000,
    "max_doc_bytes": 1_000_000,
    "backdate_warn_days": 365,
    "synonyms": [["refund", "reimbursement", "reimburse"], ["return", "send"], ["cancel", "cancellation"],
                 ["warranty", "guarantee"], ["price", "cost", "fee", "charge"], ["delivery", "shipping", "ship"],
                 ["password", "passcode"], ["laptop", "notebook"], ["phone", "mobile", "smartphone"]],
    "injection_dominant_ratio": 0.5,             # reject a document if more than this share of it is injected text
}


def build(overrides: dict | None = None) -> dict:
    s = copy.deepcopy(DEFAULTS)
    for k, v in (overrides or {}).items():
        if k not in s:
            raise ValueError(f"unknown rag setting {k!r}")
        s[k] = v
    lv = s["access_levels"]
    if len(set(lv)) != len(lv) or len(lv) < 2:
        raise ValueError("access_levels must be unique and at least two levels")
    for role, level in s["role_levels"].items():
        if level not in lv:
            raise ValueError(f"role_levels.{role}: unknown level {level!r}")
    if s["future_lookup_min_level"] not in lv:
        raise ValueError("future_lookup_min_level must be one of access_levels")
    for k in ("min_query_coverage", "ambiguity_margin", "support_threshold", "injection_dominant_ratio"):
        if not 0 < s[k] <= 1:
            raise ValueError(f"{k} must be in (0, 1]")
    return s
