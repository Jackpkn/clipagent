from __future__ import annotations

from datetime import datetime, timedelta, timezone
import re
import urllib.parse

_ISO_DATETIME_RE = re.compile(
    r"\b(\d{4})-(\d{2})-(\d{2})(?:[T\s]+(\d{1,2}):(\d{2}))?\b"
)
_CLOCK_TIME_RE = re.compile(
    r"\b(\d{1,2})(?::(\d{2}))?\s*(am|pm)?\b",
    re.IGNORECASE,
)
_WEEKDAYS = {
    "monday": 0,
    "tuesday": 1,
    "wednesday": 2,
    "thursday": 3,
    "friday": 4,
    "saturday": 5,
    "sunday": 6,
}


def escape_applescript(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


def build_gmail_compose_url(
    *,
    recipient: str = "",
    subject: str = "",
    body: str = "",
) -> str:
    query: dict[str, str] = {"view": "cm", "fs": "1"}
    if recipient.strip():
        query["to"] = recipient.strip()
    if subject.strip():
        query["su"] = subject.strip()
    if body.strip():
        query["body"] = body.strip()
    encoded = urllib.parse.urlencode(query, quote_via=urllib.parse.quote)
    return f"https://mail.google.com/mail/?{encoded}"


def build_github_issue_url(
    *,
    repo: str = "",
    title: str,
    body: str = "",
) -> str:
    """Builds a browser-ready GitHub new-issue URL (supports owner/repo or global fallback)."""
    query: dict[str, str] = {"title": (title or "Bug Report").strip()}
    if body.strip():
        query["body"] = body.strip()
    encoded = urllib.parse.urlencode(query, quote_via=urllib.parse.quote)
    clean_repo = repo.strip().strip("/")
    if clean_repo and "/" in clean_repo:
        return f"https://github.com/{clean_repo}/issues/new?{encoded}"
    return f"https://github.com/issues?{encoded}"


def build_linear_issue_url(
    *,
    team: str = "",
    title: str,
    description: str = "",
) -> str:
    """Builds a browser-ready Linear new-issue URL."""
    query: dict[str, str] = {"title": (title or "Bug Report").strip()}
    if description.strip():
        query["description"] = description.strip()
    encoded = urllib.parse.urlencode(query, quote_via=urllib.parse.quote)
    clean_team = team.strip().strip("/")
    if clean_team:
        return f"https://linear.app/{clean_team}/issue/new?{encoded}"
    return f"https://linear.app/new?{encoded}"


def _extract_clock_hm(text: str) -> tuple[int, int] | None:
    for match in _CLOCK_TIME_RE.finditer(text):
        raw_h, raw_m, meridiem = match.group(1), match.group(2), match.group(3)
        if raw_m is None and meridiem is None:
            continue
        hour = int(raw_h)
        minute = int(raw_m or "0")
        if minute > 59 or hour > 23:
            continue
        if meridiem:
            mer = meridiem.lower()
            if hour < 1 or hour > 12:
                continue
            if mer == "pm" and hour != 12:
                hour += 12
            elif mer == "am" and hour == 12:
                hour = 0
        return (hour, minute)

    lowered = text.lower()
    if "morning" in lowered:
        return (9, 30)
    if "afternoon" in lowered:
        return (14, 0)
    if "evening" in lowered or "tonight" in lowered:
        return (18, 0)
    return None


def parse_event_window(
    due_date: str = "",
    *,
    now: datetime | None = None,
    duration_minutes: int = 30,
) -> tuple[datetime, datetime]:
    anchor = now or datetime.now(timezone.utc)
    if anchor.tzinfo is None:
        anchor = anchor.replace(tzinfo=timezone.utc)

    raw = (due_date or "").strip()
    duration = timedelta(minutes=max(5, duration_minutes))

    iso_match = _ISO_DATETIME_RE.search(raw)
    if iso_match:
        yr, mo, dy = int(iso_match.group(1)), int(iso_match.group(2)), int(iso_match.group(3))
        hr = int(iso_match.group(4)) if iso_match.group(4) is not None else 10
        mn = int(iso_match.group(5)) if iso_match.group(5) is not None else 0
        start = datetime(yr, mo, dy, hr, mn, tzinfo=anchor.tzinfo)
        return (start, start + duration)

    lowered = raw.lower()
    day_offset: int | None = None
    if "day after tomorrow" in lowered:
        day_offset = 2
    elif "tomorrow" in lowered:
        day_offset = 1
    elif "today" in lowered or "tonight" in lowered:
        day_offset = 0
    else:
        for name, target_wd in _WEEKDAYS.items():
            if name in lowered:
                delta = (target_wd - anchor.weekday()) % 7
                day_offset = 7 if delta == 0 else delta
                break

    hm = _extract_clock_hm(raw)
    if day_offset is not None or hm is not None:
        base_day = anchor + timedelta(days=day_offset or 0)
        hour, minute = hm if hm is not None else (10, 0)
        start = base_day.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if day_offset is None and start <= anchor:
            start += timedelta(days=1)
        return (start, start + duration)

    next_hour = (anchor + timedelta(hours=1)).replace(minute=0, second=0, microsecond=0)
    return (next_hour, next_hour + duration)


def build_google_calendar_url(
    *,
    title: str,
    details: str = "",
    due_date: str = "",
    location: str = "",
    now: datetime | None = None,
    duration_minutes: int = 30,
) -> str:
    start, end = parse_event_window(due_date, now=now, duration_minutes=duration_minutes)
    start_utc = start.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    end_utc = end.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")

    query: dict[str, str] = {
        "action": "TEMPLATE",
        "text": (title or "Scheduled Event").strip(),
        "dates": f"{start_utc}/{end_utc}",
    }
    if details.strip():
        query["details"] = details.strip()
    if location.strip():
        query["location"] = location.strip()

    encoded = urllib.parse.urlencode(query, quote_via=urllib.parse.quote)
    return f"https://calendar.google.com/calendar/render?{encoded}"


def build_apple_calendar_script(
    *,
    title: str,
    details: str = "",
    start: datetime,
    end: datetime,
    now: datetime | None = None,
) -> str:
    anchor = now or datetime.now(timezone.utc)
    if anchor.tzinfo is None:
        anchor = anchor.replace(tzinfo=timezone.utc)
    offset_sec = int((start - anchor).total_seconds())
    duration_sec = max(300, int((end - start).total_seconds()))

    esc_title = escape_applescript(title or "Scheduled Event")
    esc_details = escape_applescript(details or "")
    sign = "+" if offset_sec >= 0 else "-"
    abs_offset = abs(offset_sec)

    return (
        'tell application "Calendar"\n'
        "  if (count of calendars) > 0 then\n"
        "    set targetCal to item 1 of calendars\n"
        f"    set startDate to (current date) {sign} {abs_offset}\n"
        f"    set endDate to startDate + {duration_sec}\n"
        "    tell targetCal\n"
        f'      make new event at end of events with properties {{summary:"{esc_title}", start date:startDate, end date:endDate, description:"{esc_details}"}}\n'
        "    end tell\n"
        "  end if\n"
        "end tell"
    )
