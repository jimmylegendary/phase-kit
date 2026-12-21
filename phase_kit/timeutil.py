"""Timestamp utilities and shared CLI argument parser helpers."""
from __future__ import annotations

import argparse
from datetime import date, datetime, timedelta, timezone

KST = timezone(timedelta(hours=9), "KST")
UTC = timezone.utc


class TimeError(ValueError):
    """Raised when parsing an ISO 8601 timestamp or duration fails."""


def parse_iso(value, field: str = "timestamp") -> datetime:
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


def to_kst(dt: datetime) -> datetime:
    return dt.astimezone(KST)


def fmt_iso_kst(dt: datetime) -> str:
    return to_kst(dt).replace(microsecond=0).isoformat()


def fmt_human(dt: datetime | None) -> str:
    if dt is None:
        return "-"
    return to_kst(dt).strftime("%m-%d %H:%M")


def fmt_num(value: float) -> str:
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
    return dt + timedelta(seconds=round(hours * 3600.0, 6))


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
