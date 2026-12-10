"""Loggers that can never emit personal or payment data, regardless of how the host app configures logging."""
from __future__ import annotations

import logging

from ..security import SensitiveDataMasker

_MASKER = SensitiveDataMasker()


class _MaskFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        try:
            record.msg = _MASKER(record.getMessage())
        except Exception:  # noqa: BLE001 - never let logging raise
            record.msg = "[unloggable message]"
        record.args = ()
        return True


def get_logger(name: str) -> logging.Logger:
    log = logging.getLogger(name)
    if not any(isinstance(f, _MaskFilter) for f in log.filters):
        log.addFilter(_MaskFilter())
    return log
