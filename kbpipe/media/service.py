"""MediaService: submit -> validate -> OCR -> extract -> compare -> clarify/answer, with a 30 s foreground
deadline, a persistent background queue with retries and customer notification, retention enforcement and
masked logging. All persisted data is masked: raw OCR text is never stored or logged."""
from __future__ import annotations

import hashlib
import json
import re
import threading
import time
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Callable

from ..security import AuthError, OCRInjectionDetector, RateLimited
from ..timeutil import ts
from .compare import EvidenceDoc, compare, fmt
from .errors import Cancelled, ExpiredUpload, MediaUnavailable, ProcessingTimeout, UnsafeFile
from .extract import (EVIDENCE_NEEDED, Extractor, Field, classify_intent, lines_from_page, lines_from_text)
from .filesafety import clamd_scanner, validate_upload
from .logsafe import get_logger
from . import ocr as ocrmod
from . import quality as qmod

log = get_logger("kbpipe.media")

_CUSTOMER_RE = re.compile(r"[A-Za-z0-9_.:@-]{1,64}")
SECURITY_CODES = {"malware_signature", "malware_detected", "executable_content", "active_markup",
                  "pdf_active_content", "embedded_payload", "visible_instructions", "hidden_instructions",
                  "metadata_instructions", "qr_instructions", "message_instructions", "type_mismatch"}
_REJECT_TEXT = {
    "visible_instructions": "it contains text that tries to give instructions to the assistant",
    "hidden_instructions": "it contains hidden text that tries to give instructions to the assistant",
    "metadata_instructions": "its metadata contains instructions aimed at the assistant",
    "qr_instructions": "its QR code contains instructions aimed at the assistant",
    "malware_signature": "it was blocked by the malware scanner",
    "malware_detected": "it was blocked by the malware scanner",
    "pdf_active_content": "PDFs with scripts or embedded files are not accepted",
    "executable_content": "executable files are not accepted",
}
_PAYMENT_KEYS = {"CARD", "CVV", "EXPIRY", "ACCOUNT", "UPI"}


@dataclass
class UploadedFile:
    data: bytes
    filename: str | None = None
    content_type: str | None = None


class _Ctx:
    """Cooperative cancellation + deadline, checked between OCR stages."""

    def __init__(self, cancel: threading.Event, deadline: float | None):
        self.cancel, self.deadline = cancel, deadline

    def check(self) -> None:
        if self.cancel.is_set():
            raise Cancelled("abandoned after the foreground deadline")
        if self.deadline is not None and time.monotonic() > self.deadline:
            raise ProcessingTimeout("background processing timed out")


class MediaService:
    def __init__(self, pipeline, engine=None, scanner: Callable[[bytes], str | None] | None = None,
                 vision: Callable | None = None):
        self.p = pipeline
        self.cfg, self.store, self.clock = pipeline.cfg, pipeline.store, pipeline.clock
        self.masker, self.injector = pipeline.masker, pipeline.injector
        self.access, self.monitor, self.alerts = pipeline.access, pipeline.monitor, pipeline.alerts
        self.vault = pipeline.vault
        self.engine = engine or ocrmod.TesseractEngine(self.cfg.ocr_languages, self.cfg.tesseract_timeout_seconds)
        self.scanner = scanner or (clamd_scanner(self.cfg.clamd_host) if self.cfg.clamd_host else None)
        self.vision = vision                      # optional product-image classifier: (PIL image) -> [(label, conf)]
        self.extractor = Extractor(self.cfg)
        self.img_injector = OCRInjectionDetector()   # OCR-tolerant: text recovered from images is noisy
        self.notifiers: list[Callable[[dict], None]] = []
        self._slots = threading.BoundedSemaphore(max(1, self.cfg.max_concurrent_processing))
        self._threads: list[threading.Thread] = []
        self._tlock = threading.Lock()
        self.faults: dict[str, Exception] = {}    # chaos hooks: "process" raises inside a job

    # ============================================================================ public API
    def submit(self, token: str, customer_id: str, message: str = "", files: list[UploadedFile] | None = None,
               case_id: str | None = None, client_id: str = "unknown") -> dict:
        t0 = time.perf_counter()
        principal = self.access.authorize(token, "media:submit", client_id, "media")
        if not isinstance(customer_id, str) or not _CUSTOMER_RE.fullmatch(customer_id):
            raise ValueError("customer_id must be 1-64 chars of [A-Za-z0-9_.:@-]")
        files = list(files or [])
        self.monitor.record("media_requests")
        self._rate_limit(customer_id, client_id)
        message = (message or "")[:4000]

        case = self._case_for(customer_id, case_id)
        if case["status"] == "escalated":
            return self._result(case, "escalated", "This case has been passed to a human agent, who will "
                                                   "continue from the summary already prepared.")
        if len(files) > self.cfg.max_files_per_request:
            return self._result(case, "rejected", f"You can send up to {self.cfg.max_files_per_request} files "
                                                  f"at a time. Please resend fewer files.", code="too_many_files")
        if self.injector.scan(message).flagged:
            self._security_event(customer_id, client_id, principal.name, case["case_id"], "message_instructions", None)
            return self._result(case, "rejected", "I can't act on that message. If you need help with an order, "
                                                  "please describe the issue and attach your invoice or "
                                                  "screenshot.", code="message_instructions")

        self._record_submission(customer_id)
        self._merge_claims(case, message)
        case = self._case_row(case["case_id"])

        # ---- validate + store each file; unsafe files are rejected before they touch disk --------------
        accepted: list[str] = []
        results: list[dict] = []
        for k, f in enumerate(files, start=1):
            try:
                safe = validate_upload(f.data, self.cfg, f.filename, f.content_type, self.scanner)
                if self.img_injector.scan(safe.metadata_text).flagged:   # EXIF/PNG/PDF metadata is stripped
                    raise UnsafeFile("metadata_instructions", "its metadata contains instructions")  # from the stored copy
                uid = self.vault.put(case["case_id"], customer_id, safe.media_type, safe.data, safe.sha256)
                accepted.append(uid)
            except UnsafeFile as exc:
                sha = hashlib.sha256(bytes(f.data) if isinstance(f.data, (bytes, bytearray)) else b"").hexdigest()
                results.append({"upload_id": f"rejected-{k}", "status": "rejected", "reason": exc.code,
                                "label": f"your upload #{k}", "text": exc.reason})
                if exc.code in SECURITY_CODES:
                    self._security_event(customer_id, client_id, principal.name, case["case_id"], exc.code, sha)
                else:
                    self.monitor.record("media_rejected", reason=exc.code)
            except MediaUnavailable as exc:
                return self._unavailable(case, str(exc))

        now = ts(self.clock.now())
        cur = self.store.execute(
            "INSERT INTO media_jobs(case_id, customer_id, upload_ids, message, status, attempts, next_attempt_at, "
            "created_at, started_at) VALUES(?,?,?,?,?,?,?,?,?)",
            (case["case_id"], customer_id, json.dumps(accepted), self.masker(message), "processing", 1, now, now, now))
        job_id = cur.lastrowid
        for r in results:
            self._save_result(job_id, case["case_id"], r)

        if not accepted:                                   # nothing to OCR: decide immediately
            decision = self._complete(job_id, principal.name, client_id)
            self._observe(t0)
            return decision

        decision = self._run_foreground(job_id, principal.name, client_id)
        self._observe(t0)
        if decision is not None:
            return decision
        return self._queue(job_id, customer_id, case["case_id"], "taking longer than expected")

    def get_case(self, token: str, case_id: str, customer_id: str | None = None, client_id: str = "unknown") -> dict:
        """Customers (agent role) can only read their own cases; operators/auditors can read any."""
        p = self.access.authorize(token, "media:submit", client_id, f"case:{case_id}") \
            if customer_id else self.access.authorize(token, "media:read", client_id, f"case:{case_id}")
        row = self._case_row(case_id, required=False)
        if not row or (customer_id and row["customer_id"] != customer_id):
            self.access.audit(p.name, client_id, "media.read", f"case:{case_id}", "denied:not_owner")
            from ..security import Forbidden
            raise Forbidden("case not found")
        return {"case_id": row["case_id"], "status": row["status"], "rounds": row["rounds"], "intent": row["intent"],
                "summary": json.loads(row["summary_json"] or "{}"),
                "notifications": self.store.query(
                    "SELECT ts, kind, message FROM notifications WHERE case_id=? ORDER BY id", (case_id,))}

    def delete_case_files(self, token: str, customer_id: str, case_id: str, client_id: str = "unknown") -> int:
        p = self.access.authorize(token, "media:submit", client_id, f"case:{case_id}")
        row = self._case_row(case_id, required=False)
        if not row or row["customer_id"] != customer_id:
            from ..security import Forbidden
            raise Forbidden("case not found")
        n = self.vault.delete_case(case_id, "customer_request")
        self.access.audit(p.name, client_id, "media.delete", f"case:{case_id}", "ok", {"files": n})
        return n

    # ============================================================================ housekeeping tick
    def tick(self) -> None:
        """Called from Pipeline.tick(): enforce retention, then start due background jobs (non-blocking)."""
        purged = self.vault.purge_expired()
        if purged:
            self.monitor.record("media_purged", len(purged))
        self.dispatch()

    def dispatch(self) -> int:
        now = ts(self.clock.now())
        due = self.store.query("SELECT job_id FROM media_jobs WHERE status='queued' AND next_attempt_at<=? "
                               "ORDER BY job_id", (now,))
        started = 0
        for row in due:
            if not self._slots.acquire(blocking=False):
                break
            cur = self.store.execute("UPDATE media_jobs SET status='running', attempts=attempts+1, started_at=? "
                                     "WHERE job_id=? AND status='queued'", (now, row["job_id"]))
            if cur.rowcount == 0:
                self._slots.release()
                continue
            t = threading.Thread(target=self._bg_worker, args=(row["job_id"],), daemon=True,
                                 name=f"media-job-{row['job_id']}")
            with self._tlock:
                self._threads = [x for x in self._threads if x.is_alive()] + [t]
            t.start()
            started += 1
        return started

    def drain(self, timeout: float = 60.0) -> None:
        """Wait for in-flight background workers (used by tests and graceful shutdown)."""
        end = time.monotonic() + timeout
        while True:
            with self._tlock:
                alive = [t for t in self._threads if t.is_alive()]
            if not alive or time.monotonic() > end:
                return
            alive[0].join(0.05)

    # ============================================================================ foreground / background
    def _run_foreground(self, job_id: int, actor: str, client_id: str) -> dict | None:
        if not self._slots.acquire(blocking=False):        # saturated: queue instead of piling up threads
            return None
        cancel = threading.Event()
        holder: dict = {}

        def target():
            try:
                holder["decision"] = self._run_job(job_id, cancel, None, actor, client_id)
            except BaseException as exc:  # noqa: BLE001
                holder["error"] = exc
            finally:
                self._slots.release()

        t = threading.Thread(target=target, daemon=True, name=f"media-fg-{job_id}")
        t.start()
        t.join(self.cfg.sync_deadline_seconds)
        if t.is_alive():                                   # > deadline: abandon this attempt, queue the job
            cancel.set()
            return None
        if "error" in holder:
            self._on_failure(job_id, holder["error"])
            return None
        return holder.get("decision")

    def _queue(self, job_id: int, customer_id: str, case_id: str, why: str) -> dict:
        cur = self.store.execute(
            "UPDATE media_jobs SET status='queued', next_attempt_at=? WHERE job_id=? AND status='processing'",
            (ts(self.clock.now()), job_id))
        job = self.store.one("SELECT status FROM media_jobs WHERE job_id=?", (job_id,))
        if cur.rowcount == 0 and job and job["status"] == "done":
            return json.loads(self.store.one("SELECT result_json FROM media_jobs WHERE job_id=?", (job_id,))["result_json"])
        self.monitor.record("media_queued")
        msg = ("Thanks - I'm still processing your files. This is taking a little longer than usual, so I've "
               "moved it to the background. I'll message you here as soon as it's ready; there's nothing more "
               "you need to do.")
        self._notify(customer_id, case_id, "queued", msg)
        case = self._case_row(case_id)
        self._set_case(case_id, status="queued")
        return self._result(case, "queued", msg, job_id=job_id, queued=True, why=why)

    def _bg_worker(self, job_id: int) -> None:
        job = self.store.one("SELECT * FROM media_jobs WHERE job_id=?", (job_id,))
        try:
            deadline = time.monotonic() + self.cfg.background_timeout_seconds
            decision = self._run_job(job_id, threading.Event(), deadline, "system", "background")
            if decision is not None:
                self._notify(job["customer_id"], job["case_id"], "result", decision["reply"])
        except BaseException as exc:  # noqa: BLE001
            self._on_failure(job_id, exc)
        finally:
            self._slots.release()

    def _on_failure(self, job_id: int, exc: BaseException) -> None:
        """Failed processing is retried (1, 5, 15 min by default); after that the case goes to a human."""
        if isinstance(exc, Cancelled):
            return
        job = self.store.one("SELECT * FROM media_jobs WHERE job_id=?", (job_id,))
        if not job or job["status"] in ("done", "failed"):
            return
        err = self.masker(f"{type(exc).__name__}: {exc}")[:500]
        self.monitor.record("media_failures")
        delays = self.cfg.media_retry_delays_minutes
        attempts = job["attempts"]
        if attempts <= len(delays):
            nxt = self.clock.now() + timedelta(minutes=float(delays[attempts - 1]))
            self.store.execute("UPDATE media_jobs SET status='queued', next_attempt_at=?, error=? WHERE job_id=?",
                               (ts(nxt), err, job_id))
            self.alerts.fire("warning", "media_job_failed",
                             f"media job {job_id} attempt {attempts} failed ({err}); retry in {delays[attempts - 1]} min")
            if attempts == 1:
                self._notify(job["customer_id"], job["case_id"], "delayed",
                             "I ran into a temporary problem processing your files. I'll retry automatically "
                             "and message you with the outcome.")
            self._set_case(job["case_id"], status="queued")
        else:
            self.store.execute("UPDATE media_jobs SET status='failed', finished_at=?, error=?, message=NULL "
                               "WHERE job_id=?", (ts(self.clock.now()), err, job_id))
            self.alerts.fire("critical", "media_job_failed_permanently", f"media job {job_id} failed: {err}")
            self.monitor.record("media_escalations")
            self._set_case(job["case_id"], status="escalated")
            self._notify(job["customer_id"], job["case_id"], "escalated",
                         "I wasn't able to process your files automatically, so I've passed your case to a human "
                         "agent who will follow up. You don't need to resend anything.")

    # ============================================================================ job execution
    def _run_job(self, job_id: int, cancel: threading.Event, deadline: float | None, actor: str,
                 client_id: str) -> dict | None:
        ctx = _Ctx(cancel, deadline)
        job = self.store.one("SELECT * FROM media_jobs WHERE job_id=?", (job_id,))
        if "process" in self.faults:
            raise self.faults["process"]
        for uid in json.loads(job["upload_ids"]):
            ctx.check()
            res = self._process_upload(job, uid, ctx)
            ctx.check()
            self._save_result(job_id, job["case_id"], res)
            if res["status"] == "rejected" and res["reason"] in SECURITY_CODES:
                self._security_event(job["customer_id"], client_id, actor, job["case_id"], res["reason"],
                                     res.pop("sha256", None))
        ctx.check()
        return self._complete(job_id, actor, client_id, ctx)

    def _process_upload(self, job: dict, upload_id: str, ctx: _Ctx) -> dict:
        label = self._labels(job["case_id"]).get(upload_id, "your file")
        base = {"upload_id": upload_id, "label": label}
        try:
            data = self.vault.read(upload_id)
        except ExpiredUpload:
            return {**base, "status": "expired", "reason": "file_expired",
                    "text": "it was deleted after our retention period"}
        try:
            safe = validate_upload(data, self.cfg, scanner=self.scanner)   # defence in depth on the stored bytes
        except UnsafeFile as exc:
            return self._reject(base, upload_id, exc.code, exc.reason)

        pages_img, layers = self._load_pages(safe, upload_id, ctx)
        if not pages_img:
            raise RuntimeError("document could not be rendered")

        all_fields: list[Field] = []
        qualities, sens = [], {}
        pending_flag: tuple[str, str] | None = None
        meta_flag = self.img_injector.scan(safe.metadata_text).flagged
        for i, img in enumerate(pages_img):
            ctx.check()
            main = self.engine.read(img, "main")
            ctx.check()
            sparse = self.engine.read(img, "sparse")
            ctx.check()
            faint = self.engine.read(img, "faint")
            qr = self.engine.read_qr(img)
            layer = layers[i] if i < len(layers) else ""

            # --- instructions aimed at the assistant: visible, hidden, QR, text layer, metadata ---
            det = self.img_injector
            if det.scan(main.text).flagged:
                pending_flag = pending_flag or ("visible_instructions", "")
            for hidden in (sparse.text, faint.text, layer):
                if hidden and det.scan(hidden).flagged:
                    pending_flag = pending_flag or ("hidden_instructions", "")
            if any(det.scan(q).flagged for q in qr):
                pending_flag = pending_flag or ("qr_instructions", "")
            if meta_flag:
                pending_flag = pending_flag or ("metadata_instructions", "")
            if pending_flag:
                return self._reject(base, upload_id, pending_flag[0], _REJECT_TEXT[pending_flag[0]], sha=safe.sha256)

            # --- facts come from what is VISIBLE. An embedded PDF text layer can only raise confidence in a
            #     value that OCR also saw; text that exists only in the layer (white-on-white) is ignored,
            #     so hidden text can never plant an order ID or amount. ---
            lines = lines_from_page(main)
            q = qmod.assess(img, main, self.cfg)
            qualities.append(q)
            page_fields = self.extractor.extract(lines, "ocr")
            if layer.strip():
                layer_lines = lines_from_text("\n".join(re.sub(r"\s+", " ", l).strip() for l in layer.splitlines()))
                agreed = {(f.kind, f.value) for f in self.extractor.extract(layer_lines, "text_layer")}
                for f in page_fields:
                    if (f.kind, f.value) in agreed:
                        f.confidence, f.source = 1.0, "text_layer"
            all_fields += page_fields
            if self.vision is not None and q.kind == "photo":
                for lab, conf in (self.vision(img) or [])[:3]:
                    all_fields.append(Field("product", str(lab).lower(), str(lab), float(conf), "vision"))
            text_for_sensitive = "\n".join(l.text for l in lines) + "\n" + layer
            for k, v in self.masker.mask(text_for_sensitive)[1].items():
                sens[k] = sens.get(k, 0) + v
            self.monitor.record("media_ocr_confidence", main.mean_conf)

        quality = qmod.merge(qualities)
        fields, seen = [], set()
        for f in all_fields:
            key = (f.kind, f.value)
            if key not in seen:
                seen.add(key)
                fields.append(f)
        warnings = list(safe.warnings)
        if _PAYMENT_KEYS & set(sens):
            warnings.append("payment_data_present")
        return {**base, "status": "low_quality" if quality.low else "ok", "reason": ",".join(quality.reasons),
                "quality": quality.to_dict(), "fields": [f.to_dict() for f in fields], "warnings": warnings,
                "sensitive": sens}

    # --------------------------------------------------------------------- page loading + layer checks
    def _load_pages(self, safe, upload_id: str, ctx: _Ctx):
        from PIL import Image
        import io
        if safe.media_type != "pdf":
            return [Image.open(io.BytesIO(safe.data)).convert("RGB")], [""]
        layers = ocrmod.pdf_text_layer(safe.data, safe.pages)
        ctx.check()
        with ocrmod.make_workdir(self.vault.work_root) as wd:
            images = ocrmod.render_pdf(safe.data, safe.pages, Path(wd))
        return images, layers

    @staticmethod
    def _tokens(text: str) -> set[str]:
        return {t for t in re.findall(r"[a-z0-9]{4,}", text.lower())}

    def _layer_consistent(self, layer: str, main, sparse) -> bool:
        lt = self._tokens(layer)
        if not lt:
            return False
        seen = self._tokens(main.text) | self._tokens(sparse.text)
        return len(lt - seen) / len(lt) <= 0.3

    def _layer_visible(self, layer: str, main, sparse) -> bool:
        return self._layer_consistent(layer, main, sparse)

    # --------------------------------------------------------------------- reject / security
    def _reject(self, base: dict, upload_id: str, code: str, reason: str, sha: str | None = None) -> dict:
        self.vault.delete(upload_id, f"rejected:{code}")          # unsafe content is not retained
        return {**base, "status": "rejected", "reason": code, "text": _REJECT_TEXT.get(code, reason),
                "sha256": sha}

    def _security_event(self, customer_id: str, client_id: str, actor: str, case_id: str, code: str,
                        sha256: str | None) -> None:
        self.monitor.record("media_rejected", reason=code)
        self.monitor.record("injection_blocked" if "instructions" in code else "media_rejected", reason=code)
        self.store.execute("INSERT INTO media_strikes(customer_id, ts, reason) VALUES(?,?,?)",
                           (customer_id, ts(self.clock.now()), code))
        self.access.audit(actor, client_id, "media.unsafe_upload", f"case:{case_id}", f"rejected:{code}",
                          {"customer": customer_id, "sha256_prefix": (sha256 or "")[:12]})
        self.alerts.fire("warning", "media_unsafe_upload", f"unsafe upload rejected ({code}) for case {case_id}")

    # ============================================================================ decision
    def _complete(self, job_id: int, actor: str, client_id: str, ctx: _Ctx | None = None) -> dict | None:
        job = self.store.one("SELECT * FROM media_jobs WHERE job_id=?", (job_id,))
        decision = self._decide(job, actor, client_id)
        cur = self.store.execute(
            "UPDATE media_jobs SET status='done', finished_at=?, result_json=?, message=NULL "
            "WHERE job_id=? AND status IN ('processing','running')",
            (ts(self.clock.now()), json.dumps(decision), job_id))
        return decision if cur.rowcount else None

    def _decide(self, job: dict, actor: str, client_id: str) -> dict:
        case = self._case_row(job["case_id"])
        claims = {k: [Field.from_dict(d) for d in v] for k, v in json.loads(case["claims_json"] or "{}").items()}
        intent = case["intent"] or "other"
        this_job = self.store.query("SELECT * FROM media_results WHERE job_id=?", (job["job_id"],))
        reports = [{"label": r_label(r, self), "status": r["status"], "reason": r["reason"],
                    "text": r_text(r)} for r in this_job if r["status"] in ("rejected", "expired")]
        docs = self._docs_for_case(case["case_id"], job["job_id"])

        cmp = compare(claims, docs, intent, self.cfg)
        notes: list[str] = []
        for r in this_job:
            if "payment_data_present" in (json.loads(r["warnings_json"] or "[]")):
                notes.append("For your security, please don't send full card numbers, CVV or account numbers - "
                             "I've ignored them and they won't be kept in my logs.")
                break
        clar = list(cmp.clarifications)
        for r in reports:
            if r["status"] == "expired":
                clar.append(_Clar("file_expired", f"{r['label'].capitalize()} was deleted after our retention "
                                                  f"period. Please upload it again."))
        rejected_only = reports and not docs and not claims and not job["message"]

        status, kb = "verified", None
        if clar:
            status = "needs_clarification"
            rounds = case["rounds"] + 1
            self._set_case(case["case_id"], rounds=rounds)
            self.monitor.record("media_clarifications")
            if rounds > self.cfg.max_clarification_rounds:
                status = "escalated"
                self.monitor.record("media_escalations")
        elif rejected_only or (reports and not docs and not any(claims.values())):
            status = "rejected"
        else:
            msg = job["message"] or ""
            question = msg
            ev_codes = cmp.evidence_only.get("error_code") or []
            if msg and ev_codes and not claims.get("error_code"):
                question = f"{msg} error {ev_codes[0]}"
            if question.strip():
                kb = self.p.answer_question(question, actor, client_id)
                kb = {k: kb[k] for k in ("text", "sources", "confidence", "escalated", "reason") if k in kb}
            if kb and kb["escalated"]:
                status = "answered_handoff"

        reply = self._compose(status, cmp, clar, reports, kb, notes)
        summary = {"intent": intent, "comparison": cmp.to_dict(),
                   "files": [{"label": d.label, "kind": d.kind, "low_quality": d.quality_low,
                              "reasons": d.quality_reasons} for d in docs],
                   "rejected": [{"label": r["label"], "reason": r["reason"]} for r in reports]}
        if status == "escalated":
            reply = ("I'm still not able to confirm the details, so I've passed your case to a human agent with a "
                     "summary of what we've established. You don't need to resend anything.")
        self._set_case(case["case_id"], status=status, summary_json=json.dumps(summary))
        case = self._case_row(case["case_id"])
        out = self._result(case, status, reply, clarifications=[c.to_dict() if hasattr(c, "to_dict") else
                                                                 {"code": c.code, "question": c.question}
                                                                 for c in clar],
                           evidence=cmp.to_dict(), files=summary["files"], rejected=summary["rejected"],
                           kb_answer=kb, job_id=job["job_id"])
        log.info("case %s job %s decided: %s (%d clarification(s), %d file(s) rejected)", case["case_id"],
                 job["job_id"], status, len(clar), len(reports))
        return out

    def _docs_for_case(self, case_id: str, current_job: int) -> list[EvidenceDoc]:
        """Reliable files from earlier rounds + every file from the latest round. A low-quality file is
        superseded once the customer has sent a replacement."""
        rows = self.store.query(
            "SELECT r.*, j.job_id AS jid FROM media_results r JOIN media_jobs j ON j.job_id=r.job_id "
            "WHERE r.case_id=? AND r.status IN ('ok','low_quality') ORDER BY r.job_id, r.rowid", (case_id,))
        latest = max([r["job_id"] for r in rows], default=None)
        labels = self._labels(case_id)
        docs, per_upload = [], {}
        for r in rows:
            per_upload[r["upload_id"]] = r                 # latest result per upload wins
        for r in per_upload.values():
            if r["status"] == "low_quality" and r["job_id"] != latest:
                continue
            q = json.loads(r["quality_json"] or "{}")
            docs.append(EvidenceDoc(r["upload_id"], labels.get(r["upload_id"], "your file"), q.get("kind", "document"),
                                    r["status"] == "low_quality", q.get("reasons", []),
                                    [Field.from_dict(d) for d in json.loads(r["fields_json"] or "[]")]))
        return docs

    # ============================================================================ reply composition
    def _compose(self, status, cmp, clar, reports, kb, notes) -> str:
        parts: list[str] = []
        for r in reports:
            if r["status"] == "rejected":
                parts.append(f"I couldn't accept {r['label']}: {r['text']}.")
        if clar:
            parts.append("To move forward I need a little more from you:")
            parts += [f"{i}. {c.question}" for i, c in enumerate(clar, 1)]
        elif status == "rejected":
            parts.append("Please send a different file, or describe the issue and I'll help from there.")
        else:
            confirmed = []
            for kind, label in (("order_id", "order"), ("date", "date"), ("amount", "amount"),
                                ("error_code", "error code"), ("sku", "model")):
                for v in cmp.confirmed.get(kind, []):
                    confirmed.append(f"{label} {v}")
            seen = []
            for kind, label in (("order_id", "order"), ("date", "date"), ("amount", "total"),
                                ("error_code", "error code"), ("sku", "model code"), ("product", "item")):
                for v in cmp.evidence_only.get(kind, [])[:2]:
                    seen.append(f"{label} {v}")
            if confirmed:
                parts.append("I checked your files against your message and these details match: "
                             + ", ".join(confirmed) + ".")
            if seen:
                parts.append("I also read from your files: " + ", ".join(seen) + ".")
            if kb and not kb["escalated"]:
                parts.append(kb["text"])
            elif kb:
                parts.append("I couldn't find a confident answer in our help articles, so I'm connecting you with a "
                             "human agent and sharing the details above so you won't need to repeat them.")
            if not parts:
                parts.append("Thanks - your files have been received and checked.")
        parts += notes
        return "\n".join(parts)

    # ============================================================================ cases + claims
    def _case_for(self, customer_id: str, case_id: str | None) -> dict:
        if case_id:
            row = self._case_row(case_id, required=False)
            if not row or row["customer_id"] != customer_id:
                from ..security import Forbidden
                raise Forbidden("case not found")
            return row
        cid = "c_" + hashlib.sha256(f"{customer_id}{time.time_ns()}".encode()).hexdigest()[:14]
        now = ts(self.clock.now())
        self.store.execute("INSERT INTO media_cases(case_id, customer_id, created_at, updated_at, status, rounds, "
                           "claims_json, summary_json, intent) VALUES(?,?,?,?,?,0,'{}','{}','other')",
                           (cid, customer_id, now, now, "open"))
        return self._case_row(cid)

    def _case_row(self, case_id: str, required: bool = True) -> dict | None:
        row = self.store.one("SELECT * FROM media_cases WHERE case_id=?", (case_id,))
        if required and not row:
            raise KeyError(case_id)
        return row

    def _set_case(self, case_id: str, **fields) -> None:
        fields["updated_at"] = ts(self.clock.now())
        sets = ", ".join(f"{k}=?" for k in fields)
        self.store.execute(f"UPDATE media_cases SET {sets} WHERE case_id=?", (*fields.values(), case_id))

    def _merge_claims(self, case: dict, message: str) -> None:
        claims = json.loads(case["claims_json"] or "{}")
        new = self.extractor.extract(lines_from_text(message), "message", relaxed_amounts=True) if message else []
        by_kind: dict[str, list] = {}
        for f in new:
            if f.kind in ("order_id", "date", "amount", "error_code", "sku"):
                by_kind.setdefault(f.kind, []).append(f.to_dict())
        claims.update(by_kind)                  # a later message corrects an earlier claim of the same kind
        intent = case["intent"] or "other"
        found = classify_intent(message)
        if found != "other" and (intent == "other" or found != intent):
            intent = found
        self._set_case(case["case_id"], claims_json=json.dumps(claims), intent=intent)

    # ============================================================================ misc helpers
    def _labels(self, case_id: str) -> dict[str, str]:
        rows = self.store.query("SELECT upload_id FROM media_uploads WHERE case_id=? ORDER BY rowid", (case_id,))
        return {r["upload_id"]: f"file {i}" for i, r in enumerate(rows, 1)}

    def _save_result(self, job_id: int, case_id: str, r: dict) -> None:
        self.store.execute(
            "INSERT OR REPLACE INTO media_results(job_id, upload_id, case_id, status, reason, quality_json, "
            "fields_json, warnings_json, sensitive_json, created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (job_id, r["upload_id"], case_id, r["status"], r.get("reason", ""), json.dumps(r.get("quality") or {}),
             json.dumps(r.get("fields") or []), json.dumps(r.get("warnings") or []),
             json.dumps(r.get("sensitive") or {}), ts(self.clock.now())))
        if r["status"] == "rejected":                      # keep a human-readable reason for reply building
            self.store.execute("UPDATE media_results SET quality_json=? WHERE job_id=? AND upload_id=?",
                               (json.dumps({"text": r.get("text", ""), "label": r.get("label", "")}), job_id,
                                r["upload_id"]))

    def _result(self, case: dict, status: str, reply: str, **extra) -> dict:
        out = {"case_id": case["case_id"], "status": status, "reply": reply, "queued": False}
        out.update(extra)
        return out

    def _unavailable(self, case: dict, why: str) -> dict:
        self.monitor.record("media_failures")
        self.alerts.fire("critical", "media_unavailable", why[:200])
        return self._result(case, "escalated", "I can't analyse files right now, so I'm passing your request to a "
                                                "human agent. Please keep your files handy.", code="unavailable")

    def _notify(self, customer_id: str, case_id: str, kind: str, message: str) -> None:
        now = ts(self.clock.now())
        self.store.execute("INSERT INTO notifications(ts, customer_id, case_id, kind, message) VALUES(?,?,?,?,?)",
                           (now, customer_id, case_id, kind, message))
        note = {"ts": now, "customer_id": customer_id, "case_id": case_id, "kind": kind, "message": message}
        for sink in self.notifiers:
            try:
                sink(note)
            except Exception as exc:  # noqa: BLE001 - a broken notifier must not break processing
                log.error("notifier failed: %s", exc)

    def _rate_limit(self, customer_id: str, client_id: str) -> None:
        since = ts(self.clock.now() - timedelta(hours=1))
        strikes = self.store.one("SELECT COUNT(*) AS n FROM media_strikes WHERE customer_id=? AND ts>=?",
                                 (customer_id, since))["n"]
        if strikes >= self.cfg.security_strikes_limit:
            self.access.audit("system", client_id, "media.blocked", f"customer:{customer_id}", "denied:strikes")
            raise RateLimited("uploads are temporarily blocked for this customer after repeated unsafe files")
        n = self.store.one("SELECT COUNT(*) AS n FROM media_submissions WHERE customer_id=? AND ts>=?",
                           (customer_id, since))["n"]
        if n >= self.cfg.uploads_per_customer_per_hour:
            raise RateLimited("too many requests; please try again later")

    def _record_submission(self, customer_id: str) -> None:
        self.store.execute("INSERT INTO media_submissions(customer_id, ts) VALUES(?,?)",
                           (customer_id, ts(self.clock.now())))

    def _observe(self, t0: float) -> None:
        self.monitor.record("media_latency_ms", (time.perf_counter() - t0) * 1000)


@dataclass
class _Clar:
    code: str
    question: str

    def to_dict(self) -> dict:
        return {"code": self.code, "question": self.question, "kinds": [], "files": []}


def r_label(row: dict, svc: MediaService) -> str:
    q = json.loads(row["quality_json"] or "{}")
    return q.get("label") or svc._labels(row["case_id"]).get(row["upload_id"], "your file")


def r_text(row: dict) -> str:
    q = json.loads(row["quality_json"] or "{}")
    return q.get("text") or _REJECT_TEXT.get(row["reason"], "it could not be accepted")
