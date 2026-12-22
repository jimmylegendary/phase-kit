"""Timestamp utilities, finite-number guards, and shared CLI argument parser helpers."""
from __future__ import annotations

import argparse
import math
import os
import re
from datetime import date, datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

UTC = timezone.utc
KST = timezone(timedelta(hours=9), "KST")
_OFFSET_RE = re.compile(r"^([+-])(\d{2}):?(\d{2})$")


class TimeError(ValueError):
    """Raised when parsing an ISO 8601 timestamp, timezone, or duration fails."""


def is_finite_num(value: Any) -> bool:
    """Return True iff value is an int or float (excluding bool) and finite (not NaN or Inf)."""
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))


def parse_timezone(spec: str | None = None) -> timezone | ZoneInfo:
    """Resolve a display timezone spec ('UTC', 'Z', '+09:00', '-05:00', or IANA name). Defaults to UTC."""
    raw = (spec if spec is not None else os.environ.get("PK_TIMEZONE", "UTC")).strip()
    if not raw or raw.upper() in ("UTC", "Z"):
        return UTC
    if raw.upper() == "KST":
        return KST
    m = _OFFSET_RE.match(raw)
    if m:
        sign = 1 if m.group(1) == "+" else -1
        hh, mm = int(m.group(2)), int(m.group(3))
        if hh > 23 or mm > 59:
            raise TimeError(f"Invalid UTC offset timezone: {raw!r}")
        delta = timedelta(hours=hh, minutes=mm) * sign
        return timezone(delta, f"{m.group(1)}{hh:02d}:{mm:02d}")
    try:
        return ZoneInfo(raw)
    except ZoneInfoNotFoundError as exc:
        raise TimeError(f"Unknown timezone '{raw}' (use UTC, +HH:MM, or an IANA zone such as America/New_York)") from exc


def parse_iso(value: Any, field: str = "timestamp") -> datetime:
    if isinstance(value, datetime):
        if value.tzinfo is None:
            raise TimeError(f"{field}: timestamp is missing a timezone offset — append Z or +HH:MM ({value.isoformat()})")
        return value
    if isinstance(value, date):
        raise TimeError(f"{field}: date without time component ({value.isoformat()})")
    if not isinstance(value, str) or not value.strip():
        raise TimeError(f"{field}: expected an ISO 8601 timestamp string (got {value!r})")
    text = value.strip()
    try:
        parsed = datetime.fromisoformat(text.replace("z", "Z"))
    except ValueError:
        raise TimeError(f"{field}: invalid ISO 8601 timestamp ({text})") from None
    if parsed.tzinfo is None:
        raise TimeError(f"{field}: timestamp is missing a timezone offset — append Z or +HH:MM ({text})")
    return parsed


def to_display_tz(dt: datetime, tz: timezone | ZoneInfo | None = None) -> datetime:
    target = tz if tz is not None else parse_timezone()
    return dt.astimezone(target)


def fmt_iso(dt: datetime, *, preserve_offset: bool = True, tz: timezone | ZoneInfo | None = None) -> str:
    """Format an aware datetime as ISO 8601 without losing the caller's original offset by default."""
    if tz is not None:
        out = dt.astimezone(tz)
    elif preserve_offset and dt.tzinfo is not None:
        out = dt
    else:
        out = to_display_tz(dt)
    return out.replace(microsecond=0).isoformat()


def fmt_iso_kst(dt: datetime) -> str:
    """Backward-compatible helper; preserves explicit offset or formats in configured display timezone."""
    return fmt_iso(dt, preserve_offset=True)


def _tz_label(dt: datetime) -> str:
    if dt.utcoffset() == timedelta(0):
        return "UTC"
    name = dt.tzname() or ""
    if name and not name.startswith("UTC"):
        if re.match(r"^[+-]\d{2}:\d{2}$", name):
            return name
    off = dt.utcoffset()
    if off is None:
        return "UTC"
    total_min = int(off.total_seconds() // 60)
    sign = "+" if total_min >= 0 else "-"
    total_min = abs(total_min)
    return f"{sign}{total_min // 60:02d}:{total_min % 60:02d}"


def fmt_human(dt: datetime | None, *, tz: timezone | ZoneInfo | None = None) -> str:
    if dt is None:
        return "-"
    disp = to_display_tz(dt, tz)
    return f"{disp.strftime('%m-%d %H:%M')} {_tz_label(disp)}"


def fmt_num(value: float) -> str:
    if not is_finite_num(value):
        raise ValueError(f"Duration/number must be finite, got {value!r}")
    rounded = round(float(value) + 0.0, 3)
    if rounded == 0:
        return "0"
    return f"{rounded:.3f}".rstrip("0").rstrip(".")


def fmt_hours(value: float) -> str:
    return f"{fmt_num(value)}h"


def hours_between(start: datetime, end: datetime) -> float:
    return (end - start).total_seconds() / 3600.0


def minutes_between(start: datetime, end: datetime) -> float:
    return (end - start).total_seconds() / 60.0


def add_hours(dt: datetime, hours: float) -> datetime:
    if not is_finite_num(hours):
        raise ValueError(f"Hours offset must be finite, got {hours!r}")
    return dt + timedelta(seconds=round(float(hours) * 3600.0, 6))


def now_utc() -> datetime:
    return datetime.now(UTC)


class CliArgumentParser(argparse.ArgumentParser):
    error_exit = 2

    def error(self, message):
        self.exit(self.error_exit, f"error: {message}\n")


def make_parser(prog: str, description: str, error_exit: int = 2) -> CliArgumentParser:
    class _Parser(CliArgumentParser):
        pass

    _Parser.error_exit = error_exit
    return _Parser(prog=prog, description=description)
