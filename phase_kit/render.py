"""{{이름}} 자리표 채우기 — 보고 양식·감시 프롬프트 렌더링 도구."""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any, Mapping

EXIT_OK = 0
EXIT_INPUT = 3

PLACEHOLDER_RE = re.compile(r"\{\{([a-z0-9_]+)\}\}")
KEY_RE = re.compile(r"[a-z0-9_]+")


class TemplateError(ValueError):
    """채우기 오류(한국어)."""


def placeholders(text: str) -> list[str]:
    return list(dict.fromkeys(PLACEHOLDER_RE.findall(text)))


def _as_text(key: str, value: Any) -> str:
    if value is None:
        raise TemplateError(f"값이 비어 있습니다(None): {key} — 모르는 값은 지어내지 말고 '모름(이유)'처럼 글로 적어 주세요")
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    return json.dumps(value, ensure_ascii=False)


def fill(text: str, mapping: Mapping[str, Any], allow_extra: bool = False) -> str:
    used = placeholders(text)
    missing = [k for k in used if k not in mapping]
    extra = [k for k in mapping if k not in used]
    problems = []
    if missing:
        problems.append("빠진 값이 있습니다: " + ", ".join(missing) + " — 템플릿의 자리표에 값을 주세요")
    if extra and not allow_extra:
        problems.append("쓰지 않는 값이 있습니다: " + ", ".join(map(str, extra)) + " — 템플릿에 없는 이름입니다(--allow-extra로 허용)")
    if problems:
        raise TemplateError(" / ".join(problems))
    values = {k: _as_text(k, mapping[k]) for k in used}
    return PLACEHOLDER_RE.sub(lambda m: values[m.group(1)], text)


class _Parser(argparse.ArgumentParser):
    def error(self, message: str):
        self.print_usage(sys.stderr)
        sys.stderr.write(f"오류: 인자가 잘못됐습니다 — {message}\n")
        raise SystemExit(EXIT_INPUT)


def _read_template(path: str) -> str:
    try:
        if path == "-":
            return sys.stdin.read()
        return Path(path).read_text(encoding="utf-8")
    except FileNotFoundError:
        raise TemplateError(f"템플릿 파일이 없습니다: {path}") from None
    except (OSError, UnicodeDecodeError) as e:
        raise TemplateError(f"템플릿을 읽을 수 없습니다: {path} ({e})") from None


def _read_json_values(path: str) -> dict[str, Any]:
    try:
        raw = Path(path).read_text(encoding="utf-8")
    except FileNotFoundError:
        raise TemplateError(f"--from-json 파일이 없습니다: {path}") from None
    except (OSError, UnicodeDecodeError) as e:
        raise TemplateError(f"--from-json 파일을 읽을 수 없습니다: {path} ({e})") from None
    try:
        data = json.loads(raw)
    except ValueError as e:
        raise TemplateError(f"--from-json 파일이 JSON이 아닙니다: {path} ({e})") from None
    if not isinstance(data, dict):
        raise TemplateError(f"--from-json 파일은 JSON 객체여야 합니다(키: 값): {path}")
    return data


def _parse_pairs(pairs: list[str]) -> dict[str, str]:
    out: dict[str, str] = {}
    for p in pairs:
        if "=" not in p:
            raise TemplateError(f"key=value 꼴이 아닙니다: {p}")
        k, v = p.split("=", 1)
        if not KEY_RE.fullmatch(k):
            raise TemplateError(f"키 이름이 형식([a-z0-9_]+)이 아닙니다: {k}")
        out[k] = v
    return out


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError, OSError):
            pass
    ap = _Parser(prog="python -m phase_kit.render",
                 description="템플릿의 {{이름}} 자리표를 채워 stdout에 쓴다. 종료 0 성공 · 3 입력 오류.")
    ap.add_argument("template", help="템플릿 파일 경로(-는 표준입력)")
    ap.add_argument("pairs", nargs="*", help="key=value (여러 개)")
    ap.add_argument("--from-json", dest="from_json", help="값을 담은 JSON 객체 파일")
    ap.add_argument("--allow-extra", action="store_true", help="템플릿에 없는 키가 있어도 오류로 보지 않음")
    ap.add_argument("--list", action="store_true", help="채우지 않고 템플릿의 자리표 이름만 한 줄씩 씀")
    args = ap.parse_intermixed_args(argv)
    try:
        text = _read_template(args.template)
        if args.list:
            sys.stdout.write("".join(name + "\n" for name in placeholders(text)))
            return EXIT_OK
        values: dict[str, Any] = {}
        if args.from_json:
            values.update(_read_json_values(args.from_json))
        values.update(_parse_pairs(args.pairs))
        sys.stdout.write(fill(text, values, allow_extra=args.allow_extra))
    except TemplateError as e:
        sys.stderr.write(f"오류: {e}\n")
        return EXIT_INPUT
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
