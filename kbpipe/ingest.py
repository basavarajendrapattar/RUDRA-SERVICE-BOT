"""Incremental ingestion: only new/modified files are processed; duplicates detected; invalid files quarantined."""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
from collections import Counter
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .textproc import ExtractionError, chunk_text, content_hash, extract_text, minhash, normalize, similarity
from .timeutil import ts

log = logging.getLogger("kbpipe.ingest")


class SourceUnavailableError(RuntimeError):
    """The document source cannot be read (outage, unmounted share, permissions)."""


class ValidationError(ValueError):
    pass


@dataclass
class IngestReport:
    new: list = field(default_factory=list)
    modified: list = field(default_factory=list)
    unchanged: int = 0
    deleted: list = field(default_factory=list)
    duplicates: list = field(default_factory=list)
    quarantined: list = field(default_factory=list)
    stale_kept: list = field(default_factory=list)     # modified into an invalid file; last good kept
    skipped_known_invalid: int = 0
    skipped_known_duplicate: int = 0
    masked: dict = field(default_factory=dict)

    @property
    def has_changes(self) -> bool:
        return bool(self.new or self.modified or self.deleted)

    def to_dict(self) -> dict:
        d = asdict(self)
        d["has_changes"] = self.has_changes
        return d


def _ignored(name: str) -> bool:
    return (name.startswith(".") or name.startswith("~$") or name in ("Thumbs.db", "desktop.ini")
            or name.endswith((".swp", ".tmp", ".part", ".crdownload", "~")))


class Ingestor:
    def __init__(self, cfg, store, masker, injector, clock):
        self.cfg, self.store, self.masker, self.injector, self.clock = cfg, store, masker, injector, clock
        self.qdir = cfg.state_path / "quarantine"

    # ---------------- source scanning ----------------
    def scan_source(self) -> list[tuple[str, Path]]:
        root = self.cfg.source_path
        try:
            if not root.is_dir():
                raise SourceUnavailableError(f"source directory unavailable: {root}")
            root_real = root.resolve()
            out = []
            for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
                dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
                for name in sorted(filenames):
                    if _ignored(name):
                        continue
                    p = Path(dirpath) / name
                    if p.is_symlink():
                        real = p.resolve()
                        if root_real not in real.parents:  # path-traversal via symlink
                            log.warning("skipping symlink escaping source: %s", p)
                            continue
                    out.append((p.relative_to(root).as_posix(), p))
            return out
        except SourceUnavailableError:
            raise
        except OSError as exc:
            raise SourceUnavailableError(f"cannot read source: {exc}") from exc

    # ---------------- validation ----------------
    def _validate(self, rel: str, raw: bytes) -> str:
        ext = Path(rel).suffix.lower()
        if ext not in self.cfg.allowed_extensions:
            raise ValidationError(f"extension '{ext or '(none)'}' not allowed")
        if len(raw) == 0:
            raise ValidationError("empty file")
        if len(raw) > self.cfg.max_file_bytes:
            raise ValidationError(f"file too large ({len(raw)} > {self.cfg.max_file_bytes} bytes)")
        if b"\x00" in raw[:8192]:
            raise ValidationError("binary content (NUL bytes)")
        try:
            text = extract_text(raw, ext)
        except ExtractionError as exc:
            raise ValidationError(str(exc)) from exc
        printable = sum(1 for c in text if c.isprintable() or c in "\n\r\t")
        if text and printable / len(text) < 0.95:
            raise ValidationError("too many non-printable characters")
        if len(normalize(text)) < self.cfg.min_chars:
            raise ValidationError(f"too little text (< {self.cfg.min_chars} chars)")
        inj = self.injector.scan(text)
        if inj.flagged:
            raise ValidationError(f"prompt-injection content detected ({', '.join(inj.matches)})")
        return text

    def _quarantine(self, rel: str, path: Path, sha: str, reason: str, report: IngestReport) -> None:
        self.qdir.mkdir(parents=True, exist_ok=True)
        safe = re.sub(r"[^A-Za-z0-9._-]", "_", rel)[-120:]
        dest = self.qdir / f"{sha[:12]}_{safe}"
        try:
            if self.cfg.quarantine_mode == "move":
                try:
                    shutil.move(str(path), dest)
                except OSError:          # read-only source: fall back to copy
                    shutil.copy2(path, dest)
            else:
                shutil.copy2(path, dest)
        except OSError as exc:
            log.error("could not store quarantined file %s: %s", rel, exc)
            dest = Path("")
        (self.qdir / f"{dest.name or sha[:12]}.reason.json").write_text(json.dumps(
            {"path": rel, "sha256": sha, "reason": reason, "ts": ts(self.clock.now())}, indent=2))
        self.store.execute("INSERT OR IGNORE INTO quarantine(path, sha256, reason, stored_path, ts) "
                           "VALUES(?,?,?,?,?)", (rel, sha, reason, str(dest), ts(self.clock.now())))
        report.quarantined.append({"path": rel, "reason": reason})
        log.warning("quarantined %s: %s", rel, reason)

    # ---------------- main ----------------
    def run(self, base_manifest: dict, base_chunks: list[dict]) -> tuple[dict, list[dict], IngestReport]:
        files = self.scan_source()
        report = IngestReport()
        masked = Counter()
        chunks_by_doc: dict[str, list[dict]] = {}
        for c in base_chunks:
            chunks_by_doc.setdefault(c["doc"], []).append(c)

        manifest: dict[str, dict] = {}
        changed: list[tuple[str, Path, bytes, str]] = []
        seen = set()

        # Pass 1: carry over unchanged docs without reprocessing
        for rel, path in files:
            seen.add(rel)
            try:
                raw = path.read_bytes()
            except OSError as exc:
                raise SourceUnavailableError(f"cannot read {rel}: {exc}") from exc
            sha = hashlib.sha256(raw).hexdigest()
            base = base_manifest.get(rel)
            if base and base["sha256"] == sha:
                manifest[rel] = base
                report.unchanged += 1
            else:
                changed.append((rel, path, raw, sha))

        # Pass 2: process only new/modified docs
        new_chunks: dict[str, list[dict]] = {}
        for rel, path, raw, sha in changed:
            is_mod = rel in base_manifest
            if self.store.one("SELECT 1 AS x FROM quarantine WHERE path=? AND sha256=?", (rel, sha)):
                report.skipped_known_invalid += 1
                if is_mod:
                    manifest[rel] = base_manifest[rel]
                continue
            known_dup = self.store.one("SELECT duplicate_of FROM duplicates WHERE path=? AND sha256=?", (rel, sha))
            if known_dup and known_dup["duplicate_of"] in manifest:
                report.skipped_known_duplicate += 1
                continue
            try:
                text = self._validate(rel, raw)
            except ValidationError as exc:
                self._quarantine(rel, path, sha, str(exc), report)
                if is_mod:  # keep the last good version in service, flag it
                    manifest[rel] = base_manifest[rel]
                    report.stale_kept.append(rel)
                continue

            chash = content_hash(text)
            sig = minhash(text)
            dup_of, kind, sim = None, None, 0.0
            for other, meta in manifest.items():
                if other == rel:
                    continue
                if meta["content_hash"] == chash:
                    dup_of, kind, sim = other, "exact", 1.0
                    break
                s = similarity(sig, meta["minhash"])
                if s >= self.cfg.near_duplicate_threshold and s > sim:
                    dup_of, kind, sim = other, "near", s
            if dup_of:
                self.store.execute(
                    "INSERT OR REPLACE INTO duplicates(path, sha256, duplicate_of, kind, similarity, ts) "
                    "VALUES(?,?,?,?,?,?)", (rel, sha, dup_of, kind, round(sim, 3), ts(self.clock.now())))
                report.duplicates.append({"path": rel, "duplicate_of": dup_of, "kind": kind,
                                          "similarity": round(sim, 3)})
                if is_mod:
                    report.deleted.append(rel)  # its old content is superseded by the duplicate
                log.info("duplicate %s of %s (%s, %.2f)", rel, dup_of, kind, sim)
                continue

            masked_text, counts = self.masker.mask(text)
            masked.update(counts)
            pieces = chunk_text(masked_text, self.cfg.chunk_size_words)
            new_chunks[rel] = [{"id": f"{sha[:16]}-{i}", "doc": rel, "text": t} for i, t in enumerate(pieces)]
            manifest[rel] = {"sha256": sha, "content_hash": chash, "minhash": sig, "size": len(raw),
                             "chunks": len(pieces), "ingested_at": ts(self.clock.now())}
            (report.modified if is_mod else report.new).append(rel)

        report.deleted.extend(sorted(set(base_manifest) - seen))
        report.masked = dict(masked)

        chunks: list[dict] = []
        for rel in sorted(manifest):
            chunks.extend(new_chunks.get(rel) or chunks_by_doc.get(rel, []))
        return manifest, chunks, report
