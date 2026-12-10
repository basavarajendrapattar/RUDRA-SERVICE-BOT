"""Business-time arithmetic. Weekends and holidays never count; DST-safe (all maths on aware datetimes)."""
from __future__ import annotations

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from ..timeutil import parse_hhmm
from .settings import DAYS, holiday_dates, parse_date

_GUARD = 1500  # days scanned before giving up (a calendar with no working day for 4 years is a config error)


class BusinessCalendar:
    def __init__(self, tz: ZoneInfo, open_t: time, close_t: time, weekend_days: set[int],
                 holidays: set[date], special: dict[date, tuple[time, time]] | None = None):
        self.tz, self.open_t, self.close_t = tz, open_t, close_t
        self.weekend, self.holidays, self.special = weekend_days, holidays, special or {}

    @classmethod
    def from_settings(cls, cal: dict, default_tz: ZoneInfo, *, tz: str | None = None, open_: str | None = None,
                      close: str | None = None, extra_holidays=()) -> "BusinessCalendar":
        zone = ZoneInfo(tz or cal.get("timezone") or str(default_tz))
        hol = holiday_dates(cal) | {parse_date(h["date"] if isinstance(h, dict) else h) for h in extra_holidays}
        special = {parse_date(d): (parse_hhmm(v["open"]), parse_hhmm(v["close"]))
                   for d, v in (cal.get("special_days") or {}).items()}
        return cls(zone, parse_hhmm(open_ or cal["open"]), parse_hhmm(close or cal["close"]),
                   {DAYS.index(d) for d in cal.get("weekend_days", [])}, hol, special)

    # ------------------------------------------------------------------ day model
    def is_working_day(self, d: date) -> bool:
        return d.weekday() not in self.weekend and d not in self.holidays

    def _window(self, d: date, clock: str) -> tuple[datetime, datetime] | None:
        if not self.is_working_day(d):
            return None
        if clock == "working_days":
            start = datetime.combine(d, time(0), self.tz)
            return start, datetime.combine(d + timedelta(days=1), time(0), self.tz)
        o, c = self.special.get(d, (self.open_t, self.close_t))
        if o == c:
            return datetime.combine(d, time(0), self.tz), datetime.combine(d + timedelta(days=1), time(0), self.tz)
        return datetime.combine(d, o, self.tz), datetime.combine(d, c, self.tz)

    # ------------------------------------------------------------------ public
    def is_open(self, dt: datetime, clock: str = "business_hours") -> bool:
        w = self._window(dt.astimezone(self.tz).date(), clock)
        return bool(w and w[0] <= dt < w[1])

    def next_open(self, dt: datetime, clock: str = "business_hours") -> datetime:
        """dt itself when open, otherwise the next moment the clock runs."""
        d = dt.astimezone(self.tz).date()
        for _ in range(_GUARD):
            w = self._window(d, clock)
            if w:
                if w[0] <= dt < w[1]:
                    return dt
                if dt < w[0]:
                    return w[0]
            d += timedelta(days=1)
        raise ValueError("calendar has no working time in the next four years")

    def add_minutes(self, start: datetime, minutes: float, clock: str = "business_hours") -> datetime:
        """The moment at which `minutes` of counted time have passed since `start`."""
        t = self.next_open(start, clock)
        remaining = float(minutes)
        for _ in range(_GUARD * 2):
            w = self._window(t.astimezone(self.tz).date(), clock)
            end = w[1]
            avail = (end - t).total_seconds() / 60
            if remaining <= avail:
                return t + timedelta(minutes=remaining)
            remaining -= avail
            t = self.next_open(end, clock)
        raise ValueError("calendar exhausted")

    def minutes_between(self, a: datetime, b: datetime, clock: str = "business_hours") -> float:
        if b <= a:
            return 0.0
        total = 0.0
        d = a.astimezone(self.tz).date()
        last = b.astimezone(self.tz).date()
        while d <= last:
            w = self._window(d, clock)
            if w:
                lo, hi = max(a, w[0]), min(b, w[1])
                if hi > lo:
                    total += (hi - lo).total_seconds() / 60
            d += timedelta(days=1)
        return total
