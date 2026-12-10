"""Time helpers. All persisted timestamps are UTC strings with a fixed, sortable format."""
from __future__ import annotations

from datetime import datetime, time, timedelta, timezone

UTC = timezone.utc
_FMT = "%Y-%m-%dT%H:%M:%S.%fZ"


def ts(dt: datetime) -> str:
    if dt.tzinfo is None:
        raise ValueError("naive datetime not allowed")
    return dt.astimezone(UTC).strftime(_FMT)


def parse_ts(s: str) -> datetime:
    return datetime.strptime(s, _FMT).replace(tzinfo=UTC)


def parse_hhmm(s: str) -> time:
    try:
        h, m = s.strip().split(":")
        return time(int(h), int(m))
    except Exception as exc:  # noqa: BLE001
        raise ValueError(f"invalid HH:MM time: {s!r}") from exc


def in_window(local_dt: datetime, start: time, end: time) -> bool:
    """True if local wall-clock time is inside [start, end). Handles windows that cross midnight.
    start == end means the window is always open."""
    t = local_dt.time().replace(tzinfo=None)
    if start == end:
        return True
    if start < end:
        return start <= t < end
    return t >= start or t < end


def next_window_start(local_dt: datetime, start: time, end: time) -> datetime:
    if in_window(local_dt, start, end):
        return local_dt
    candidate = local_dt.replace(hour=start.hour, minute=start.minute, second=0, microsecond=0)
    if candidate <= local_dt:
        candidate += timedelta(days=1)
    return candidate
