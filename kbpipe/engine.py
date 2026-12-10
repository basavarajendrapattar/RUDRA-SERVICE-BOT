"""Answer engine (retrieval + grounded extractive answer + confidence) and quality evaluation."""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable, Protocol

from .textproc import BM25Index, normalize, split_sentences, tokenize

HANDOFF = "I'm not confident I have the right answer, so I'm connecting you with a human agent."
REFUSAL = "I can't help with that request. A support agent has been notified."
UNAVAILABLE = "Our knowledge base is temporarily unavailable. Connecting you with a human agent."


@dataclass
class Answer:
    text: str
    sources: list = field(default_factory=list)
    confidence: float = 0.0
    escalated: bool = False
    reason: str = ""
    contexts: list = field(default_factory=list)

    def public(self) -> dict:
        d = asdict(self)
        d.pop("contexts")
        return d


class Generator(Protocol):
    """Plug an LLM in here. Receives the question and retrieved (masked, injection-filtered) contexts."""
    def __call__(self, question: str, contexts: list[dict]) -> tuple[str, list[str]]: ...


def extractive_generator(question: str, contexts: list[dict]) -> tuple[str, list[str]]:
    q = set(tokenize(question))
    scored = []
    for ci, c in enumerate(contexts):
        for si, sent in enumerate(split_sentences(c["text"])):
            overlap = len(q & set(tokenize(sent)))
            if overlap:
                scored.append((overlap, -ci, -si, normalize(sent), c["doc"]))
    if not scored:
        return "", []
    best = sorted(scored, reverse=True)[:2]
    best.sort(key=lambda x: (-x[1], -x[2]))
    sources = list(dict.fromkeys(b[4] for b in best))
    return " ".join(b[3] for b in best), sources


def support_ratio(answer: str, contexts: list[dict]) -> float:
    """Share of answer content tokens that appear in the retrieved context (grounding proxy)."""
    a = tokenize(answer)
    if not a:
        return 0.0
    ctx = set()
    for c in contexts:
        ctx.update(tokenize(c["text"]))
    return sum(1 for t in a if t in ctx) / len(a)


class AnswerEngine:
    def __init__(self, chunks: list[dict], cfg, masker, injector,
                 generator: Generator = extractive_generator):
        self.cfg, self.masker, self.injector, self.generator = cfg, masker, injector, generator
        # defence in depth: drop any chunk that looks like an injection even if it slipped through ingest
        self.chunks = [c for c in chunks if not injector.scan(c["text"]).flagged]
        self.index = BM25Index(self.chunks)

    def answer(self, question: str) -> Answer:
        if self.injector.scan(question).flagged:
            return Answer(REFUSAL, escalated=True, reason="prompt_injection")
        hits = self.index.search(question, k=self.cfg.top_k)
        if not hits:
            return Answer(HANDOFF, escalated=True, reason="no_relevant_context")
        contexts = [c for _, c in hits]
        q = set(tokenize(question))
        top_score, top = hits[0]
        coverage = len(q & set(tokenize(top["text"]))) / len(q) if q else 0.0
        confidence = round(0.7 * coverage + 0.3 * min(1.0, top_score / 8.0), 3)
        text, sources = self.generator(question, contexts)
        if not text:
            return Answer(HANDOFF, confidence=confidence, escalated=True, reason="no_answer", contexts=contexts)
        if support_ratio(text, contexts) < 0.8:  # generator drifted away from the sources
            return Answer(HANDOFF, confidence=confidence, escalated=True, reason="ungrounded", contexts=contexts)
        if confidence < self.cfg.confidence_escalation_threshold:
            return Answer(HANDOFF, sources=sources, confidence=confidence, escalated=True,
                          reason="low_confidence", contexts=contexts)
        return Answer(self.masker(text), sources=sources, confidence=confidence, contexts=contexts)


# ------------------------------- evaluation -------------------------------
class EvalSetError(RuntimeError):
    pass


def load_golden(path: Path) -> list[dict]:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise EvalSetError(f"evaluation set not found: {path}") from exc
    except json.JSONDecodeError as exc:
        raise EvalSetError(f"evaluation set is invalid JSON: {exc}") from exc
    if not isinstance(data, list) or not data:
        raise EvalSetError("evaluation set must be a non-empty list")
    for i, item in enumerate(data):
        if "question" not in item:
            raise EvalSetError(f"eval item {i} has no 'question'")
        if item.get("expected_source") and not item.get("expected_keywords"):
            raise EvalSetError(f"eval item {i} needs 'expected_keywords'")
    return data


@dataclass
class EvalResult:
    accuracy: float
    grounding: float
    n: int
    failures: list = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


def evaluate(engine: AnswerEngine, golden: list[dict]) -> EvalResult:
    correct = grounded = 0
    failures = []
    for item in golden:
        a = engine.answer(item["question"])
        if not item.get("expected_source"):          # unanswerable: must escalate, not guess
            ok = g = a.escalated
        else:
            text = normalize(a.text).lower()
            ok = (not a.escalated) and all(normalize(k).lower() in text for k in item["expected_keywords"])
            g = (not a.escalated) and item["expected_source"] in a.sources and \
                support_ratio(a.text, a.contexts) >= 0.9
        correct += ok
        grounded += g
        if not (ok and g):
            failures.append({"question": item["question"], "correct": bool(ok), "grounded": bool(g),
                             "escalated": a.escalated, "sources": a.sources})
    n = len(golden)
    return EvalResult(round(correct / n, 4), round(grounded / n, 4), n, failures)


def quality_gate(candidate: EvalResult, baseline: EvalResult | None, cfg) -> tuple[bool, list[str]]:
    reasons = []
    if candidate.accuracy < cfg.min_accuracy:
        reasons.append(f"accuracy {candidate.accuracy:.2%} below minimum {cfg.min_accuracy:.2%}")
    if candidate.grounding < cfg.min_grounding:
        reasons.append(f"grounding {candidate.grounding:.2%} below minimum {cfg.min_grounding:.2%}")
    if baseline is not None:
        if candidate.accuracy < baseline.accuracy - cfg.max_regression - 1e-9:
            reasons.append(f"accuracy regressed {baseline.accuracy:.2%} -> {candidate.accuracy:.2%}")
        if candidate.grounding < baseline.grounding - cfg.max_regression - 1e-9:
            reasons.append(f"grounding regressed {baseline.grounding:.2%} -> {candidate.grounding:.2%}")
    return (not reasons), reasons
