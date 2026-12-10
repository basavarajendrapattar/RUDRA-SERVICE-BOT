"""Pipeline configuration (JSON file). Unknown keys are rejected so typos never pass silently."""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from zoneinfo import ZoneInfo

from .timeutil import parse_hhmm

DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]


@dataclass
class Config:
    # locations (relative paths resolve against the config file's directory)
    source_dir: str = "source"
    state_dir: str = "state"
    eval_set_path: str = "eval/golden.json"

    # scheduling
    timezone: str = "Asia/Kolkata"
    schedule_time: str = "02:00"
    schedule_days: list = field(default_factory=lambda: list(DAYS))
    misfire_grace_minutes: int = 360          # run a missed schedule if we come up this late
    retry_delays_minutes: list = field(default_factory=lambda: [15, 30, 60])

    # activation
    maintenance_window_start: str = "02:30"
    maintenance_window_end: str = "04:30"
    health_check_window_minutes: int = 5
    tick_interval_seconds: int = 30

    # ingestion
    allowed_extensions: list = field(default_factory=lambda: [".md", ".txt", ".html", ".htm", ".json", ".csv"])
    max_file_bytes: int = 5_000_000
    min_chars: int = 40
    near_duplicate_threshold: float = 0.90
    quarantine_mode: str = "move"             # "move" or "copy"
    chunk_size_words: int = 120
    keep_versions: int = 10

    # quality gate
    min_accuracy: float = 0.80
    min_grounding: float = 0.80
    max_regression: float = 0.0               # candidate may not drop below baseline - this

    # answering
    top_k: int = 3
    confidence_escalation_threshold: float = 0.45

    # health checks
    health_min_samples: int = 5
    max_p95_latency_ms: float = 2000.0
    max_error_rate: float = 0.05
    min_avg_confidence: float = 0.45
    max_escalation_rate: float = 0.30

    # access control
    auth_max_failures: int = 5
    auth_failure_window_minutes: int = 10
    auth_lockout_minutes: int = 15

    # ---- multimodal (screenshots, invoices, PDFs, product images) ----
    # support tickets (live settings are versioned in the database; this dict only seeds version 1)
    tickets_enabled: bool = False
    ticket_settings: dict = field(default_factory=dict)

    # RAG knowledge assistant (overrides for kbpipe.rag.settings.DEFAULTS)
    rag_settings: dict = field(default_factory=dict)

    # multilingual sentiment + escalation (live settings are versioned in the database; this dict only seeds version 1)
    sentiment_enabled: bool = False
    sentiment_settings: dict = field(default_factory=dict)
    # multilingual chat sessions (live settings versioned in the database; this dict only seeds version 1)
    chat_enabled: bool = False
    chat_settings: dict = field(default_factory=dict)

    media_enabled: bool = True
    upload_dir: str = "uploads"
    upload_retention_hours: float = 24.0       # uploaded files are deleted after this long
    max_upload_bytes: int = 10_000_000
    max_files_per_request: int = 5
    max_image_pixels: int = 40_000_000
    max_pdf_pages: int = 10
    sync_deadline_seconds: float = 30.0        # beyond this the request moves to the background queue
    background_timeout_seconds: float = 600.0
    media_retry_delays_minutes: list = field(default_factory=lambda: [1, 5, 15])
    max_concurrent_processing: int = 4
    tesseract_timeout_seconds: float = 25.0
    ocr_languages: str = "eng"
    min_image_side: int = 500                  # px; smaller images are too small to trust
    min_sharpness: float = 40.0                # tile-based Laplacian score at 1000 px width
    ocr_min_confidence: float = 70.0           # mean word confidence for documents
    ocr_field_min_confidence: float = 75.0     # a value read below this is never treated as confirmed
    max_clarification_rounds: int = 3
    uploads_per_customer_per_hour: int = 20
    security_strikes_limit: int = 3            # unsafe uploads per customer per hour before a block
    date_order: str = "dmy"                    # how to read 05/12/2026 (flagged ambiguous either way)
    order_id_patterns: list = field(default_factory=lambda: [
        r"\b(?:ORD|ORDER|OD)[-_ ]?\d{6,15}\b", r"\b\d{3}-\d{7}-\d{7}\b"])
    clamd_host: str = ""                       # optional ClamAV daemon, e.g. "127.0.0.1:3310"


    # set by loader
    base_dir: str = field(default=".", repr=False)

    # ---- derived helpers ----
    def path(self, value: str) -> Path:
        p = Path(value)
        return p if p.is_absolute() else Path(self.base_dir) / p

    @property
    def source_path(self) -> Path:
        return self.path(self.source_dir)

    @property
    def state_path(self) -> Path:
        return self.path(self.state_dir)

    @property
    def upload_path(self) -> Path:
        return self.path(self.upload_dir) if Path(self.upload_dir).is_absolute() else self.state_path / self.upload_dir

    @property
    def eval_path(self) -> Path:
        return self.path(self.eval_set_path)

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)

    def validate(self) -> None:
        ZoneInfo(self.timezone)
        for t in (self.schedule_time, self.maintenance_window_start, self.maintenance_window_end):
            parse_hhmm(t)
        bad = [d for d in self.schedule_days if d not in DAYS]
        if bad:
            raise ValueError(f"invalid schedule_days: {bad}")
        if not self.retry_delays_minutes or any(int(d) <= 0 for d in self.retry_delays_minutes):
            raise ValueError("retry_delays_minutes must be positive integers")
        if self.quarantine_mode not in ("move", "copy"):
            raise ValueError("quarantine_mode must be 'move' or 'copy'")
        if not 0 < self.near_duplicate_threshold <= 1:
            raise ValueError("near_duplicate_threshold must be in (0, 1]")
        if self.health_check_window_minutes <= 0:
            raise ValueError("health_check_window_minutes must be > 0")
        if self.upload_retention_hours <= 0:
            raise ValueError("upload_retention_hours must be > 0")
        if self.sync_deadline_seconds <= 0 or self.background_timeout_seconds <= 0:
            raise ValueError("deadlines must be > 0")
        if self.date_order not in ("dmy", "mdy"):
            raise ValueError("date_order must be 'dmy' or 'mdy'")
        if not self.media_retry_delays_minutes or any(float(d) <= 0 for d in self.media_retry_delays_minutes):
            raise ValueError("media_retry_delays_minutes must be positive")
        import re as _re
        for pat in self.order_id_patterns:
            _re.compile(pat)

    def to_dict(self) -> dict:
        d = asdict(self)
        d.pop("base_dir", None)
        return d

    @classmethod
    def from_dict(cls, data: dict, base_dir: str | Path = ".") -> "Config":
        known = {f.name for f in fields(cls)} - {"base_dir"}
        unknown = set(data) - known
        if unknown:
            raise ValueError(f"unknown config keys: {sorted(unknown)}")
        cfg = cls(**data, base_dir=str(base_dir))
        cfg.validate()
        return cfg

    @classmethod
    def load(cls, path: str | Path) -> "Config":
        path = Path(path)
        return cls.from_dict(json.loads(path.read_text()), base_dir=path.parent.resolve())

    def save(self, path: str | Path) -> None:
        Path(path).write_text(json.dumps(self.to_dict(), indent=2) + "\n")
