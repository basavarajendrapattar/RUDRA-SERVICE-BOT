"""Text extraction, normalisation, chunking, MinHash near-duplicate signatures and BM25 retrieval."""
from __future__ import annotations

import csv
import hashlib
import html
import io
import json
import math
import re
from collections import Counter

TOKEN_RE = re.compile(r"[a-z0-9]+")
STOPWORDS = set("""a an and are as at be been but by can do does for from has have how i if in into is it
its me my no not of on or our please should so than that the their them then there these they this to
us was we were what when where which who why will with you your yours i'm can't don't""".split())


def tokenize(text: str) -> list[str]:
    return [t for t in TOKEN_RE.findall(text.lower()) if t not in STOPWORDS]


class ExtractionError(ValueError):
    pass


def extract_text(raw: bytes, ext: str) -> str:
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ExtractionError("file is not valid UTF-8 text") from exc
    if ext in (".html", ".htm"):
        text = re.sub(r"(?is)<(script|style|noscript)[^>]*>.*?</\1>", " ", text)
        text = re.sub(r"(?is)<!--.*?-->", " ", text)
        text = re.sub(r"(?i)<br\s*/?>|</(p|div|li|h[1-6]|tr)>", "\n", text)
        text = html.unescape(re.sub(r"<[^>]+>", " ", text))
    elif ext == ".md":
        text = re.sub(r"(?m)^\s{0,3}#{1,6}\s*(.+?)\s*#*\s*$", r"\1.", text)  # headings -> sentences
    elif ext == ".json":
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ExtractionError(f"invalid JSON: {exc.msg}") from exc
        parts: list[str] = []

        def walk(node, key=""):
            if isinstance(node, dict):
                for k, v in node.items():
                    walk(v, k)
            elif isinstance(node, list):
                for v in node:
                    walk(v, key)
            elif isinstance(node, str):
                parts.append(f"{key}: {node}" if key and len(node) < 80 else node)
        walk(data)
        text = "\n".join(parts)
    elif ext == ".csv":
        try:
            rows = list(csv.reader(io.StringIO(text)))
        except csv.Error as exc:
            raise ExtractionError(f"invalid CSV: {exc}") from exc
        if rows and len(rows) > 1:
            header = rows[0]
            text = "\n".join("; ".join(f"{h}: {v}" for h, v in zip(header, r)) for r in rows[1:])
        else:
            text = "\n".join(", ".join(r) for r in rows)
    return text


def normalize(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def content_hash(text: str) -> str:
    """Hash of normalised content - catches duplicates that differ only by whitespace/case."""
    return hashlib.sha256(normalize(text).lower().encode("utf-8")).hexdigest()


_SENT_SPLIT = re.compile(r"(?<=[.!?])\s+|\n{2,}|\n(?=[-*#\d])")


def split_sentences(text: str) -> list[str]:
    return [s.strip() for s in _SENT_SPLIT.split(text) if s and s.strip()]


def chunk_text(text: str, size_words: int) -> list[str]:
    """Sentence-aware packing into chunks of roughly `size_words` words."""
    chunks, cur, n = [], [], 0
    for sent in split_sentences(text):
        w = len(sent.split())
        if cur and n + w > size_words:
            chunks.append(" ".join(cur))
            cur, n = [], 0
        cur.append(sent)
        n += w
    if cur:
        chunks.append(" ".join(cur))
    return chunks


# ---- MinHash for near-duplicate detection (signature persisted in the manifest) ----
_MERSENNE = (1 << 61) - 1
_NUM_PERM = 128
_PERMS = [((i * 0x9E3779B97F4A7C15 + 1) % _MERSENNE | 1, (i * 0xC2B2AE3D27D4EB4F + 7) % _MERSENNE)
          for i in range(1, _NUM_PERM + 1)]


def minhash(text: str, shingle: int = 5) -> list[int]:
    words = TOKEN_RE.findall(text.lower())
    if len(words) < shingle:
        grams = {" ".join(words)}
    else:
        grams = {" ".join(words[i:i + shingle]) for i in range(len(words) - shingle + 1)}
    hashes = [int.from_bytes(hashlib.blake2b(g.encode(), digest_size=8).digest(), "big") for g in grams]
    return [min((a * h + b) % _MERSENNE for h in hashes) for a, b in _PERMS]


def similarity(sig_a: list[int], sig_b: list[int]) -> float:
    if not sig_a or not sig_b or len(sig_a) != len(sig_b):
        return 0.0
    return sum(1 for x, y in zip(sig_a, sig_b) if x == y) / len(sig_a)


# ---- BM25 retrieval ----
class BM25Index:
    def __init__(self, chunks: list[dict], k1: float = 1.5, b: float = 0.75):
        self.chunks = chunks
        self.k1, self.b = k1, b
        self.tfs = [Counter(tokenize(c["text"])) for c in chunks]
        self.lens = [sum(tf.values()) for tf in self.tfs]
        self.avgdl = (sum(self.lens) / len(self.lens)) if self.lens else 0.0
        df: Counter = Counter()
        for tf in self.tfs:
            df.update(tf.keys())
        n = len(chunks)
        self.idf = {t: math.log(1 + (n - f + 0.5) / (f + 0.5)) for t, f in df.items()}

    def search(self, query: str, k: int = 3) -> list[tuple[float, dict]]:
        q = set(tokenize(query))
        if not q or not self.chunks:
            return []
        scored = []
        for i, tf in enumerate(self.tfs):
            s = 0.0
            for t in q:
                f = tf.get(t)
                if f:
                    denom = f + self.k1 * (1 - self.b + self.b * self.lens[i] / (self.avgdl or 1))
                    s += self.idf[t] * f * (self.k1 + 1) / denom
            if s > 0:
                scored.append((s, i))
        scored.sort(key=lambda x: (-x[0], x[1]))
        return [(s, self.chunks[i]) for s, i in scored[:k]]
