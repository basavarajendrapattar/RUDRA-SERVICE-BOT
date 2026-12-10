"""Per-message analysis (with conversation context) and conversation-level mood.

Labels: positive, neutral, negative, frustrated, urgent, sarcastic. Polarity (positive/neutral/negative) is exclusive; the other
three are flags that can co-occur. Every score is in [0, 1]. Sarcasm flips the *effective* polarity to negative."""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field

from . import lexicon as L

POLARITY = ("positive", "neutral", "negative")
FLAG_THRESHOLD = {"frustrated": 0.5, "urgent": 0.5, "sarcastic": 0.5}


@dataclass
class Analysis:
    text_language: str
    language_confidence: float
    polarity: str                       # raw polarity from the words
    effective_polarity: str             # after sarcasm: what the customer really feels
    primary: str                        # sarcastic > frustrated > urgent (when negative) > polarity
    labels: list[str]
    scores: dict
    confidence: float                   # confidence in `primary`
    risks: list[str] = field(default_factory=list)
    risk_confidence: float = 0.0
    evidence: list[str] = field(default_factory=list)
    resolved_cue: bool = False

    def as_dict(self) -> dict:
        return {k: getattr(self, k) for k in ("text_language", "language_confidence", "polarity", "effective_polarity",
                                              "primary", "labels", "scores", "confidence", "risks", "risk_confidence",
                                              "evidence", "resolved_cue")}

    @property
    def negative(self) -> bool:
        return self.effective_polarity == "negative" or "frustrated" in self.labels

    @property
    def high_risk(self) -> bool:
        return bool(self.risks)


def _match(tokens: list[str], table: dict, start: int):
    for n in (4, 3, 2, 1):
        key = tuple(tokens[start:start + n])
        if len(key) == n and key in table:
            return n, table[key]
    return 0, 0.0


def _negated(tokens: list[str], i: int) -> bool:
    return any(t in L.NEGATORS for t in tokens[max(0, i - 3):i])


def _scan(tokens: list[str]) -> dict:
    pos = neg = frus = urg = strong = 0.0
    hits_pos, hits_neg, hits_frus, hits_urg = [], [], [], []
    i = 0
    while i < len(tokens):
        mult = 1.4 if i and tokens[i - 1] in L.INTENSIFIERS else 1.0
        n, w = _match(tokens, L.STRONG_NEG, i)
        kind = "neg"
        if not n:
            n, w = _match(tokens, L.NEG, i)
        else:
            strong += w
        if not n:
            n, w = _match(tokens, L.POS, i)
            kind = "pos"
        if n:
            phrase = " ".join(tokens[i:i + n])
            if _negated(tokens, i):
                if kind == "pos":
                    neg += 0.8 * w * mult
                    hits_neg.append(f"not {phrase}")
                else:
                    pos += 0.5 * w * mult
                    hits_pos.append(f"not {phrase}")
            elif kind == "pos":
                pos += w * mult
                hits_pos.append(phrase)
            else:
                neg += w * mult
                hits_neg.append(phrase)
        nf, wf = _match(tokens, L.FRUS, i)
        if nf:
            frus += wf
            hits_frus.append(" ".join(tokens[i:i + nf]))
        nu, wu = _match(tokens, L.URG, i)
        if nu:
            if not _negated(tokens, i):
                urg += wu
                hits_urg.append(" ".join(tokens[i:i + nu]))
        i += max(n, nf, nu, 1) if (n or nf or nu) else 1
    return {"pos": pos, "neg": neg, "frus": frus, "urg": urg, "strong": strong,
            "hits": {"positive": hits_pos, "negative": hits_neg, "frustration": hits_frus, "urgency": hits_urg}}


def _style(raw: str) -> dict:
    words = [w for w in re.findall(r"[^\W\d_]{3,}", raw) if w.isascii() or w.isalpha()]
    caps = [w for w in words if w.isupper()]
    letters = [w for w in re.findall(r"[^\W\d_]+", raw)]
    return {"shout": len(caps) >= 2 and len(caps) / max(len(letters), 1) >= 0.3 or len(caps) >= 3,
            "exclaim": raw.count("!"), "ellipsis": "..." in raw or "…" in raw, "question": raw.count("?"),
            "emoji_pos": sum(c in L.EMOJI_POS for c in raw), "emoji_neg": sum(c in L.EMOJI_NEG for c in raw),
            "emoji_sarc": sum(c in L.SARCASM_EMOJI for c in raw), "slash_s": bool(re.search(r"(?<!\w)/s\b", raw)),
            "quoted": bool(re.search(r"[\"“'‘]\s?(great|good|helpful|perfect|wonderful|fantastic|amazing|excellent|nice|service|support)\s?[\"”'’]", raw, re.I))}


def detect_risks(raw: str) -> tuple[list[str], float]:
    folded = L.fold(raw)
    found, strength = [], 0.0
    for name, (_, pats) in L.RISKS.items():
        n = sum(1 for p in pats if p.search(folded))
        if n:
            found.append(name)
            strength = max(strength, min(0.97, 0.7 + 0.12 * n))
    return found, strength


def _sarcasm(raw: str, folded: str, tokens: list[str], sc: dict, st: dict, history: list[Analysis]) -> tuple[float, list[str]]:
    ev, score = [], 0.0
    phrase = next((p for p in L.SARCASM_PHRASES if p.strip(",") in folded), None)
    contrast = any(t in L.CONTRAST for t in tokens) or any(p.search(folded) for p in L.CAUSAL_OK)
    situation = sum(1 for t in tokens if t in L.SITUATION_NEG)
    prior_neg = sum(1 for h in history[-3:] if h.negative)
    praise = [t for t in tokens if t in L.PRAISE]
    negative_content = sc["neg"] > 0 or sc["frus"] >= 0.5 or situation > 0
    if st["slash_s"]:
        score, ev = 1.0, ["/s marker"]
    if st["emoji_sarc"]:
        score = max(score, 0.55 + (0.2 if negative_content or prior_neg else 0.0))
        ev.append("sarcastic emoji")
    if phrase:
        if phrase in L.SARCASM_ALWAYS:
            base = 0.9
        elif negative_content or prior_neg:
            base = 0.7 + (0.15 if negative_content and prior_neg else 0.0)
        elif st["ellipsis"] or st["exclaim"] >= 2:
            base = 0.5
        else:
            base = 0.25                                         # "very helpful" on its own is just praise
        score = max(score, base)
        ev.append(f"sarcastic phrase '{phrase}'")
    if praise and negative_content and not contrast:           # praise next to a bad situation: "Great, another delay."
        s = 0.65 + 0.1 * min(situation, 2) + (0.1 if st["exclaim"] or st["ellipsis"] else 0) + (0.1 if prior_neg else 0)
        score = max(score, min(s, 0.95))
        ev.append("praise contradicting a negative situation")
    if st["quoted"]:
        score = max(score, 0.55)
        ev.append("quoted praise")
    if praise and prior_neg and not negative_content and not any(p.search(folded) for p in L.RESOLUTION):
        if len(tokens) <= 8 and (st["exclaim"] >= 1 or st["ellipsis"] or phrase or {"oh", "wow", "sure", "so", "really", "yeah"} & set(tokens)):
            score = max(score, 0.55 + 0.1 * min(prior_neg, 2))
            ev.append("exaggerated praise right after complaints")
        elif len(tokens) <= 4:
            score = max(score, 0.35)
            ev.append("bare praise after complaints (ambiguous)")
    if sc["neg"] > 1.5 * max(sc["pos"], 0.1) and not st["slash_s"] and not phrase:
        score *= 0.6                                            # mostly genuine negativity
    return min(score, 0.97), ev


def analyze_message(text: str, history: list[Analysis] | None = None) -> Analysis:
    history = history or []
    raw = text or ""
    folded = L.GREETING.sub(" ", L.fold(raw))          # "good morning" is a greeting, not praise
    tokens = L.tokenize(folded)
    lang, lconf = L.detect_language(raw)
    sc, st = _scan(tokens), _style(raw)
    P, N = sc["pos"] + 0.4 * st["emoji_pos"], sc["neg"] + 0.5 * st["emoji_neg"]
    # polarity
    z_pos, z_neg = 1.5 * P, 1.5 * N
    z_neu = 1.0 if (P + N) < 1 else 0.3
    ex = [math.exp(z) for z in (z_pos, z_neu, z_neg)]
    probs = [e / sum(ex) for e in ex]
    pol_idx = max(range(3), key=lambda i: probs[i])
    if P > 0 and N > 0 and abs(probs[0] - probs[2]) < 0.1:
        pol_idx, mixed = 1, True
    else:
        mixed = False
    polarity = POLARITY[pol_idx]
    # flags
    f_total = sc["frus"] + 0.2 * sc["strong"] + (0.8 if st["shout"] else 0) + (0.5 if st["exclaim"] >= 3 else 0)
    if sum(1 for h in history[-3:] if h.negative) >= 2 and sc["frus"] > 0:
        f_total += 0.5
    frustrated = min(1.0, f_total / 2.0) if (N > 0 or sc["frus"] >= 1.0 or st["shout"]) else 0.0
    u_total = sc["urg"] + (0.3 if st["exclaim"] >= 2 and sc["urg"] else 0)
    urgent = min(1.0, u_total)
    sarcasm, s_ev = _sarcasm(raw, folded, tokens, sc, st, history)
    risks, risk_conf = detect_risks(raw)
    resolved = any(p.search(folded) for p in L.RESOLUTION) and N == 0 and not st["emoji_neg"]
    scores = {"positive": probs[0], "neutral": probs[1], "negative": probs[2], "frustrated": frustrated,
              "urgent": urgent, "sarcastic": sarcasm}
    labels = [polarity]
    effective = polarity
    if sarcasm >= FLAG_THRESHOLD["sarcastic"]:
        labels.append("sarcastic")
        if polarity != "negative":
            effective = "negative"
            scores["negative"] = max(scores["negative"], sarcasm * 0.9)
            scores["positive"] = min(scores["positive"], 1 - scores["negative"])
            labels[0] = "negative"
    if frustrated >= FLAG_THRESHOLD["frustrated"]:
        labels.append("frustrated")
        if effective == "positive":
            effective = "negative"
        elif effective == "neutral" and frustrated >= 0.6:
            effective = "negative"
    if urgent >= FLAG_THRESHOLD["urgent"]:
        labels.append("urgent")
    # a calm high-risk report stays calm (polarity neutral) but is flagged through `risks`
    if "sarcastic" in labels:
        primary, conf = "sarcastic", sarcasm
    elif "frustrated" in labels:
        primary, conf = "frustrated", max(frustrated, probs[2] * 0.8)
    elif "urgent" in labels and effective != "positive":
        primary, conf = "urgent", urgent
    else:
        primary, conf = polarity, probs[pol_idx]
        if mixed:
            conf = 0.4
    evidence = [f"{k}: {', '.join(v[:4])}" for k, v in sc["hits"].items() if v] + s_ev
    if risks:
        evidence.append("risk: " + ", ".join(risks))
    # confidence is reduced when the language is not covered by the lexicons or the message is very short
    if lang not in L.SUPPORTED and not (P or N or sc["frus"] or sc["urg"] or risks):
        conf *= 0.6
    if len(tokens) <= 2 and primary in POLARITY and not (P or N):
        conf = min(conf, 0.5)
    return Analysis(lang, round(lconf, 3), polarity, effective, primary, labels,
                    {k: round(v, 3) for k, v in scores.items()}, round(max(0.05, min(0.99, conf)), 3), risks,
                    round(risk_conf, 3), evidence, resolved)


# ------------------------------------------------------------------------------------------------ conversation
def conversation_state(history: list[Analysis], window: int = 5, decay: float = 0.7) -> dict:
    """Mood of the whole conversation from per-message analyses (customer messages, oldest first)."""
    if not history:
        return {"mood": "neutral", "score": 0.0, "confidence": 0.0, "trend": "stable", "negative_streak": 0,
                "negative_in_window": 0, "frustrated_streak": 0, "messages": 0}
    vals, ws = [], []
    for age, a in enumerate(reversed(history)):
        v = {"positive": 1.0, "neutral": 0.0, "negative": -1.0}[a.effective_polarity]
        if a.negative and a.effective_polarity != "negative":
            v = -1.0
        vals.append(v * (0.4 + 0.6 * a.confidence))
        ws.append(decay ** age)
    score = sum(v * w for v, w in zip(vals, ws)) / sum(ws)
    streak = 0
    for a in reversed(history):
        if a.negative:
            streak += 1
        elif a.effective_polarity == "positive" or a.resolved_cue:
            break
        else:
            continue                                            # neutral messages neither break nor extend the streak
    fstreak = 0
    for a in reversed(history):
        if "frustrated" in a.labels:
            fstreak += 1
        else:
            break
    recent = history[-window:]
    for i in range(len(recent) - 1, -1, -1):                    # a positive / resolved message starts a fresh count
        if (recent[i].resolved_cue or recent[i].effective_polarity == "positive") and not recent[i].negative:
            recent = recent[i + 1:]
            break
    n_neg = sum(1 for a in recent if a.negative)
    mood = "negative" if score <= -0.25 or n_neg >= 2 and score < 0 else "positive" if score >= 0.25 else "neutral"
    half = max(len(history) // 2, 1)
    early = sum(1 for a in history[:half] if a.negative) / half
    late = sum(1 for a in history[half:] if a.negative) / max(len(history) - half, 1)
    trend = "worsening" if late > early + 0.2 else "improving" if late < early - 0.2 else "stable"
    conf = min(0.99, abs(score) * 0.8 + 0.1 * min(len(history), 4))
    return {"mood": mood, "score": round(score, 3), "confidence": round(conf, 3), "trend": trend,
            "negative_streak": streak, "negative_in_window": n_neg, "frustrated_streak": fstreak, "messages": len(history)}
