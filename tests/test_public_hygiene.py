"""Public repository hygiene and English-only distribution gate tests.

Uses the exact same hygiene scanner (`phase_kit.guards`) enforced at runtime so repository checks
and live `visibility: public` guards never drift apart.

Verifies across every repository file:
1. Zero leaked Linux/macOS host user home paths, private/CGNAT IPs, or secret API key/token patterns.
2. Every file other than README.ko.md (the localized Korean README) contains zero Hangul or CJK characters
   across code, comments, docstrings, templates, YAML packs, and scripts.
"""
from __future__ import annotations

import re
from pathlib import Path

from phase_kit import guards, schema

ROOT = Path(__file__).resolve().parent.parent
SKIP_DIRS = {".git", ".venv", "__pycache__", ".pytest_cache"}

# Synthetic dummy paths and RFC1918 test fixtures used inside bench.py and tests/test_audit_hardening.py
ALLOWED_DUMMY_HOMES = {"/home/alice", "/Users/bob"}
TEST_FIXTURE_FILES_WITH_DUMMY_IPS = {"phase_kit/bench.py", "tests/test_audit_hardening.py"}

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
    strict_cfg = schema.PublicLeakGuardConfig(forbid_host_home=True, forbid_private_ips=True)
    no_private_ip_cfg = schema.PublicLeakGuardConfig(forbid_host_home=True, forbid_private_ips=False)

    for fp in _iter_repo_files():
        rel = fp.relative_to(ROOT).as_posix()
        if rel == "tests/test_public_hygiene.py":
            continue
        text = fp.read_text(encoding="utf-8", errors="ignore")
        cfg = no_private_ip_cfg if rel in TEST_FIXTURE_FILES_WITH_DUMMY_IPS else strict_cfg
        for reason in guards.scan_text_for_public_leaks(text, cfg, allowed_dummy_homes=ALLOWED_DUMMY_HOMES):
            violations.append(f"{rel}: {reason}")
        # Always block CGNAT / Tailscale 100.64.0.0/10 even in test fixtures
        for m in guards.CGNAT_IP_RE.finditer(text):
            violations.append(f"{rel}: internal CGNAT IP leaked '{m.group(0)}'")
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
