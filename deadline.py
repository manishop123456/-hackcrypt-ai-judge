"""Submission deadline. Wall time is stored as entered and compared in Asia/Kolkata.

The Google Form stamps each response in the sheet's own timezone, which is
Asia/Kolkata for this event. Lateness uses that stamp, not the sync time.
"""

import re
import time
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

from fastapi import HTTPException

from core import audit, setting

ZONE = ZoneInfo("Asia/Kolkata")
DEFAULT_DATE = "2026-12-30"


def configured(c):
    """Return the aware deadline, or None while the closing time is unset."""
    clock = setting(c, "deadline_time")
    if not clock:
        return None
    day = setting(c, "deadline_date", DEFAULT_DATE)
    return datetime.fromisoformat(day + " " + clock).replace(tzinfo=ZONE)


def closed_at(c):
    if setting(c, "closed") != "1" or not setting(c, "closed_at"):
        return None
    return datetime.fromisoformat(setting(c, "closed_at"))


def cutoff(c):
    """The earlier of the configured deadline and a manual closure."""
    moments = [m for m in (configured(c), closed_at(c)) if m]
    return min(moments) if moments else None


def is_late(limit, submitted, fallback=None):
    """Exactly on the deadline is on time. Unreadable stamps use the receipt time."""
    if limit is None:
        return False
    try:
        moment = datetime.fromisoformat(submitted)
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=ZONE)
    except (TypeError, ValueError):
        moment = (
            datetime.fromisoformat(fallback) if fallback else datetime.now(timezone.utc)
        )
    return moment > limit


def parse(body):
    day = str(body.get("date") or "")
    clock = str(body.get("time") or "")
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
        raise HTTPException(400, "Enter the closing date as YYYY-MM-DD.")
    if clock and not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", clock):
        raise HTTPException(400, "Enter the closing time as HH:MM, or leave it unset.")
    try:
        date.fromisoformat(day)
    except ValueError:
        raise HTTPException(400, "Enter a real calendar date.")
    return day, clock


def label(c):
    moment = configured(c)
    if moment:
        return moment.strftime("%d %b %Y %H:%M") + " Asia/Kolkata"
    return setting(c, "deadline_date", DEFAULT_DATE) + " / time unset"


def save(c, u, body):
    from core import put

    day, clock = parse(body)
    before = label(c)
    put(c, "deadline_date", day)
    put(c, "deadline_time", clock)
    audit(c, u, None, "DEADLINE_SET", before + " -> " + label(c))


def status(c):
    moment = configured(c)
    return dict(
        date=setting(c, "deadline_date", DEFAULT_DATE),
        time=setting(c, "deadline_time"),
        timezone="Asia/Kolkata",
        epoch=moment.timestamp() if moment else None,
        label=label(c),
        passed=bool(moment and time.time() > moment.timestamp()),
        closed_at=setting(c, "closed_at") if setting(c, "closed") == "1" else "",
        server=time.time(),
        late_pending=c.execute(
            "SELECT count(*) FROM teams WHERE late=1 AND superseded_by IS NULL AND eligibility!='excluded'"
        ).fetchone()[0],
    )
