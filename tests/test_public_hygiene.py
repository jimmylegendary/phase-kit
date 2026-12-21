"""Public repository hygiene and English-only distribution gate tests.

Verifies across every repository file:
1. Zero leaked host user home paths, internal CGNAT/Tailscale IPs, or secret API key/token patterns.
2. Every file other than README.ko.md (the localized Korean README) is strictly written in English
   (including comments, docstrings, templates, YAML packs, and scripts).
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SKIP_DIRS = {".git", ".venv", "__pycache__", ".pytest_cache"}

# Synthetic dummy path used exclusively inside bench.py B04 leak-detection test.
ALLOWED_DUMMY_HOMES = {"/home/alice"}

HOST_HOME_RE = re.compile(r"/home/[A-Za-z0-9_.-]+|/Users/[A-Za-z0-9_.-]+")
CGNAT_IP_RE = re.compile(r"\b100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d{1,3}\.\d{1,3}\b")
SECRET_RES = (
    re.compile("gh" + "[opsu]_" + "[A-Za-z0-9]{20,}"),
    re.compile("sk" + "-" + "[A-Za-z0-9]{20,}"),
    re.compile("AK" + "IA" + "[0-9A-Z]{16}"),
    re.compile("BEGIN " + "[A-Z ]*" + "PRIVATE " + "KEY"),
)

# Blocks Hangul syllables/jamo and CJK ideographs outside localized documentation (README.ko.md).
NON_ENGLISH_CJK_HANGUL_RE = re.compile(
    r"[\u1100-\u11FF\u3040-\u30FF\u3130-\u318F\u4E00-\u9FFF\uA960-\uA97F\uAC00-\uD7AF\uD7B0-\uD7FF]"
)
LOCALIZED_DOC_ALLOWLIST = {"README.ko.md"}


def _iter_repo_files() -> list[Path]:
    out: list[Path] = []
    for p in sorted(ROOT.rglob("*")):
        if any(part in SKIP_DIRS for part in p.parts):
            continue
        if p.is_file():
            out.append(p)
    return out


def test_public_repo_contains_no_host_paths_cgnat_ips_or_secrets():
    violations: list[str] = []
    for fp in _iter_repo_files():
        rel = fp.relative_to(ROOT).as_posix()
        if rel == "tests/test_public_hygiene.py":
            continue
        text = fp.read_text(encoding="utf-8", errors="ignore")
        for m in HOST_HOME_RE.finditer(text):
            if m.group(0) not in ALLOWED_DUMMY_HOMES:
                violations.append(f"{rel}: host home path leaked '{m.group(0)}'")
        for m in CGNAT_IP_RE.finditer(text):
            violations.append(f"{rel}: internal CGNAT IP leaked '{m.group(0)}'")
        for srx in SECRET_RES:
            if srx.search(text):
                violations.append(f"{rel}: potential secret token pattern detected")
    assert not violations, "Public hygiene violations detected:\n" + "\n".join(violations)


def test_english_only_outside_korean_readme():
    violations: list[str] = []
    for fp in _iter_repo_files():
        rel = fp.relative_to(ROOT).as_posix()
        if rel in LOCALIZED_DOC_ALLOWLIST:
            continue
        text = fp.read_text(encoding="utf-8", errors="ignore")
        for lineno, line in enumerate(text.splitlines(), 1):
            m = NON_ENGLISH_CJK_HANGUL_RE.search(line)
            if m:
                violations.append(f"{rel}:{lineno}: non-English character {m.group(0)!r} in {line.strip()[:80]!r}")
                break
    assert not violations, "Non-English text detected outside README.ko.md:\n" + "\n".join(violations)
