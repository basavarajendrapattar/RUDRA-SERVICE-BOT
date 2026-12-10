"""Duplicate detection (same customer, same issue, reported again) vs related issues (grouping)."""
from __future__ import annotations

import hashlib
import re

_STOP = set("""a an the i me my we our you your is are was were be been am to of in on at for with and or but not no so it its
this that these those have has had do does did can could would should will just please hi hello thanks thank dear
again also still very really been get got""".split())


def tokens(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", (text or "").lower()) if len(w) > 2 and w not in _STOP}


def jaccard(a: set, b: set) -> float:
    return len(a & b) / len(a | b) if a and b else 0.0


def fingerprint(conversation_id: str, text: str) -> str:
    norm = " ".join(sorted(tokens(text)))
    return hashlib.sha256(f"{conversation_id}|{norm}".encode()).hexdigest()[:32]


def match(draft: dict, candidates: list[dict], threshold: float) -> dict | None:
    """draft/candidate: {family, orders:set, tokens:set}. Returns the best candidate with a reason, or None.
    Never matches when both sides name different orders: a second order is a second issue."""
    best = None
    for c in candidates:
        if c["family"] != draft["family"]:
            continue
        if draft["orders"] and c["orders"] and not (draft["orders"] & c["orders"]):
            continue
        sim = jaccard(draft["tokens"], c["tokens"])
        if draft["orders"] & c["orders"]:
            score, reason = 1.0, "same order and issue type"
        elif sim >= threshold:
            score, reason = sim, f"same issue type and {int(sim * 100)}% similar wording"
        else:
            continue
        if best is None or score > best["score"] or (score == best["score"] and c["created_at"] < best["ticket"]["created_at"]):
            best = {"ticket": c, "score": score, "reason": reason}
    return best
