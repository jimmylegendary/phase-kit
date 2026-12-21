"""Strict {{placeholder}} renderer for report templates and monitor prompts."""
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
    """Raised when template rendering fails due to missing, extra, or invalid placeholder values."""


def placeholders(text: str) -> list[str]:
    return list(dict.fromkeys(PLACEHOLDER_RE.findall(text)))


def _as_text(key: str, value: Any) -> str:
    if value is None:
        raise TemplateError(f"Empty value (None) for placeholder '{key}' — pass an explicit note such as 'unknown (reason)' rather than None")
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
        problems.append("Missing placeholder values: " + ", ".join(missing))
    if extra and not allow_extra:
        problems.append("Unused extra keys: " + ", ".join(map(str, extra)) + " (pass --allow-extra to permit)")
    if problems:
        raise TemplateError(" / ".join(problems))
    values = {k: _as_text(k, mapping[k]) for k in used}
    return PLACEHOLDER_RE.sub(lambda m: values[m.group(1)], text)


class _Parser(argparse.ArgumentParser):
    def error(self, message: str):
        self.print_usage(sys.stderr)
        sys.stderr.write(f"error: invalid arguments — {message}\n")
        raise SystemExit(EXIT_INPUT)


def _read_template(path: str) -> str:
    try:
        if path == "-":
            return sys.stdin.read()
        return Path(path).read_text(encoding="utf-8")
    except FileNotFoundError:
        raise TemplateError(f"Template file not found: {path}") from None
    except (OSError, UnicodeDecodeError) as e:
        raise TemplateError(f"Could not read template file: {path} ({e})") from None


def _read_json_values(path: str) -> dict[str, Any]:
    try:
        raw = Path(path).read_text(encoding="utf-8")
    except FileNotFoundError:
        raise TemplateError(f"--from-json file not found: {path}") from None
    except (OSError, UnicodeDecodeError) as e:
        raise TemplateError(f"Could not read --from-json file: {path} ({e})") from None
    try:
        data = json.loads(raw)
    except ValueError as e:
        raise TemplateError(f"--from-json file is not valid JSON: {path} ({e})") from None
    if not isinstance(data, dict):
        raise TemplateError(f"--from-json root must be a JSON object: {path}")
    return data


def _parse_pairs(pairs: list[str]) -> dict[str, str]:
    out: dict[str, str] = {}
    for p in pairs:
        if "=" not in p:
            raise TemplateError(f"Expected key=value pair, got: {p}")
        k, v = p.split("=", 1)
        if not KEY_RE.fullmatch(k):
            raise TemplateError(f"Invalid placeholder key name (expected [a-z0-9_]+): {k}")
        out[k] = v
    return out


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError, OSError):
            pass
    ap = _Parser(
        prog="python -m phase_kit.render",
        description="Fill {{name}} placeholders in a template and write to stdout. Exit 0 on success, 3 on input error.",
    )
    ap.add_argument("template", help="Path to template file ('-' for stdin)")
    ap.add_argument("pairs", nargs="*", help="key=value pairs")
    ap.add_argument("--from-json", dest="from_json", help="JSON object file containing key/value pairs")
    ap.add_argument("--allow-extra", action="store_true", help="Allow extra keys not present in the template")
    ap.add_argument("--list", action="store_true", help="List placeholder names in the template one per line without rendering")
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
        sys.stderr.write(f"error: {e}\n")
        return EXIT_INPUT
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
