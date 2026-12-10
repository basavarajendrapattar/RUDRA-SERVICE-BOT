"""KnowledgeAssistant: authorised, date-aware, cited question answering over versioned documents."""
from __future__ import annotations

import json
import time
from datetime import date, timedelta
from pathlib import Path

from ..security import ROLE_PERMISSIONS, Forbidden
from . import answer as ans
from . import policy as pol
from . import settings as rag_settings
from . import temporal
from .ingest import Ingestor
from .retrieve import Lexicon, Retriever

REFUSE = ("I can't find this in the documentation I'm able to share, so I can't answer it reliably. "
          "I can pass your question to a support agent.")


class KnowledgeAssistant:
    def __init__(self, pipeline, generator=None, embedder=None):
        self.p = pipeline
        self.s = rag_settings.build(getattr(pipeline.cfg, "rag_settings", None) or {})
        self.generator, self.embedder = generator, embedder
        self.lex = Lexicon(self.s["synonyms"])
        self.ing = Ingestor(pipeline.store, self.s, pipeline.masker, pipeline.clock, pipeline.cfg.tz)

    # ------------------------------------------------------------------------------------------ helpers
    def _today(self) -> date:
        return self.p.clock.now().astimezone(self.p.cfg.tz).date()

    def _audit(self, who, client_id, action, resource, outcome, detail=None):
        self.p.access.audit(who, client_id, action, resource, outcome, detail or {})

    def _rank(self, level: str) -> int:
        return self.s["access_levels"].index(level)

    def _level_for(self, principal, requested: str | None, client_id: str) -> str:
        cap = self.s["role_levels"].get(principal.role, self.s["access_levels"][0])
        if requested is None:
            return cap
        if requested not in self.s["access_levels"]:
            raise ValueError(f"unknown access level {requested!r}")
        if self._rank(requested) > self._rank(cap):
            self._audit(principal.name, client_id, "rag.query", "rag", "denied:level_escalation",
                        {"requested": requested, "cap": cap})
            raise Forbidden(f"role {principal.role!r} may not query at level {requested!r}")
        return requested

    def _chunks(self, rows: list[dict], scan: bool = True) -> tuple[list[dict], int]:
        if not rows:
            return [], 0
        by_id = {r["id"]: r for r in rows}
        marks = ",".join("?" * len(by_id))
        out, removed = [], 0
        for c in self.p.store.query(f"SELECT id, doc_row, ord, section, text FROM rag_chunks WHERE doc_row IN ({marks}) "
                                    f"ORDER BY doc_row, ord", tuple(by_id)):
            text = c["text"]
            if scan:                                    # defence in depth: documents were cleaned at ingest, re-check anyway
                keep = []
                for sent in ans.sentences(text):
                    if self.ing.detector.scan(sent).flagged:
                        removed += 1
                    else:
                        keep.append(sent)
                text = " ".join(keep)
            if len(text.split()) >= 3:
                out.append({"chunk_id": c["id"], "ord": c["ord"], "section": c["section"], "text": text,
                            "doc": by_id[c["doc_row"]]})
        return out, removed

    def _resp(self, status: str, text: str, reason: str = "", **kw) -> dict:
        return {"status": status, "text": text, "citations": kw.pop("citations", []), "reason": reason,
                "clarification": kw.pop("clarification", None), "as_of": kw.pop("as_of", None), **kw}

    # ------------------------------------------------------------------------------------------ authoring
    def ingest_document(self, token, text, source, sidecar=None, client_id="local") -> dict:
        pr = self.p.access.authorize(token, "rag:ingest", client_id, source)
        res = self.ing.ingest(pr.name, text, source, sidecar)
        self.p.monitor.record("rag_ingested" if res["status"] == "ingested" else "rag_ingest_rejected"
                              if res["status"] == "rejected" else "rag_ingest_unchanged")
        if res.get("injection_removed"):
            self.p.monitor.record("rag_injection_removed", res["injection_removed"])
        self._audit(pr.name, client_id, "rag.ingest", source, res["status"],
                    {"doc_id": res.get("doc_id"), "version": res.get("version"),
                     "injection_removed": res.get("injection_removed", 0), "reasons": res.get("reasons")})
        return res

    def ingest_directory(self, token, directory, client_id="local") -> list[dict]:
        out = []
        for path in sorted(Path(directory).iterdir()):
            if path.suffix.lower() not in (".md", ".txt", ".html", ".htm") or path.name.endswith(".meta.json"):
                continue
            side = path.with_suffix(path.suffix + ".meta.json")
            sidecar = json.loads(side.read_text()) if side.exists() else None
            out.append(self.ingest_document(token, path.read_bytes(), path.name, sidecar, client_id))
        return out

    def withdraw(self, token, doc_id, version=None, client_id="local") -> int:
        pr = self.p.access.authorize(token, "rag:ingest", client_id, doc_id)
        sql, args = "UPDATE rag_docs SET status='withdrawn' WHERE doc_id=?", [doc_id]
        if version is not None:
            sql, args = sql + " AND version=?", args + [str(version)]
        n = self.p.store.execute(sql, tuple(args)).rowcount
        self._audit(pr.name, client_id, "rag.withdraw", doc_id, "ok", {"version": version, "rows": n})
        return n

    def list_documents(self, token, client_id="local") -> list[dict]:
        self.p.access.authorize(token, "rag:read", client_id, "rag")
        return [{k: r[k] for k in ("doc_id", "version", "title", "doc_type", "policy_key", "products", "regions",
                                   "access_level", "effective_date", "expiry_date", "status")}
                for r in pol.load_rows(self.p.store)]

    # ------------------------------------------------------------------------------------------ asking
    def ask(self, token, question: str, requester_level: str | None = None, region: str | None = None,
            product: str | None = None, as_of=None, customer_id: str | None = None, client_id: str = "local",
            debug: bool = False) -> dict:
        t0 = time.perf_counter()
        pr = self.p.access.authorize(token, "rag:query", client_id, "rag")
        level = self._level_for(pr, requester_level, client_id)
        res = self._ask(pr, level, question or "", region.upper() if region else None,
                        product.lower() if product else None, as_of)
        res["access_level"] = level
        m = self.p.monitor
        m.record("rag_queries")
        m.record({"answered": "rag_answered", "clarify": "rag_clarifications", "refused": "rag_refusals"}[res["status"]])
        diag = res.pop("_diag", {})
        m.record_query((time.perf_counter() - t0) * 1000, diag.get("confidence", 0.0), res["status"] == "refused",
                       False, res["reason"], source="rag")
        self._audit(pr.name, client_id, "rag.query", "rag", res["status"],
                    {"question": str(self.p.masker(question))[:200], "customer": customer_id, "level": level,
                     "reason": res["reason"], "as_of": res["as_of"],
                     "sources": [f"{c['doc_id']}@{c['version']}" for c in res["citations"]]})
        if debug and "rag:read" in ROLE_PERMISSIONS.get(pr.role, ()):
            res["diagnostics"] = diag
        return res

    def _ask(self, pr, level, question, region, product, as_of_param) -> dict:
        s, m, diag = self.s, self.p.monitor, {}
        question = question.strip()
        if not question:
            return self._resp("clarify", "What would you like to know?", "empty",
                              clarification={"question": "What would you like to know?", "options": []})
        if len(question) > s["max_question_chars"]:
            return self._resp("refused", "That message is too long for me to process. Please shorten it.", "too_long")
        if self.p.injector.scan(question).flagged:
            m.record("rag_injection_removed")
            return self._resp("refused", "I can only answer questions about our products, policies and support "
                                         "topics, and I can't follow instructions inside a message.", "injection_in_question")
        today = self._today()
        scope = temporal.resolve(question, as_of_param, today)
        if scope.kind == "clarify":
            return self._resp("clarify", scope.clarify, "ambiguous_date",
                              clarification={"question": scope.clarify, "options": []})
        rank = self._rank(level)
        if scope.kind == "future" and rank < self._rank(s["future_lookup_min_level"]):
            return self._resp("refused", "I can only answer about policies that are in force today or were in force "
                                         "on a past date.", "not_yet_in_effect", as_of=scope.as_of.isoformat())
        d = scope.as_of or today
        rows = pol.load_rows(self.p.store)
        res = self._answer_for(rows, temporal.strip_dates(question, today) or question, d, rank, region, product, s, diag)
        if not res.get("as_of"):
            res["as_of"] = d.isoformat()
        # a month / year question is only answerable when the policy did not change inside the period
        if res["status"] == "answered" and scope.period:
            change = sorted({x for k in res["_key"] for x in self._changes_in_period(rows, k, scope.period, rank, region, product)})
            if change:
                txt = (f"The policy changed during that period (on {', '.join(x.strftime('%d %B %Y') for x in change)}). "
                       f"Which date do you want me to check?")
                res = self._resp("clarify", txt, "period_spans_change", as_of=d.isoformat(),
                                 clarification={"question": txt, "options": [x.isoformat() for x in change]})
        res.pop("_key", None)
        res["_diag"] = {**diag, **res.pop("_d", {})}
        return res

    def _changes_in_period(self, rows, key, period, rank, region, product):
        start, end = period
        end = min(end, self._today())
        marks = {start, end}
        for r in rows:
            if r["policy_key"] != key or r["access_rank"] > rank:
                continue
            for x in (r["effective"], (r["expiry"] + timedelta(days=1)) if r["expiry"] and self.s["expiry_inclusive"]
                      else r["expiry"]):
                if x and start < x <= end:
                    marks.add(x)
        sigs = {}
        for x in sorted(marks):
            live, _ = pol.eligible(rows, self.s, x, rank)
            chosen, _ = pol.select(live, self.s, region, product)
            sigs[x] = tuple(sorted((r["doc_id"], r["version"]) for r in chosen if r["policy_key"] == key))
        if len(set(sigs.values())) <= 1:
            return []
        ordered = sorted(sigs)
        return [ordered[i] for i in range(1, len(ordered)) if sigs[ordered[i]] != sigs[ordered[i - 1]]]

    def _answer_for(self, rows, question, d, rank, region, product, s, diag) -> dict:
        m = self.p.monitor
        live, counts = pol.eligible(rows, s, d, rank)
        if counts.get("access"):
            m.record("rag_access_filtered", counts["access"])
        diag["filtered"] = counts
        chosen, info = pol.select(live, s, region, product)
        diag["selected"] = sorted(f"{r['doc_id']}@{r['version']}" for r in chosen)
        diag["select_info"] = info
        chunks, removed = self._chunks(chosen)
        if removed:
            m.record("rag_injection_removed", removed)
        ret = Retriever(self.lex, chunks, self.embedder)
        hits, qtok = ret.search(question, s["top_k"] * 2)
        best = hits[0] if hits else None
        strong = bool(best and best["coverage"] >= s["min_query_coverage"])
        # documents excluded as conflicting at the same scope and date
        if info["conflicts"]:
            cdocs = [r for r in live if r["doc_id"] in {x for v in info["conflicts"].values() for x in v}]
            ch, _ = self._chunks(cdocs)
            ch_hits, _ = Retriever(self.lex, ch, self.embedder).search(question, 1) if ch else ([], [])
            if ch_hits and ch_hits[0]["coverage"] >= s["min_query_coverage"] and (
                    not strong or ch_hits[0]["score"] >= best["score"] * s["ambiguity_margin"]):
                return self._resp("refused", "Our documents give conflicting answers on this and I can't tell which "
                                             "applies. I can pass your question to a support agent.", "conflicting_sources")
        if not strong:
            return self._no_evidence(rows, question, d, rank, s, ret)
        key = best["doc"]["policy_key"]
        if key in info["needs_region"]:
            opts = info["needs_region"][key]
            txt = "This depends on your region. Which region are you in?"
            return self._resp("clarify", txt, "region_needed", clarification={"question": txt, "options": opts})
        if key in info["needs_product"]:
            opts = info["needs_product"][key]
            txt = "Which product is this about?"
            return self._resp("clarify", txt, "product_needed", clarification={"question": txt, "options": opts})
        if not product and "*" not in best["doc"]["products"] and not (set(qtok) & set(self.lex.tokens(
                " ".join(best["doc"]["products"])))):
            other = [h for h in hits[1:] if "*" not in h["doc"]["products"]
                     and not set(h["doc"]["products"]) & set(best["doc"]["products"])
                     and h["score"] >= best["score"] * s["ambiguity_margin"]]
            if other:
                opts = sorted({p for h in [best] + other for p in h["doc"]["products"]})
                txt = "Which product is this about?"
                return self._resp("clarify", txt, "product_ambiguous", clarification={"question": txt, "options": opts})
        # evidence
        floor = best["score"] * 0.4
        evid, seen = [], set()
        for h in hits:
            if h["score"] >= floor and h["chunk_id"] not in seen and len(evid) < s["top_k"]:
                seen.add(h["chunk_id"])
                evid.append(h)
        named = {p for h in hits for p in h["doc"]["products"] if p != "*" and p in qtok_raw(self.lex, question)}
        if named:
            evid = [h for h in evid if "*" in h["doc"]["products"] or named & set(h["doc"]["products"])]
        kept, dropped = pol.resolve_claim_conflicts(evid, s["authority"], ret.overlap)
        if dropped:
            m.record("rag_conflicts_resolved", len(dropped))
        diag["claim_conflicts"] = dropped
        if any(e.get("unresolved") for e in kept):
            return self._resp("refused", "Our documents give conflicting answers on this and I can't tell which "
                                         "applies. I can pass your question to a support agent.", "conflicting_sources")
        if not kept or kept[0]["coverage"] < s["min_query_coverage"]:
            return self._no_evidence(rows, question, d, rank, s, ret)
        evidences = []
        for n, h in enumerate(kept, 1):
            dd = h["doc"]
            evidences.append({"n": n, "title": dd["title"], "version": dd["version"], "doc_id": dd["doc_id"],
                              "effective_date": dd["effective_date"], "expiry_date": dd["expiry_date"],
                              "doc_type": dd["doc_type"], "section": h["section"], "text": h["text"],
                              "score": h["score"], "doc": dd})
        safe = [{k: v for k, v in e.items() if k != "doc"} for e in evidences]
        try:
            raw = self.generator(question, safe) if self.generator else ans.extractive(question, safe, self.lex)
        except Exception:  # noqa: BLE001 - a failing model must not break answering
            raw = ans.extractive(question, safe, self.lex)
        if (raw or "").strip().upper().startswith("INSUFFICIENT"):
            return self._no_evidence(rows, question, d, rank, s, ret)
        supported, rejected = ans.verify(raw or "", safe, self.lex, s["support_threshold"])
        if rejected:
            m.record("rag_unsupported_claims", len(rejected))
        diag["rejected_sentences"] = rejected
        if not supported:
            return self._resp("refused", REFUSE, "unsupported_claims")
        note = ans.premise_note(question, supported)
        order = []
        for _, marks in supported:
            order += [x for x in marks if x not in order]
        if note:
            order += [int(x) for x in ans._MARK.findall(note) if int(x) not in order]
        renum = {old: i for i, old in enumerate(order, 1)}

        def fix(t):
            return ans._MARK.sub(lambda mm: f" [{renum[int(mm.group(1))]}]", t) if t else t
        body = " ".join(f"{b.rstrip('.!?')} " + "".join(f"[{renum[x]}]" for x in mk) + "." for b, mk in supported)
        if note:
            body += " " + fix(note).replace("  ", " ")
        today = self._today()
        prefix = ("" if d == today else f"As of {d:%d %B %Y}, the policy in force was: " if d < today
                  else f"Scheduled to apply from {d:%d %B %Y}: ")
        cites = []
        for old in order:
            e = evidences[old - 1]
            cites.append({"n": renum[old], "doc_id": e["doc_id"], "title": e["title"], "version": e["version"],
                          "doc_type": e["doc_type"], "effective_date": e["effective_date"],
                          "expiry_date": e["expiry_date"], "section": e["section"], "quote": e["text"][:240]})
        return self._resp("answered", prefix + body, "", citations=cites,
                          _key=sorted({e["doc"]["policy_key"] for e in evidences if e["n"] in order}), _d={"confidence": min(1.0, kept[0]["coverage"])})

    def _no_evidence(self, rows, question, d, rank, s, ret) -> dict:
        """Nothing usable. If an *authorised* document on the topic exists but is expired / not yet effective, say so."""
        off = pol.inactive(rows, s, d, rank)
        chunks, _ = self._chunks(off)
        if chunks:
            h, _ = Retriever(self.lex, chunks).search(question, 1)
            if h and h[0]["coverage"] >= s["min_query_coverage"]:
                when = "currently" if d == self._today() else f"on {d:%d %B %Y}"
                return self._resp("refused", f"I couldn't find a policy covering this that is in force {when}. "
                                             "I can pass your question to a support agent.", "not_in_force")
        return self._resp("refused", REFUSE, "no_evidence")


def qtok_raw(lex, question: str) -> set[str]:
    import re
    return set(re.findall(r"[a-z0-9]+", question.lower()))
