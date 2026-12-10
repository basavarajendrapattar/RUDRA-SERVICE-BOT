"""Lexical retrieval over the chunks that survived access / date / scope filtering (IDF is computed over that set only,
so restricted text can never influence ranking). An optional embedder adds a semantic score."""
from __future__ import annotations

import math
import re
from collections import Counter

from ..textproc import STOPWORDS

_TOK = re.compile(r"[a-z0-9]+")
_EXTRA_STOP = set("policy policies tell know want need many much please could would kindly regarding about get got "
                  "like also any some does do did is are after before within over under bought purchased ordered time then back "
                  "previously old currently today now long fast soon often quickly really mean means work works happen "
                  "happens give gives".split())


def stem(t: str) -> str:
    if t.isdigit() or len(t) <= 3:
        return t
    if t.endswith("ies") and len(t) > 4:
        t = t[:-3] + "y"
    elif t.endswith("sses"):
        t = t[:-2]
    elif t.endswith("s") and not t.endswith("ss") and not t.endswith("us"):
        t = t[:-1]
    for suf in ("ing", "ed"):
        if t.endswith(suf) and len(t) > len(suf) + 3:
            t = t[: -len(suf)]
            break
    if len(t) > 3 and t[-1] == t[-2] and t[-1] not in "ls":
        t = t[:-1]
    return t


class Lexicon:
    def __init__(self, synonyms: list[list[str]]):
        self.canon = {}
        for group in synonyms:
            stems = [stem(w.lower()) for w in group]
            for st in stems:
                self.canon[st] = stems[0]

    def tokens(self, text: str, drop_extra: bool = False) -> list[str]:
        out = []
        for t in _TOK.findall(text.lower()):
            if t in STOPWORDS or (drop_extra and t in _EXTRA_STOP):
                continue
            st = stem(t)
            out.append(self.canon.get(st, st))
        return out


class Retriever:
    def __init__(self, lex: Lexicon, chunks: list[dict], embedder=None):
        """chunks: dicts with text, section and doc (row). Title / section / product / aliases are searchable too."""
        self.lex, self.chunks, self.embedder = lex, chunks, embedder
        self.tok, self.df = [], Counter()
        for c in chunks:
            d = c["doc"]
            head = " ".join([d["title"] or "", c["section"] or "", " ".join(d["aliases"]),
                             "" if "*" in d["products"] else " ".join(d["products"])])
            t = lex.tokens(c["text"]) + lex.tokens(head)
            self.tok.append(t)
            self.df.update(set(t))
        self.n = max(len(chunks), 1)
        self.avg = (sum(len(t) for t in self.tok) / self.n) or 1.0

    def _bm25(self, q: list[str], i: int, k1=1.5, b=0.75) -> float:
        tf, dl, s = Counter(self.tok[i]), len(self.tok[i]), 0.0
        for w in set(q):
            if w in tf:
                idf = math.log(1 + (self.n - self.df[w] + 0.5) / (self.df[w] + 0.5))
                s += idf * tf[w] * (k1 + 1) / (tf[w] + k1 * (1 - b + b * dl / self.avg))
        return s

    def search(self, question: str, k: int) -> tuple[list[dict], list[str]]:
        q = self.lex.tokens(question, drop_extra=True)
        if not q or not self.chunks:
            return [], q
        words = {w for w in q if not w.isdigit()} or set(q)
        # words found nowhere in the authorised corpus weigh the most: they are the topic the customer asked about
        weights = {w: math.log(1 + (self.n - self.df.get(w, 0) + 0.5) / (self.df.get(w, 0) + 0.5)) for w in words}
        total = sum(weights.values()) or 1.0
        sem = self.embedder(question, [c["text"] for c in self.chunks]) if self.embedder else None
        scored = []
        for i, c in enumerate(self.chunks):
            have = set(self.tok[i])
            cov = sum(wt for w, wt in weights.items() if w in have) / total
            s = self._bm25(q, i)
            if sem is not None:
                s = 0.7 * s + 0.3 * max(sem[i], 0) * (s or 1)
            if s > 0:
                scored.append({**c, "score": s, "coverage": cov})
        scored.sort(key=lambda c: (-c["score"], c["doc"]["doc_id"], c["ord"]))
        return scored[:k], q

    def overlap(self, a: str, b: str) -> float:
        ta, tb = set(self.lex.tokens(a, True)), set(self.lex.tokens(b, True))
        return len(ta & tb) / max(min(len(ta), len(tb)), 1)
