"""Upload storage with enforced retention. Depends on the standard library only, so retention keeps being
enforced even if OCR dependencies are missing. Files are named by random id (never by customer filename)."""
from __future__ import annotations

import os
import secrets
import shutil
from datetime import timedelta
from pathlib import Path

from ..timeutil import parse_ts, ts
from .errors import ExpiredUpload
from .logsafe import get_logger

log = get_logger("kbpipe.media.vault")


class UploadVault:
    def __init__(self, cfg, store, clock):
        self.cfg, self.store, self.clock = cfg, store, clock
        self.root = cfg.upload_path
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.work_root = self.root / "_work"

    # ------------------------------------------------------------------ helpers
    def retention(self) -> timedelta:
        return timedelta(hours=self.cfg.upload_retention_hours)

    def expires_at(self, row: dict):
        return parse_ts(row["created_at"]) + self.retention()

    def is_expired(self, row: dict) -> bool:
        return self.clock.now() >= self.expires_at(row)

    def _path_for(self, upload_id: str) -> Path:
        return self.root / upload_id[:2] / f"{upload_id}.bin"

    # ------------------------------------------------------------------ write / read
    def put(self, case_id: str, customer_id: str, media_type: str, data: bytes, sha256: str) -> str:
        upload_id = secrets.token_hex(16)
        path = self._path_for(upload_id)
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(data)
                fh.flush()
                os.fsync(fh.fileno())
        except BaseException:
            path.unlink(missing_ok=True)
            raise
        self.store.execute(
            "INSERT INTO media_uploads(upload_id, case_id, customer_id, created_at, size, media_type, sha256, "
            "path, status) VALUES(?,?,?,?,?,?,?,?,'stored')",
            (upload_id, case_id, customer_id, ts(self.clock.now()), len(data), media_type, sha256, str(path)))
        return upload_id

    def get_row(self, upload_id: str) -> dict | None:
        return self.store.one("SELECT * FROM media_uploads WHERE upload_id=?", (upload_id,))

    def read(self, upload_id: str) -> bytes:
        row = self.get_row(upload_id)
        if not row or row["status"] != "stored":
            raise ExpiredUpload("the uploaded file is no longer available")
        if self.is_expired(row):
            self.delete(upload_id, "retention_expired")      # enforce at access time, not only on the sweep
            raise ExpiredUpload("the uploaded file has expired and was deleted")
        try:
            return Path(row["path"]).read_bytes()
        except FileNotFoundError as exc:
            raise ExpiredUpload("the uploaded file is no longer available") from exc

    # ------------------------------------------------------------------ deletion
    @staticmethod
    def _shred(path: Path) -> None:
        """Overwrite then unlink (best effort: SSD wear-levelling/snapshots can still retain blocks, so
        production deployments should also use an encrypted volume)."""
        try:
            size = path.stat().st_size
            with open(path, "r+b", buffering=0) as fh:
                fh.write(b"\0" * size)
                os.fsync(fh.fileno())
        except OSError:
            pass
        path.unlink(missing_ok=True)

    def delete(self, upload_id: str, reason: str) -> bool:
        row = self.get_row(upload_id)
        if not row:
            return False
        if row["path"]:
            self._shred(Path(row["path"]))
        self.store.execute(
            "UPDATE media_uploads SET status='deleted', path=NULL, sha256=NULL, deleted_at=?, delete_reason=? "
            "WHERE upload_id=?", (ts(self.clock.now()), reason, upload_id))
        return True

    def purge_expired(self) -> list[str]:
        """Delete every stored file older than the retention period; also sweeps orphans and stale scratch
        dirs left by a crash. Returns the deleted upload ids."""
        cutoff = ts(self.clock.now() - self.retention())
        rows = self.store.query("SELECT upload_id FROM media_uploads WHERE status='stored' AND created_at<=?",
                                (cutoff,))
        deleted = []
        for r in rows:
            if self.delete(r["upload_id"], "retention_expired"):
                deleted.append(r["upload_id"])
        # orphans: files on disk with no live DB row (crash between write and insert, or manual restore)
        live = {r["upload_id"] for r in self.store.query("SELECT upload_id FROM media_uploads WHERE status='stored'")}
        if self.root.exists():
            for sub in self.root.iterdir():
                if sub.is_dir() and sub.name != "_work":
                    for f in sub.glob("*.bin"):
                        if f.stem not in live:
                            self._shred(f)
                            deleted.append(f.stem)
        if self.work_root.exists():                          # scratch dirs older than an hour
            for d in self.work_root.iterdir():
                try:
                    if d.is_dir() and (self.clock.now().timestamp() - d.stat().st_mtime) > 3600:
                        shutil.rmtree(d, ignore_errors=True)
                except OSError:
                    pass
        if deleted:
            log.info("purged %d expired upload(s)", len(deleted))
        return deleted

    def delete_case(self, case_id: str, reason: str) -> int:
        n = 0
        for r in self.store.query("SELECT upload_id FROM media_uploads WHERE case_id=? AND status='stored'", (case_id,)):
            n += self.delete(r["upload_id"], reason)
        return n
