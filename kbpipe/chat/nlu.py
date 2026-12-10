"""Rule-based multilingual NLU: entity protection, language detection (mixed + transliterated), fuzzy intents, segmentation."""
from __future__ import annotations

import math
import re
import unicodedata
from datetime import date
from functools import lru_cache

from . import lang as L

SENT = set(".!?;।\n")
WRONG = {"wrong", "galat", "incorrect", "incorrecto", "incorreto", "errado", "falsch", "faux", "mistake", "thappu", "thavaru",
         "गलत", "ग़लत", "ತಪ್ಪು", "தவறு", "తప్పు", "equivocado", "erroné"}
DEFAULT_FUZZY = {"enabled": True, "short": 1, "long": 2, "min_len": 4, "long_len": 8}


def fold_lp(s: str) -> str:
    """Lower-case + strip accents, length preserving (so spans map back to the raw text)."""
    out = []
    for c in s:
        if c in "ßẞ":
            out.append("s"); continue
        if ord(c) < 0x250:
            d = unicodedata.normalize("NFD", c)
            out.append((d[0] if d else c).lower()[:1])
        else:
            out.append(c.lower()[:1] or c)
    return "".join(out)


def _isword(c: str) -> bool:
    cat = unicodedata.category(c)
    return c.isalnum() or c in "'’_⟦⟧" or cat[0] == "M" or cat == "Cf"


def tokenize(s: str) -> list[str]:
    toks, cur = [], []
    for c in s:
        if _isword(c):
            cur.append(c)
        else:
            if cur:
                toks.append("".join(cur)); cur = []
            if not c.isspace():
                toks.append(c)
    if cur:
        toks.append("".join(cur))
    return toks


def canon(t: str) -> str:
    if t.startswith("⟦"):
        return t
    t = t.replace("'", "").replace("’", "")
    if t and t.isascii() and t.isalpha():
        t = re.sub(r"(.)\1+", r"\1", t)
    return t


def edist(a: str, b: str, mx: int) -> int:
    if abs(len(a) - len(b)) > mx:
        return mx + 1
    prev2, prev = None, list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i] + [0] * len(b)
        rmin = cur[0]
        for j, cb in enumerate(b, 1):
            c = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb))
            if prev2 is not None and i > 1 and j > 1 and ca == b[j - 2] and a[i - 2] == cb:
                c = min(c, prev2[j - 2] + 1)
            cur[j] = c
            rmin = min(rmin, c)
        if rmin > mx:
            return mx + 1
        prev2, prev = prev, cur
    return prev[-1]


def _allowed(n: int, fz: dict) -> int:
    if not fz.get("enabled", True) or n < fz["min_len"]:
        return 0
    return fz["long"] if n >= fz["long_len"] else fz["short"]


def _words(s: str) -> list[str]:
    return [w.strip() for w in s.split(",") if w.strip()]


def _ctoks(phrase: str) -> tuple:
    return tuple(canon(t) for t in tokenize(fold_lp(phrase)))


def _script_lang(t: str):
    for ch in t:
        if not (ch.isalpha() or unicodedata.category(ch)[0] == "M"):
            continue
        o = ord(ch)
        for lg, (a, b) in L.SCRIPTS.items():
            if ord(a) <= o <= ord(b):
                return lg
        for a, b in L.FOREIGN_SCRIPTS:
            if ord(a) <= o <= ord(b):
                return "foreign"
        return None
    return None


class Lex:
    def __init__(self, langs, extra=None):
        self.langs = tuple(langs)
        self.word_langs: dict[str, set] = {}
        self.kw: list[tuple] = []
        self.social = {k: [] for k in L.SOCIAL}
        for lg in L.LANGS:
            for w in _words(L.MARKERS[lg]) + _words(L.EN_COMMON if lg == "en" else ""):
                for t in _ctoks(w):
                    if len(t) >= 2:
                        self.word_langs.setdefault(t, set()).add(lg)
            for kind, d in L.SOCIAL.items():
                for ph in _words(d.get(lg, "")):
                    toks = _ctoks(ph)
                    if lg in langs:
                        self.social[kind].append(toks)
                    if len(toks) == 1 and len(toks[0]) >= 2:
                        self.word_langs.setdefault(toks[0], set()).add(lg)
        for intent, per in L.INTENTS.items():
            for lg, s in per.items():
                for ph in _words(s):
                    toks = _ctoks(ph)
                    for t in toks:
                        if len(t) >= 4:
                            self.word_langs.setdefault(t, set()).add(lg)
                    if lg in langs:
                        self.kw.append((intent, lg, toks))
        for intent, phs in (extra or {}).items():
            for ph in phs:
                self.kw.append((intent, "*", _ctoks(ph)))
        self.kw.sort(key=lambda k: -len(k[2]))
        self.vocab: dict[str, list[str]] = {}
        for w in self.word_langs:
            self.vocab.setdefault(w[0], []).append(w)
        self.neg = {canon(fold_lp(x)) for x in L.NEGATION}
        self.corr = []
        for lg in langs:
            for ph in _words(L.CORRECTION.get(lg, "")):
                t = _ctoks(ph)
                if not (len(t) == 1 and t[0] in self.neg):
                    self.corr.append(t)
        self.conj = {canon(fold_lp(x)) for x in L.CONJUNCTIONS}
        self.anaph = [_ctoks(p) for lg in langs for p in _words(L.ANAPHORA.get(lg, ""))]
        self.ordinals = {k: {canon(fold_lp(w)) for w in _words(v)} for k, v in L.ORDINALS.items()}
        self.alias: dict[str, str] = {}
        self.alias_native: list[tuple[str, str]] = []
        for lg in L.LANGS:
            for a in _words(L.LANG_ALIASES[lg]):
                t = canon(fold_lp(a))
                (self.alias if t.isascii() else None) is not None and self.alias.setdefault(t, lg)
                if not t.isascii():
                    self.alias_native.append((t, lg))
        self.wrong = {canon(fold_lp(w)) for w in WRONG}

    def fuzzy_langs(self, t: str, fz: dict):
        mx = _allowed(len(t), fz)
        if len(t) < 5 or not mx:
            return None
        best, hit = mx + 1, set()
        for w in self.vocab.get(t[0], []):
            d = edist(t, w, mx)
            if d < best:
                best, hit = d, set(self.word_langs[w])
            elif d == best and d <= mx:
                hit |= self.word_langs[w]
        return hit if best <= mx else None


@lru_cache(maxsize=64)
def _lex(langs: tuple, extra_json: str):
    import json
    return Lex(langs, json.loads(extra_json) if extra_json else None)


def get_lex(langs, extra=None) -> Lex:
    import json
    return _lex(tuple(langs), json.dumps(extra, sort_keys=True) if extra else "")


# ------------------------------------------------------------------------------------------------- entities
_CUES = ("order|orders|pedido|pedidos|commande|commandes|bestellung|bestellnummer|encomenda|odr|ऑर्डर|आर्डर|ಆರ್ಡರ್|ஆர்டர்|ఆర్డర్")
_ORD_PREFIX = re.compile(r"(?<![\w-])(?:ORD|ODR)(?:[-_]?[A-Z0-9]*\d[A-Z0-9-]*|\s\d{2,}[A-Z0-9-]*)(?!\w)", re.I)
_ORD_CUE = re.compile(r"(?<!\w)(?:%s)\s*(?:id|number|no\.?|nr\.?|num|nummer|numero|número|आईडी|आइडी|ಐಡಿ|ஐடி|ఐడి|#|:)?\s*[#:]?\s*(?:is|es|ist|hai|है|tha|era)?\s*[#:]?\s*"
                      r"(?P<v>(?:[A-Za-z]{0,4}-?\d{3,}|\d{2}-[A-Za-z0-9]+)[A-Za-z0-9-]*)" % _CUES, re.I)
_ORD_HASH = re.compile(r"(?<![\w&])#(?P<v>\d{4,})")
_PROD = re.compile(r"(?<![\w-])(?=[A-Za-z0-9-]*\d)(?=[A-Za-z0-9-]*[A-Za-z])[A-Za-z][A-Za-z0-9]*(?:-[A-Za-z0-9]+)*(?![\w-])")
_ISO = re.compile(r"(?<![\d/.-])(\d{4})-(\d{2})-(\d{2})(?!\d)")
_NUMD = re.compile(r"(?<![\d/.-])(\d{1,2})[/.-](\d{1,2})[/.-](\d{2,4})(?!\d)")


def _month_map():
    m = {}
    for names in L.MONTHS.values():
        for i, n in enumerate(names.split(), 1):
            m[fold_lp(n)] = i
    for a, i in L.MONTH_ABBR.items():
        m.setdefault(fold_lp(a), i)
    return m


_MONTHS = _month_map()
_MALT = "|".join(sorted((re.escape(k) for k in _MONTHS), key=len, reverse=True))
_DMY = re.compile(r"(?<![\w])(\d{1,2})(?:st|nd|rd|th|er|º|\.)?\s*(?:of\s+|de\s+|do\s+|du\s+|del\s+)?(%s)(?![a-z])(?:\s*(?:,|de\s+|del\s+|do\s+)?\s*(\d{4}))?" % _MALT)
_MDY = re.compile(r"(?<![\w])(%s)\s+(\d{1,2})(?:st|nd|rd|th)?(?!\d)(?:\s*,?\s*(\d{4}))?" % _MALT)


def _mk(y, m, d):
    try:
        return date(y, m, d).isoformat()
    except ValueError:
        return None


NAME_RES = [re.compile(p, re.I) for p in L.NAME_PATTERNS]
_NAME_STOP = {canon(fold_lp(x)) for x in L.NAME_STOP} | {canon(fold_lp(x)) for x in L.CONJUNCTIONS} | {canon(fold_lp(x)) for x in L.NEGATION}


def extract_entities(text: str):
    ft = fold_lp(text)
    cands = []  # (prio, start, end, kind, extra)
    for rx in (_ORD_PREFIX,):
        for m in rx.finditer(text):
            cands.append((0, m.start(), m.end(), "order_id", {}))
    for m in _ORD_CUE.finditer(text):
        if _ISO.fullmatch(m.group("v")) or _NUMD.fullmatch(m.group("v")):
            continue
        cands.append((0, m.start("v"), m.end("v"), "order_id", {}))
    for m in _ORD_HASH.finditer(text):
        cands.append((0, m.start("v"), m.end("v"), "order_id", {}))
    for m in _ISO.finditer(text):
        cands.append((1, m.start(), m.end(), "date", {"norm": _mk(int(m[1]), int(m[2]), int(m[3]))}))
    for m in _NUMD.finditer(text):
        a, b, y = int(m[1]), int(m[2]), int(m[3])
        y = y + 2000 if y < 100 else y
        amb = False
        if a > 12:
            norm = _mk(y, b, a)
        elif b > 12:
            norm = _mk(y, a, b)
        else:
            norm, amb = _mk(y, b, a), a != b
        cands.append((1, m.start(), m.end(), "date", {"norm": norm, "ambiguous": amb}))
    for m in _DMY.finditer(ft):
        mo = _MONTHS[m[2]]
        cands.append((1, m.start(), m.end(), "date", {"norm": _mk(int(m[3]), mo, int(m[1])) if m[3] else f"--{mo:02d}-{int(m[1]):02d}"}))
    for m in _MDY.finditer(ft):
        mo = _MONTHS[m[1]]
        cands.append((1, m.start(), m.end(), "date", {"norm": _mk(int(m[3]), mo, int(m[2])) if m[3] else f"--{mo:02d}-{int(m[2]):02d}"}))
    for m in _PROD.finditer(text):
        if len(m.group()) >= 3:
            cands.append((2, m.start(), m.end(), "product", {}))
    for rx in NAME_RES:
        for m in rx.finditer(text):
            raw = m.group("n")
            toks = raw.split()
            keep = []
            for t in toks[:3]:
                t2 = t.strip(".,;:!?")
                if not t2 or canon(fold_lp(t2)) in _NAME_STOP or any(ch.isdigit() for ch in t2):
                    break
                keep.append(t2)
                if t != t2:
                    break
            if keep:
                s = m.start("n")
                val = " ".join(keep)
                e = s + len(raw[:raw.index(keep[-1], 0) + len(keep[-1])]) if keep[-1] in raw else s + len(val)
                cands.append((3, s, e, "name", {"raw_override": text[s:e]}))
    cands.sort(key=lambda c: (c[0], -(c[2] - c[1]), c[1]))
    acc = []
    for c in cands:
        if all(c[2] <= a[1] or c[1] >= a[2] for a in acc):
            acc.append(c)
    acc.sort(key=lambda c: c[1])
    cnt, ents = {}, []
    for pr, s, e, kind, ex in acc:
        k = kind[0]
        i = cnt.get(k, 0); cnt[k] = i + 1
        ents.append({"id": f"{k}{i}", "kind": kind, "raw": text[s:e].strip(), "start": s, "end": e, **{x: y for x, y in ex.items() if x != "raw_override"}})
    prot = text
    for en in reversed(ents):
        prot = prot[:en["start"]] + f" ⟦{en['id']}⟧ " + prot[en["end"]:]
    return ents, prot


# ------------------------------------------------------------------------------------------------- detection
def _is_ling(t: str) -> bool:
    return bool(t) and not t.startswith("⟦") and any(ch.isalpha() for ch in t)


def detect(ctoks: list[str], lex: Lex, fz: dict, prefer: tuple = ()) -> dict:
    sc: dict[str, float] = {}
    known = unknown = n = foreign = 0
    native_hi = latin_hi = 0
    for t in ctoks:
        if not _is_ling(t):
            continue
        sl = _script_lang(t)
        if sl == "foreign":
            foreign += 1; n += 1; continue
        if sl:
            sc[sl] = sc.get(sl, 0) + 1.5; known += 1; n += 1
            if sl == "hi":
                native_hi += 1
            continue
        if len(t) < 2:
            continue
        n += 1
        ls = lex.word_langs.get(t) or lex.fuzzy_langs(t, fz)
        if ls:
            w = 1.0 / len(ls)
            for lg in ls:
                sc[lg] = sc.get(lg, 0) + w
            known += 1
            if "hi" in ls:
                latin_hi += 1
        else:
            unknown += 1
    out = {"n": n, "known": known, "unknown": unknown, "foreign": foreign / n if n else 0.0,
           "lang": None, "conf": 0.0, "mixed": False, "langs": [], "neutral": n == 0,
           "script": "native" if native_hi >= latin_hi and native_hi else "latin"}
    if not sc:
        return out
    tot = sum(sc.values())
    ranked = sorted(sc.items(), key=lambda kv: (-kv[1], prefer.index(kv[0]) if kv[0] in prefer else len(prefer), kv[0]))
    top, s1 = ranked[0]
    share = s1 / tot
    out["lang"] = top
    out["conf"] = round(share * known / (known + 0.35 * unknown), 3)
    out["langs"] = [(lg, round(v / tot, 3)) for lg, v in ranked if v / tot >= 0.15]
    if len(ranked) > 1 and ranked[1][1] / tot >= 0.25 and ranked[1][1] >= 1.0:
        out["mixed"] = True
    return out


# ------------------------------------------------------------------------------------------------- intents
def _find(ctoks, phrase):
    n = len(phrase)
    return [i for i in range(len(ctoks) - n + 1) if tuple(ctoks[i:i + n]) == phrase]


def score_intents(ctoks, lex: Lex, detected: set, fz: dict, lo=0, hi=None) -> dict:
    hi = len(ctoks) if hi is None else hi
    seg = ctoks[lo:hi]
    scores: dict[str, float] = {}
    claimed: dict[str, set] = {}
    for intent, lg, toks in lex.kw:
        w = 1.0 if (lg in detected or lg == "*") else 0.8
        for i in _find(seg, toks):
            pos = set(range(i, i + len(toks)))
            cl = claimed.setdefault(intent, set())
            if pos & cl:
                continue
            cl |= pos
            scores[intent] = scores.get(intent, 0) + w * (1.0 if len(toks) == 1 else 1.5)
    for intent, lg, toks in lex.kw:                      # multi-word phrases with spelling errors ("wher is")
        n = len(toks)
        if n < 2 or not fz.get("enabled", True):
            continue
        for i in range(len(seg) - n + 1):
            pos = set(range(i, i + n))
            if pos & claimed.get(intent, set()):
                continue
            ok = True
            for a, b in zip(seg[i:i + n], toks):
                if a == b:
                    continue
                mx = _allowed(len(b), fz)
                if not (mx and len(a) >= 4 and a[0] == b[0] and edist(a, b, mx) <= mx):
                    ok = False
                    break
            if ok:
                claimed.setdefault(intent, set()).update(pos)
                scores[intent] = scores.get(intent, 0) + 1.2 * (1.0 if (lg in detected or lg == "*") else 0.8)
    for i, t in enumerate(seg):
        if not _is_ling(t) or not t.isascii() or t in lex.word_langs or len(t) < 4:
            continue
        mx = _allowed(len(t), fz)
        if not mx:
            continue
        best = None
        for intent, lg, toks in lex.kw:
            if len(toks) != 1 or i in claimed.get(intent, ()):
                continue
            k = toks[0]
            if len(k) < 4 or not k.isascii() or (k[0] != t[0] and len(t) < fz["long_len"]):
                continue
            d = edist(t, k, mx)
            if d <= mx and (best is None or d < best[0]):
                best = (d, intent, lg)
        if best:
            w = 1.0 if (best[2] in detected or best[2] == "*") else 0.8
            scores[best[1]] = scores.get(best[1], 0) + 0.6 * w
            claimed.setdefault(best[1], set()).add(i)
    return scores


def conf_of(score: float) -> float:
    return round(1 - math.exp(-1.2 * score), 3)


def rank(scores: dict) -> list[tuple[str, float]]:
    return sorted(((k, conf_of(v)) for k, v in scores.items()), key=lambda kv: (-kv[1], kv[0]))


# ------------------------------------------------------------------------------------------------- analysis
def analyze(text: str, lex: Lex, fz: dict | None = None, prefer: tuple = ()) -> dict:
    fz = {**DEFAULT_FUZZY, **(fz or {})}
    ents, prot = extract_entities(text)
    raw_toks = tokenize(fold_lp(prot))
    ctoks = [canon(t) for t in raw_toks]
    det = detect(ctoks, lex, fz, tuple(prefer))
    detected = {lg for lg, _ in det["langs"]} or ({det["lang"]} if det["lang"] else set())
    pos = {t: i for i, t in enumerate(ctoks) if t.startswith("⟦")}
    for en in ents:
        i = pos.get(f"⟦{en['id']}⟧")
        en["tok"] = i
        neg = False
        if i is not None:
            glue = {"order", "pedido", "commande", "bestellung", "encomenda", "is", "es", "ist", "est", "e", "the", "el", "la", "le", "der", "die",
                    "das", "number", "id", "nr", "ऑर्डर", "ಆರ್ಡರ್", "ஆர்டர்", "ఆర్డర్"}
            prev = ctoks[i - 1] if i >= 1 else ""
            neg = prev in lex.neg or (i >= 2 and prev in glue and ctoks[i - 2] in lex.neg) or any(t in lex.wrong for t in ctoks[i + 1:i + 4])
        en["negated"] = neg
    # segmentation
    cuts, hard = [], set()
    for i, t in enumerate(ctoks):
        if t in SENT:
            cuts.append(i); hard.add(i)
        elif t == "," or t in lex.conj:
            cuts.append(i)
    bounds, prev = [], 0
    for c in cuts + [len(ctoks)]:
        if c > prev:
            bounds.append((prev, c))
        prev = c + 1
    pieces = []
    for lo, hi in bounds:
        sc = score_intents(ctoks, lex, detected, fz, lo, hi)
        pieces.append({"lo": lo, "hi": hi, "scores": sc})
    segs = []
    for p in pieces:
        if segs and not p["scores"]:
            segs[-1]["hi"] = p["hi"]
        elif segs and not segs[-1]["scores"]:
            segs[-1]["hi"] = p["hi"]; segs[-1]["scores"] = p["scores"]
        else:
            segs.append(dict(p))
    if not segs and ctoks:
        segs = [{"lo": 0, "hi": len(ctoks), "scores": {}}]
    for s in segs:
        s["scores"] = score_intents(ctoks, lex, detected, fz, s["lo"], s["hi"]) if s["scores"] else {}
        s["ranked"] = rank(s["scores"])
        s["ents"] = [en["id"] for en in ents if en["tok"] is not None and s["lo"] <= en["tok"] < s["hi"]]
    # entities outside any segment range (cut tokens) -> attach to nearest previous segment
    for en in ents:
        if segs and not any(en["id"] in s["ents"] for s in segs):
            tgt = max((s for s in segs if s["lo"] <= (en["tok"] or 0)), key=lambda s: s["lo"], default=segs[0])
            tgt["ents"].append(en["id"])
    social = {}
    ling = [t for t in ctoks if _is_ling(t)]
    for kind, phs in lex.social.items():
        for ph in phs:
            if _find(ctoks, ph):
                social[kind] = True
                break
    short = len(ling) <= 4
    if not short:
        social.pop("affirm", None); social.pop("deny", None)
    strong = any(_find(ctoks, ph) for ph in lex.corr)
    ordinal = None
    for k, ws in lex.ordinals.items():
        if any(t in ws for t in ctoks):
            ordinal = k
            break
    anaph = any(_find(ctoks, ph) for ph in lex.anaph)
    # explicit language switch
    switch = None
    alias_hit = None
    for t in ctoks:
        if t in lex.alias:
            alias_hit = lex.alias[t]; break
        for a, lg in lex.alias_native:
            if t.startswith(a):
                alias_hit = lg; break
        if alias_hit:
            break
    cue = {"reply", "respond", "speak", "talk", "answer", "switch", "change", "language", "lang", "bhasha", "bhasa", "mein", "me", "mai",
           "bolo", "baat", "jawab", "batao", "habla", "hablar", "responde", "responda", "idioma", "parlez", "parle", "repondez", "langue",
           "sprich", "sprechen", "antworte", "antworten", "sprache", "fala", "falar", "em", "auf", "in", "en", "continue", "use", "write",
           "please", "pls", "por", "favor", "kripya", "bitte", "ಭಾಷೆ", "மொழி", "భాష", "में", "भाषा", "बोलो", "बात"}
    if alias_hit and (any(t in cue for t in ctoks) or any(not t.isascii() for t in ctoks) or len(ling) <= 2) and len(ling) <= 9:
        switch = alias_hit
    elif {"auto", "automatic"} & set(ctoks) and ({"language", "lang", "bhasha", "idioma", "langue", "sprache"} & set(ctoks)):
        switch = "auto"
    return {"entities": ents, "protected": prot, "ctoks": ctoks, "lang": det, "segments": segs, "social": social,
            "correction": strong, "ordinal": ordinal, "anaphora": anaph, "switch": switch, "ling": len(ling), "detected": sorted(detected),
            "question": "?" in text or any(t in {canon(x) for x in L.QUESTION_CUES} for t in ctoks)}
