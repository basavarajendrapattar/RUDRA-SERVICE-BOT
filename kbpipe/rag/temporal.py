"""Which date should the answer be about?  current / historical (a date the customer gave) / future.
Dates written in the question are untrusted text: ambiguous forms (05/03/2024) are never guessed."""
from __future__ import annotations

import calendar
import re
from dataclasses import dataclass, field
from datetime import date, timedelta

_MONTHS = {m.lower(): i for i, m in enumerate(calendar.month_name) if m}
_MONTHS.update({m.lower(): i for i, m in enumerate(calendar.month_abbr) if m})
_MONTHS["sept"] = 9
_MN = "|".join(sorted(_MONTHS, key=len, reverse=True))
_ISO = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
_DMY = re.compile(rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?({_MN})\.?,?\s+(\d{{4}})\b", re.I)
_MDY = re.compile(rf"\b({_MN})\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?,?\s+(\d{{4}})\b", re.I)
_NUM = re.compile(r"\b(\d{1,2})[/.-](\d{1,2})[/.-](\d{4}|\d{2})\b")
_MY = re.compile(rf"\b({_MN})\.?,?\s+(\d{{4}})\b", re.I)
_YEAR = re.compile(r"\b(?:in|during|back in|since|from|of|for)\s+((?:19|20)\d{2})\b", re.I)
_AGO = re.compile(r"\b(\d{1,3}|an?|one|two|three|four|five|six)\s+(day|week|month|year)s?\s+ago\b", re.I)
_LAST = re.compile(r"\blast\s+(week|month|year)\b", re.I)
_YESTERDAY = re.compile(r"\byesterday\b", re.I)
_WORDNUM = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6}
_HISTORY_CUE = re.compile(
    r"\b(at the time|back then|previous(?:ly)?|old(?:er)? (?:policy|terms|version|rules)|earlier (?:policy|version|terms)|"
    r"used to be|was in (?:effect|force)|were in (?:effect|force)|when i (?:bought|purchased|ordered|signed up|joined|registered|"
    r"booked|subscribed)|as it was|at that time)\b", re.I)
_CURRENT_CUE = re.compile(r"\b(currently|right now|today|at present|these days|as of now|at the moment)\b", re.I)


@dataclass
class TimeScope:
    kind: str                                    # current | historical | future | clarify
    as_of: date | None = None
    period: tuple | None = None                  # (start, end) when only a month/year was given
    source: str = "default"                      # default | param | text
    clarify: str | None = None
    found: list = field(default_factory=list)


def _d(y, m, d):
    try:
        return date(int(y), int(m), int(d))
    except ValueError:
        return None


def _month_period(y: int, m: int):
    return date(y, m, 1), date(y, m, calendar.monthrange(y, m)[1])


def _shift_months(d: date, n: int) -> date:
    y, m = divmod(d.year * 12 + d.month - 1 - n, 12)
    return date(y, m + 1, min(d.day, calendar.monthrange(y, m + 1)[1]))


def find_dates(text: str, today: date) -> tuple[list[dict], list[str]]:
    """Returns (dates, problems). Each date: {start, end, gran, raw}. Spans are consumed so a date is found once."""
    found, problems, taken = [], [], []

    def free(m):
        return not any(m.start() < b and a < m.end() for a, b in taken)

    def add(m, start, end, gran):
        taken.append((m.start(), m.end()))
        found.append({"start": start, "end": end, "gran": gran, "raw": m.group(0)})

    for m in _ISO.finditer(text):
        d = _d(*m.groups())
        add(m, d, d, "day") if d else problems.append(f"'{m.group(0)}' is not a real date")
    for rx, order in ((_DMY, "dmy"), (_MDY, "mdy")):
        for m in rx.finditer(text):
            if not free(m):
                continue
            a, b, y = m.groups()
            day, mon = (a, _MONTHS[b.lower()]) if order == "dmy" else (b, _MONTHS[a.lower()])
            d = _d(y, mon, day)
            add(m, d, d, "day") if d else problems.append(f"'{m.group(0)}' is not a real date")
    for m in _NUM.finditer(text):
        if not free(m):
            continue
        a, b, y = int(m.group(1)), int(m.group(2)), m.group(3)
        if len(y) == 2:
            problems.append(f"'{m.group(0)}' has a two-digit year")
            continue
        dmy, mdy = _d(y, b, a), _d(y, a, b)
        if dmy and mdy and dmy != mdy:
            problems.append(f"'{m.group(0)}' could be {dmy:%d %B %Y} or {mdy:%d %B %Y}")
            continue
        d = dmy or mdy
        add(m, d, d, "day") if d else problems.append(f"'{m.group(0)}' is not a real date")
    for m in _MY.finditer(text):
        if free(m):
            s, e = _month_period(int(m.group(2)), _MONTHS[m.group(1).lower()])
            add(m, s, e, "month")
    for m in _YEAR.finditer(text):
        if free(m):
            y = int(m.group(1))
            add(m, date(y, 1, 1), date(y, 12, 31), "year")
    for m in _YESTERDAY.finditer(text):
        add(m, today - timedelta(days=1), today - timedelta(days=1), "day")
    for m in _AGO.finditer(text):
        if not free(m):
            continue
        n = int(m.group(1)) if m.group(1).isdigit() else _WORDNUM[m.group(1).lower()]
        unit = m.group(2).lower()
        if unit == "day":
            d = today - timedelta(days=n)
            add(m, d, d, "day")
        elif unit == "week":
            d = today - timedelta(weeks=n)
            add(m, d - timedelta(days=d.weekday()), d - timedelta(days=d.weekday()) + timedelta(days=6), "week")
        elif unit == "month":
            s, e = _month_period(*(lambda d: (d.year, d.month))(_shift_months(today, n)))
            add(m, s, e, "month")
        else:
            add(m, date(today.year - n, 1, 1), date(today.year - n, 12, 31), "year")
    for m in _LAST.finditer(text):
        if not free(m):
            continue
        unit = m.group(1).lower()
        if unit == "week":
            mon = today - timedelta(days=today.weekday() + 7)
            add(m, mon, mon + timedelta(days=6), "week")
        elif unit == "month":
            s, e = _month_period(*(lambda d: (d.year, d.month))(_shift_months(today, 1)))
            add(m, s, e, "month")
        else:
            add(m, date(today.year - 1, 1, 1), date(today.year - 1, 12, 31), "year")
    return found, problems


def resolve(question: str, as_of_param, today: date) -> TimeScope:
    if as_of_param not in (None, ""):
        try:
            d = as_of_param if isinstance(as_of_param, date) else date.fromisoformat(str(as_of_param))
        except ValueError:
            return TimeScope("clarify", clarify="I couldn't read that date. Please give it as YYYY-MM-DD.")
        return TimeScope("current" if d == today else "future" if d > today else "historical", d, source="param")
    found, problems = find_dates(question, today)
    distinct = {(f["start"], f["end"]) for f in found}
    if problems and not found:
        return TimeScope("clarify", clarify=f"{problems[0].capitalize()}. Which exact date do you mean? "
                                            "Please write it like 5 March 2024.", found=[])
    if len(distinct) > 1:
        return TimeScope("clarify", clarify="I see more than one date in your message. Which date should I use to "
                                            "check the policy?", found=[f["raw"] for f in found])
    if problems:
        return TimeScope("clarify", clarify=f"{problems[0].capitalize()}. Which exact date do you mean?")
    if found:
        f = found[0]
        start, end = f["start"], f["end"]
        if f["gran"] == "day":
            kind = "current" if start == today else "future" if start > today else "historical"
            return TimeScope(kind, start, source="text", found=[f["raw"]])
        if end >= today and start <= today and not _HISTORY_CUE.search(question):
            return TimeScope("current", today, source="text", found=[f["raw"]])      # "in March 2026" while it is March
        if start > today:
            return TimeScope("future", start, (start, end), "text", found=[f["raw"]])
        return TimeScope("historical", end, (start, min(end, today)), "text", found=[f["raw"]])
    if _HISTORY_CUE.search(question) and not _CURRENT_CUE.search(question):
        return TimeScope("clarify", clarify="Which date should I check the policy for (for example the date you "
                                            "bought it or signed up)? Policies change over time.")
    return TimeScope("current", today)


def strip_dates(question: str, today: date) -> str:
    """The question with its date expressions removed, so '5 March 2024' does not count as unmatched search terms."""
    found, _ = find_dates(question, today)
    for f in found:
        question = question.replace(f["raw"], " ")
    return " ".join(question.split())
