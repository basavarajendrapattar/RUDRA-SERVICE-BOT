class MediaError(Exception):
    """Base class for media-pipeline errors."""


class MediaUnavailable(MediaError):
    """OCR/imaging dependencies are missing; the feature degrades to human handoff."""


class UnsafeFile(MediaError):
    """The upload is rejected. `code` is machine-readable; `reason` is safe to show to the customer."""

    def __init__(self, code: str, reason: str):
        super().__init__(f"{code}: {reason}")
        self.code, self.reason = code, reason


class ExpiredUpload(MediaError):
    pass


class Cancelled(MediaError):
    """Cooperative cancellation: the foreground attempt gave up after the deadline."""


class ProcessingTimeout(MediaError):
    pass
