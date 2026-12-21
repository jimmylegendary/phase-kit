"""공개 저장소 위생(Public Hygiene) 게이트 시험.

저장소 내 모든 파일(예제·문서·프롬프트·코드 포함)에 실제 호스트 사용자 홈 경로,
Tailscale/CGNAT 대역 내부 IP, 비밀 API 키/토큰이 유입되지 않았는지 검증한다.
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SKIP_DIRS = {".git", ".venv", "__pycache__", ".pytest_cache"}

# bench.py의 B04 유출 탐지 시험용 합성 더미(/home/alice/private)만 예외로 둔다.
ALLOWED_DUMMY_HOMES = {"/home/alice"}

HOST_HOME_RE = re.compile(r"/home/[A-Za-z0-9_.-]+|/Users/[A-Za-z0-9_.-]+")
CGNAT_IP_RE = re.compile(r"\b100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d{1,3}\.\d{1,3}\b")
SECRET_RES = (
    re.compile("gh" + "[opsu]_" + "[A-Za-z0-9]{20,}"),
    re.compile("sk" + "-" + "[A-Za-z0-9]{20,}"),
    re.compile("AK" + "IA" + "[0-9A-Z]{16}"),
    re.compile("BEGIN " + "[A-Z ]*" + "PRIVATE " + "KEY"),
)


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
                violations.append(f"{rel}: 호스트 홈 경로 노출 '{m.group(0)}'")
        for m in CGNAT_IP_RE.finditer(text):
            violations.append(f"{rel}: 내부 CGNAT IP 노출 '{m.group(0)}'")
        for srx in SECRET_RES:
            if srx.search(text):
                violations.append(f"{rel}: 비밀 키 패턴 의심")
    assert not violations, "공개 저장소 위생 위반:\n" + "\n".join(violations)
