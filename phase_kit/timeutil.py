"""시간 도우미와 한국어 CLI 공통 파서."""
from __future__ import annotations

import argparse
import re
from datetime import date, datetime, timedelta, timezone

KST = timezone(timedelta(hours=9), "KST")
UTC = timezone.utc


class TimeError(ValueError):
    """시각·시간 수 해석 실패(한국어 메시지)."""


def parse_iso(value, field: str = "시각") -> datetime:
    if isinstance(value, datetime):
        if value.tzinfo is None:
            raise TimeError(f"{field}: 시간대가 없는 시각입니다 — +09:00 또는 Z를 붙이세요 ({value.isoformat()})")
        return value
    if isinstance(value, date):
        raise TimeError(f"{field}: 날짜만 있고 시각이 없습니다 ({value.isoformat()})")
    if not isinstance(value, str) or not value.strip():
        raise TimeError(f"{field}: ISO 8601 시각 문자열이어야 합니다 (받은 값: {value!r})")
    text = value.strip()
    try:
        parsed = datetime.fromisoformat(text.replace("z", "Z"))
    except ValueError:
        raise TimeError(f"{field}: ISO 8601 시각이 아닙니다 ({text})") from None
    if parsed.tzinfo is None:
        raise TimeError(f"{field}: 시간대가 없는 시각입니다 — +09:00 또는 Z를 붙이세요 ({text})")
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


_ERROR_PATTERNS = [
    (re.compile(r"^the following arguments are required: (.+)$"), r"필요한 인자가 없습니다: \1"),
    (re.compile(r"^unrecognized arguments: (.+)$"), r"알 수 없는 인자입니다: \1"),
    (re.compile(r"^argument (.+): expected one argument$"), r"\1 값이 필요합니다"),
    (re.compile(r"^argument (.+): invalid choice: (.+?) \(choose from (.+)\)$"), r"\1 값 \2은(는) 고를 수 없습니다 (가능: \3)"),
    (re.compile(r"^argument (.+): invalid (\w+) value: (.+)$"), r"\1 값 형식이 올바르지 않습니다: \3"),
    (re.compile(r"^argument (.+): not allowed with argument (.+)$"), r"\1은(는) \2와 함께 쓸 수 없습니다"),
]


def translate_argparse_error(message: str) -> str:
    for pattern, repl in _ERROR_PATTERNS:
        if pattern.match(message):
            return pattern.sub(repl, message)
    return f"인자 오류: {message}"


class _KoHelpFormatter(argparse.HelpFormatter):
    def add_usage(self, usage, actions, groups, prefix=None):
        if prefix is None:
            prefix = "사용법: "
        super().add_usage(usage, actions, groups, prefix)


class KoArgumentParser(argparse.ArgumentParser):
    error_exit = 2

    def __init__(self, *args, **kwargs):
        kwargs.setdefault("formatter_class", _KoHelpFormatter)
        kwargs["add_help"] = False
        super().__init__(*args, **kwargs)
        self._positionals.title = "위치 인자"
        self._optionals.title = "옵션"
        self.add_argument("-h", "--help", action="help", default=argparse.SUPPRESS,
                          help="이 도움말을 보이고 끝낸다")

    def error(self, message):
        self.exit(self.error_exit, f"오류: {translate_argparse_error(message)}\n")


def make_parser(prog: str, description: str, error_exit: int = 2) -> KoArgumentParser:
    class _Parser(KoArgumentParser):
        pass

    _Parser.error_exit = error_exit
    return _Parser(prog=prog, description=description)
