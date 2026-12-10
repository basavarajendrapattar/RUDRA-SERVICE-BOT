"""Live chat settings (versioned in the database). Languages, thresholds and session timings are all configuration."""
from __future__ import annotations

import copy

from . import lang as L

DEFAULTS: dict = {
    "languages": ["en", "hi", "es", "fr", "de", "pt", "kn", "ta", "te"],
    "default_language": "en",
    "language_confidence_threshold": 0.5,     # below this (and no session language to fall back on) -> ask which language
    "intent_confidence_threshold": 0.5,       # below this -> ask what the customer needs
    "intent_margin": 0.12,                    # top two intents closer than this -> ask which one
    "mixed_language_share": 0.25,             # informational: second language share that flags a mixed message
    "sticky_language": True,                  # keep replying in the session language for short / neutral messages
    "context_turns": 20,                      # customer+bot turns kept in working memory (must be >= 10)
    "max_stored_turns": 200,
    "session_idle_minutes": 30,               # inactivity after which an active session ends
    "restore_window_hours": 24,               # a return inside this window restores the conversation summary
    "restore_from": "last_activity",          # last_activity | session_end
    "purge_expired_after_hours": 24,          # raw turns + summary of sessions older than the window are erased
    "max_message_chars": 2000,
    "max_requests_per_message": 4,
    "max_clarifications": 2,                  # consecutive clarifications before a human hand-off
    "summary_max_chars": 400,
    "fuzzy": {"enabled": True, "short": 1, "long": 2, "min_len": 4, "long_len": 8},
    "extra_keywords": {},                     # {"refund": ["chargeback"]} -> extra intent phrases
}
INTENTS = set(L.INTENTS)


def build(overrides: dict | None = None, base: dict | None = None) -> dict:
    s = copy.deepcopy(base if base is not None else DEFAULTS)
    for k, v in (overrides or {}).items():
        if k not in s:
            raise ValueError(f"unknown chat setting {k!r}")
        if k == "fuzzy":
            if not isinstance(v, dict) or set(v) - set(s["fuzzy"]):
                raise ValueError("fuzzy accepts only " + ", ".join(s["fuzzy"]))
            s["fuzzy"].update(v)
        else:
            s[k] = copy.deepcopy(v)
    validate(s)
    return s


def validate(s: dict) -> None:
    langs = s["languages"]
    if not isinstance(langs, list) or not langs or len(set(langs)) != len(langs):
        raise ValueError("languages must be a non-empty list without duplicates")
    bad = [x for x in langs if x not in L.LANGS]
    if bad:
        raise ValueError(f"unsupported languages {bad}; available: {L.LANGS}")
    if s["default_language"] not in langs:
        raise ValueError("default_language must be one of languages")
    for k in ("language_confidence_threshold", "intent_confidence_threshold", "mixed_language_share"):
        if not 0 <= float(s[k]) <= 1:
            raise ValueError(f"{k} must be between 0 and 1")
    if not 0 <= float(s["intent_margin"]) <= 1:
        raise ValueError("intent_margin must be between 0 and 1")
    if int(s["context_turns"]) < 10:
        raise ValueError("context_turns must be at least 10")
    if int(s["max_stored_turns"]) < int(s["context_turns"]):
        raise ValueError("max_stored_turns must be >= context_turns")
    for k in ("session_idle_minutes", "restore_window_hours", "max_message_chars", "max_requests_per_message", "summary_max_chars"):
        if float(s[k]) <= 0:
            raise ValueError(f"{k} must be positive")
    if float(s["purge_expired_after_hours"]) < 0:
        raise ValueError("purge_expired_after_hours must not be negative")
    if int(s["max_clarifications"]) < 1:
        raise ValueError("max_clarifications must be at least 1")
    if s["restore_from"] not in ("last_activity", "session_end"):
        raise ValueError("restore_from must be 'last_activity' or 'session_end'")
    fz = s["fuzzy"]
    if not (0 <= int(fz["short"]) <= 3 and 0 <= int(fz["long"]) <= 3 and int(fz["min_len"]) >= 2 and int(fz["long_len"]) >= int(fz["min_len"])):
        raise ValueError("fuzzy: edits must be 0..3, min_len >= 2 and long_len >= min_len")
    for intent, phs in s["extra_keywords"].items():
        if intent not in INTENTS:
            raise ValueError(f"extra_keywords: unknown intent {intent!r}")
        if not isinstance(phs, list) or not all(isinstance(p, str) and p.strip() for p in phs):
            raise ValueError("extra_keywords values must be lists of non-empty strings")
