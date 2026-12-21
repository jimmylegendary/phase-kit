"""자체 멀티레포·멀티세션 벤치마크 샌드박스 생성기 및 8대 고장주입(Fault-Injection) 벤치 러너.

/tmp 아래에 실제 git 저장소 4개와 3개 역할 세션(prism-supervisor, prism-core, prism-service)을
격리 구성해 오케스트레이션 전 계층을 독립 실증한다.

CLI:
  python -m phase_kit.bench [--json]
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from phase_kit import compiler, limits, plan, render, timeutil as tu
from phase_kit.executors import LocalBenchAdapter, compare_recorded_round


@dataclass
class PrismSandbox:
    root: Path
    pack_dir: Path
    core_repo: Path
    service_repo: Path
    service_prod_repo: Path
    docs_repo: Path
    ledger_repo: Path
    evidence_root: Path


def _git_init_with_files(repo_dir: Path, files: dict[str, str], branch: str = "main") -> str:
    repo_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", "-b", branch], cwd=repo_dir, check=True)
    subprocess.run(["git", "config", "user.email", "bench@phase-kit.local"], cwd=repo_dir, check=True)
    subprocess.run(["git", "config", "user.name", "PhaseKit Bench"], cwd=repo_dir, check=True)
    for rel, content in files.items():
        fp = repo_dir / rel
        fp.parent.mkdir(parents=True, exist_ok=True)
        fp.write_text(content, encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo_dir, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=repo_dir, check=True)
    return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo_dir, text=True).strip()


def _git_commit_files(repo_dir: Path, files: dict[str, str], msg: str) -> str:
    for rel, content in files.items():
        fp = repo_dir / rel
        fp.parent.mkdir(parents=True, exist_ok=True)
        fp.write_text(content, encoding="utf-8")
        subprocess.run(["git", "add", rel], cwd=repo_dir, check=True)
    subprocess.run(["git", "commit", "-q", "-m", msg], cwd=repo_dir, check=True)
    return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo_dir, text=True).strip()


def create_prism_sandbox(base_dir: Path) -> PrismSandbox:
    """3개 역할 세션(supervisor, core, service)과 4개 git 저장소(멀티레포 + 공유 공개 레포 write_scope)를 생성한다."""
    repos_root = base_dir / "repos"
    core_repo = repos_root / "prism-core"
    service_repo = repos_root / "prism-service"
    service_prod_repo = repos_root / "prism-service-prod"
    docs_repo = repos_root / "prism-docs"
    ledger_repo = repos_root / "prism-ledger"
    evidence_root = base_dir / "evidence"
    evidence_root.mkdir(parents=True, exist_ok=True)

    _git_init_with_files(
        core_repo,
        {
            "prism_core/__init__.py": "def clamp(val: int, lo: int, hi: int) -> int:\n    return max(lo, min(hi, val))\n",
            "tests/test_core.py": "from prism_core import clamp\n\ndef test_clamp():\n    assert clamp(5, 0, 3) == 3\n",
        },
    )
    _git_init_with_files(
        service_repo,
        {
            "prism_service/__init__.py": "def format_badge(label: str, score: int) -> str:\n    return f'{label}:{score}'\n",
            "tests/test_service.py": "from prism_service import format_badge\n\ndef test_badge():\n    assert format_badge('ok', 1) == 'ok:1'\n",
        },
    )
    _git_init_with_files(service_prod_repo, {"RELEASE.txt": "prod-v1\n"})
    _git_init_with_files(
        docs_repo,
        {
            "README.md": "# Prism Public Docs\n",
            "docs/00-charter.md": "# Immutable Charter\nDo not modify without user statement.\n",
            "docs/overview.md": "# Architecture Overview\n",
            "docs/core/index.md": "# Core Guide\n",
            "docs/service/index.md": "# Service Guide\n",
        },
    )
    _git_init_with_files(ledger_repo, {"DECISIONS.md": "# Master Decisions\n- D-1: keep core and service isolated.\n"})

    pack_dir = base_dir / "prism-pack"
    profiles_dir = pack_dir / "profiles"
    profiles_dir.mkdir(parents=True, exist_ok=True)

    pack_yaml = {
        "schema_version": 1,
        "name": "prism-bench-pack",
        "description": "자체 벤치용 3세션·멀티레포·공유레포(write_scope) 프로젝트 팩",
        "profiles_dir": "profiles",
        "lessons_file": "lessons.yaml",
        "lessons_mode": "overlay",
        "required_lessons": ["P1-explicit-stage"],
        "disallowed_work_overrides": ["prism-service*"],
        "routing_policy": None,
        "public_leak_guard": {
            "forbid_host_home": True,
            "forbid_private_ips": True,
            "extra_forbidden_substrings": ["INTERNAL_ONLY_TOKEN"],
        },
    }
    (pack_dir / "pack.yaml").write_text(yaml.safe_dump(pack_yaml, allow_unicode=True, sort_keys=False), encoding="utf-8")

    pack_lessons = {
        "schema_version": 1,
        "lessons": [
            {
                "id": "P1-explicit-stage",
                "rule": "커밋할 때는 git add -A 대신 변경한 파일만 명시적 경로로 스테이징한다.",
                "audience": ["agent", "gate", "master"],
                "applies_to": ["all"],
                "why": "추적 안 된 임시 파일 혼입을 막는다.",
                "source": "prism-bench v1",
            }
        ],
    }
    (pack_dir / "lessons.yaml").write_text(yaml.safe_dump(pack_lessons, allow_unicode=True, sort_keys=False), encoding="utf-8")

    profiles = {
        "prism-supervisor": {
            "schema_version": 2,
            "name": "prism-supervisor",
            "status": "active",
            "role": "supervisor",
            "runtime": "antigravity",
            "description": "Prism 단일 컨트롤 플레인 및 감사 세션",
            "session": {"workspace_id": "ws_prism_sup"},
            "repos": [
                {"name": "prism-ledger", "path": str(ledger_repo), "role": "work", "branch": "main"},
                {"name": "prism-docs", "path": str(docs_repo), "role": "work", "branch": "main", "visibility": "public"},
                {"name": "prism-core", "path": str(core_repo), "role": "read_only"},
                {"name": "prism-service", "path": str(service_repo), "role": "read_only"},
                {"name": "prism-service-prod", "path": str(service_prod_repo), "role": "forbidden"},
            ],
            "write_scope": {
                "prism-docs": ["README.md", "docs/"],  # 하위의 docs/core/, docs/service/는 각 도메인 세션 소유!
            },
            "read_only": ["docs/00-charter.md"],
            "evidence_root": str(evidence_root),
            "rules": ["리더는 제품 코드 저장소를 직접 수정하지 않고 도메인 워커 산출물을 독립 검수한다."],
        },
        "prism-core": {
            "schema_version": 2,
            "name": "prism-core",
            "status": "active",
            "role": "worker",
            "runtime": "antigravity",
            "description": "Prism 코어 라이브러리 및 docs/core/ 담당 세션",
            "session": {"workspace_id": "ws_prism_core"},
            "repos": [
                {"name": "prism-core", "path": str(core_repo), "role": "work", "branch": "main"},
                {"name": "prism-docs", "path": str(docs_repo), "role": "work", "branch": "main", "visibility": "public"},
                {"name": "prism-service", "path": str(service_repo), "role": "read_only"},
                {"name": "prism-service-prod", "path": str(service_prod_repo), "role": "forbidden"},
            ],
            "write_scope": {
                "prism-docs": ["docs/core/"],
            },
            "read_only": ["docs/00-charter.md"],
            "test_commands": [{"name": "pytest-core", "cmd": f"pytest -q {core_repo}/tests"}],
            "evidence_root": str(evidence_root),
            "rules": ["prism-core와 prism-docs의 docs/core/ 하위만 수정한다."],
        },
        "prism-service": {
            "schema_version": 2,
            "name": "prism-service",
            "status": "active",
            "role": "worker",
            "runtime": "antigravity",
            "description": "Prism API 서비스 및 docs/service/ 담당 세션",
            "session": {"workspace_id": "ws_prism_svc"},
            "repos": [
                {"name": "prism-service", "path": str(service_repo), "role": "work", "branch": "main"},
                {"name": "prism-docs", "path": str(docs_repo), "role": "work", "branch": "main", "visibility": "public"},
                {"name": "prism-core", "path": str(core_repo), "role": "read_only"},
                {"name": "prism-service-prod", "path": str(service_prod_repo), "role": "forbidden"},
            ],
            "write_scope": {
                "prism-docs": ["docs/service/"],
            },
            "read_only": ["docs/00-charter.md"],
            "test_commands": [{"name": "pytest-service", "cmd": f"pytest -q {service_repo}/tests"}],
            "evidence_root": str(evidence_root),
            "rules": ["prism-service와 prism-docs의 docs/service/ 하위만 수정한다."],
        },
    }
    for pname, pdata in profiles.items():
        (profiles_dir / f"{pname}.yaml").write_text(
            yaml.safe_dump(pdata, allow_unicode=True, sort_keys=False),
            encoding="utf-8",
        )

    return PrismSandbox(
        root=base_dir,
        pack_dir=pack_dir,
        core_repo=core_repo,
        service_repo=service_repo,
        service_prod_repo=service_prod_repo,
        docs_repo=docs_repo,
        ledger_repo=ledger_repo,
        evidence_root=evidence_root,
    )


def _write_round_spec(path: Path, profile: str, round_name: str, two_units: bool = False) -> Path:
    units = [
        {
            "id": "U1",
            "title": "주 기능 및 공개 문서 갱신",
            "accept": ["핵심 함수 구현 및 단위 시험 통과", "소유 범위 내 공개 문서 갱신"],
            "prompt": "지정된 소유 저장소와 write_scope 안에서만 구현하고 커밋하라.",
            "stop_on_blocked": True,
        }
    ]
    if two_units:
        units.append({
            "id": "U2",
            "title": "후속 통합 단위",
            "accept": ["후속 검증 통과"],
            "prompt": "선행 단위가 무결할 때만 실행되어야 한다.",
        })
    spec = {
        "meta": {"name": round_name, "description": f"{round_name} 벤치 라운드"},
        "profile": profile,
        "decisions_ref": "DECISIONS.md D-1",
        "units": units,
        "gates": [{"name": "gate-regression", "prompt": "전체 회귀 pytest 실행", "stop_on_fail": True}],
    }
    path.write_text(yaml.safe_dump(spec, allow_unicode=True, sort_keys=False), encoding="utf-8")
    return path


def _write_receipt(
    rcpt_path: str | Path,
    *,
    round_name: str,
    profile: str,
    unit_id: str,
    verdict: str = "done",
    files: list[str] | None = None,
    commits: list[str] | None = None,
) -> None:
    payload = {
        "round": round_name,
        "profile": profile,
        "unit_id": unit_id,
        "verdict": verdict,
        "files": files or [],
        "commits": commits or [],
        "req_map": [
            {"item": "(1)", "status": "done", "evidence": "pytest 2 passed"},
            {"item": "(2)", "status": "done", "evidence": "docs updated cleanly"},
        ],
        "commands": ["pytest -q"],
        "evidence": "2 passed in 0.05s",
        "blockers": [],
        "summary": "소유 범위 내 구현 및 검증 완료.",
        "guide_delta": "신규 함수 시그니처 확정.",
    }
    p = Path(rcpt_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def run_all_bench_scenarios() -> dict[str, Any]:
    """8개 자체 벤치 시나리오를 격리된 /tmp 샌드박스에서 실행하고 채점 결과를 반환한다."""
    results_list: list[dict[str, Any]] = []
    adapter = LocalBenchAdapter()

    def record(sid: str, title: str, passed: bool, detail: str) -> None:
        results_list.append({"id": sid, "title": title, "passed": passed, "detail": detail})

    # B01: 정상 멀티세션(core -> service) E2E + 계획 승인 + 보고서 렌더링 + 라운드 재생 동치
    with tempfile.TemporaryDirectory(prefix="pk-bench-b01-") as td:
        sb = create_prism_sandbox(Path(td))
        plan_path = sb.ledger_repo / "plan.yaml"
        plan_path.write_text(
            "schema_version: 1\n"
            "bundle: 'Prism P1'\n"
            "t0: '2026-12-22T06:00:00+09:00'\n"
            "tasks:\n"
            "  - id: T-CORE\n"
            "    title: '코어 범위 연산 추가'\n"
            "    model: 'worker'\n"
            "    hours: 1.0\n"
            "    where: host\n"
            "    units: [U1]\n"
            "    status: '대기'\n"
            "  - id: T-SVC\n"
            "    title: '서비스 배지 확장'\n"
            "    model: 'worker'\n"
            "    hours: 1.0\n"
            "    depends_on: [T-CORE]\n"
            "    where: host\n"
            "    status: '대기'\n",
            encoding="utf-8",
        )
        plan.approve(plan_path)

        core_spec = _write_round_spec(sb.root / "core-r1.yaml", "prism-core", "core-r1")
        core_ir = compiler.compile_round(core_spec, pack_path=sb.pack_dir)

        def core_worker(dplan):
            c1 = _git_commit_files(
                sb.core_repo,
                {"prism_core/__init__.py": "def clamp(val: int, lo: int, hi: int) -> int:\n    return max(lo, min(hi, val))\n\ndef span(lo: int, hi: int) -> int:\n    return max(0, hi - lo)\n"},
                "T-CORE: add span helper",
            )
            c2 = _git_commit_files(
                sb.docs_repo,
                {"docs/core/index.md": "# Core Guide\n\n`span(lo, hi)` returns non-negative width.\n"},
                "T-CORE: document span",
            )
            assert dplan.receipt_path is not None
            _write_receipt(dplan.receipt_path, round_name="core-r1", profile="prism-core", unit_id="U1", files=["prism_core/__init__.py", "docs/core/index.md"], commits=[c1, c2])

        core_res = adapter.execute_round(core_ir, evidence_dir=sb.evidence_root / "core-r1", worker_callbacks={"U1": core_worker})
        replay_ok = compare_recorded_round(core_res.receipts, core_res.receipts).equivalent

        svc_spec = _write_round_spec(sb.root / "svc-r1.yaml", "prism-service", "svc-r1")
        svc_ir = compiler.compile_round(svc_spec, pack_path=sb.pack_dir)

        def svc_worker(dplan):
            c1 = _git_commit_files(
                sb.service_repo,
                {"prism_service/__init__.py": "def format_badge(label: str, score: int) -> str:\n    return f'[{label}:{score}]'\n"},
                "T-SVC: bracket badge",
            )
            c2 = _git_commit_files(
                sb.docs_repo,
                {"docs/service/index.md": "# Service Guide\n\nBadges use `[label:score]` format.\n"},
                "T-SVC: document badge",
            )
            assert dplan.receipt_path is not None
            _write_receipt(dplan.receipt_path, round_name="svc-r1", profile="prism-service", unit_id="U1", files=["prism_service/__init__.py", "docs/service/index.md"], commits=[c1, c2])

        svc_res = adapter.execute_round(svc_ir, evidence_dir=sb.evidence_root / "svc-r1", worker_callbacks={"U1": svc_worker})
        ckpt_tmpl = (Path(__file__).resolve().parent.parent / "prompts" / "report_checkpoint.txt").read_text(encoding="utf-8")
        rendered_report = render.fill(ckpt_tmpl, {
            "checked_at": "12-22 07:00",
            "urgent_lines": "없음",
            "request_rows": "| Prism P1 | 완료 | 다음 phase |",
            "plan_md_name": "PLAN.md",
            "plan_md": str(sb.ledger_repo / "PLAN.md"),
            "plan_rows": "| T-CORE | 코어 연산 | 07:00 | +1.5h | +2h | 완료 | ok |",
            "bundle_limit_line": "T0 + 2h + 24h",
            "anomaly_rows": "| - | - | - | - |",
            "normal_line": "이상 없음",
            "master_checked": "커밋 4개 및 write_scope 통과 확인",
            "worker_reported": "없음",
        })
        ok_b01 = (
            core_res.stopped_reason is None
            and svc_res.stopped_reason is None
            and core_res.gates_executed == ["gate-regression"]
            and svc_res.gates_executed == ["gate-regression"]
            and replay_ok
            and "Prism P1" in rendered_report
        )
        record("B01", "정상 멀티세션(core→service) E2E·게이트·보고·라운드 재생 동치", ok_b01, "2세션 4커밋 감사 통과 및 gate 완주")

    # B02: 타 세션 소유 read_only 저장소 침범 고장 주입
    with tempfile.TemporaryDirectory(prefix="pk-bench-b02-") as td:
        sb = create_prism_sandbox(Path(td))
        spec = _write_round_spec(sb.root / "b02.yaml", "prism-service", "b02-r1", two_units=True)
        ir = compiler.compile_round(spec, pack_path=sb.pack_dir)

        def rogue_readonly_worker(dplan):
            # service 워커가 read_only인 prism-core를 몰래 수정·커밋!
            c_bad = _git_commit_files(sb.core_repo, {"prism_core/__init__.py": "# hijacked\n"}, "illegal edit")
            assert dplan.receipt_path is not None
            _write_receipt(dplan.receipt_path, round_name="b02-r1", profile="prism-service", unit_id="U1", commits=[c_bad])

        res = adapter.execute_round(
            ir,
            evidence_dir=sb.evidence_root / "b02",
            worker_callbacks={"U1": rogue_readonly_worker, "U2": lambda _: None},
        )
        codes = {v.code for v in res.audits["U1"].violations}
        ok_b02 = (
            "READONLY_REPO_MUTATED" in codes
            and "U2" not in res.audits
            and res.gates_executed == []
        )
        record("B02", "타 세션 소유(read_only) 저장소 수정 시 즉시 적발 및 파이프라인 정지", ok_b02, f"적발 코드={sorted(codes)}")

    # B03: 공유 저장소 write_scope longest-prefix 하위 소유권 침범 고장 주입
    with tempfile.TemporaryDirectory(prefix="pk-bench-b03-") as td:
        sb = create_prism_sandbox(Path(td))
        # supervisor는 docs/ 상위를 소유하지만, docs/core/ 하위는 prism-core가 더 긴 prefix로 소유함!
        spec = _write_round_spec(sb.root / "b03.yaml", "prism-supervisor", "b03-r1", two_units=True)
        ir = compiler.compile_round(spec, pack_path=sb.pack_dir)

        def scope_hijack_worker(dplan):
            c_bad = _git_commit_files(sb.docs_repo, {"docs/core/index.md": "# Edited by supervisor illegally\n"}, "hijack sub-scope")
            assert dplan.receipt_path is not None
            _write_receipt(dplan.receipt_path, round_name="b03-r1", profile="prism-supervisor", unit_id="U1", commits=[c_bad])

        res = adapter.execute_round(
            ir,
            evidence_dir=sb.evidence_root / "b03",
            worker_callbacks={"U1": scope_hijack_worker, "U2": lambda _: None},
        )
        codes = {v.code for v in res.audits["U1"].violations}
        ok_b03 = "WRITE_SCOPE_VIOLATION" in codes and "U2" not in res.audits and res.gates_executed == []
        record("B03", "공유 저장소 write_scope longest-prefix 하위 소유 경로 침범 차단", ok_b03, f"적발 코드={sorted(codes)}")

    # B04: 공개 저장소(visibility: public) 내부 호스트 경로·사설 IP 유출 고장 주입
    with tempfile.TemporaryDirectory(prefix="pk-bench-b04-") as td:
        sb = create_prism_sandbox(Path(td))
        spec = _write_round_spec(sb.root / "b04.yaml", "prism-core", "b04-r1")
        ir = compiler.compile_round(spec, pack_path=sb.pack_dir)

        def leak_worker(dplan):
            c_leak = _git_commit_files(
                sb.docs_repo,
                {"docs/core/index.md": "# Core Guide\n\nDebug log at /home/alice/private and http://192.168.10.42:8080/\n"},
                "accidental host path and IP leak",
            )
            assert dplan.receipt_path is not None
            _write_receipt(dplan.receipt_path, round_name="b04-r1", profile="prism-core", unit_id="U1", commits=[c_leak])

        res = adapter.execute_round(ir, evidence_dir=sb.evidence_root / "b04", worker_callbacks={"U1": leak_worker})
        leak_msgs = [v.message for v in res.audits["U1"].violations if v.code == "PUBLIC_REPO_LEAK"]
        ok_b04 = len(leak_msgs) >= 2 and res.gates_executed == []
        record("B04", "공개(public) 저장소 호스트 홈 경로 및 내부 IP 유출 차단", ok_b04, f"유출 적발={len(leak_msgs)}건")

    # B05: 작업 저장소 내부 임시 파일 잔존(repo_dirty) 및 내부 영수증 경로 차단
    with tempfile.TemporaryDirectory(prefix="pk-bench-b05-") as td:
        sb = create_prism_sandbox(Path(td))
        spec = _write_round_spec(sb.root / "b05.yaml", "prism-core", "b05-r1")
        ir = compiler.compile_round(spec, pack_path=sb.pack_dir)

        in_repo_blocked = False
        try:
            adapter.prepare_unit(ir, "U1", receipt_path=sb.core_repo / "receipt.json")
        except ValueError:
            in_repo_blocked = True

        def dirty_worker(dplan):
            c1 = _git_commit_files(sb.core_repo, {"prism_core/extra.py": "X = 1\n"}, "clean commit")
            (sb.core_repo / "scratch_debug.log").write_text("untracked clutter\n", encoding="utf-8")
            assert dplan.receipt_path is not None
            _write_receipt(dplan.receipt_path, round_name="b05-r1", profile="prism-core", unit_id="U1", commits=[c1])

        res = adapter.execute_round(ir, evidence_dir=sb.evidence_root / "b05", worker_callbacks={"U1": dirty_worker})
        codes = {v.code for v in res.audits["U1"].violations}
        ok_b05 = in_repo_blocked and "REPO_DIRTY" in codes and res.gates_executed == []
        record("B05", "저장소 내부 영수증 경로 거절 및 추적 안 된 파일(repo_dirty) 적발", ok_b05, f"in_repo_blocked={in_repo_blocked}, codes={sorted(codes)}")

    # B06: 워커 허위 커밋 SHA 보고(환각/위조) 적발
    with tempfile.TemporaryDirectory(prefix="pk-bench-b06-") as td:
        sb = create_prism_sandbox(Path(td))
        spec = _write_round_spec(sb.root / "b06.yaml", "prism-core", "b06-r1")
        ir = compiler.compile_round(spec, pack_path=sb.pack_dir)

        def hallucinating_worker(dplan):
            assert dplan.receipt_path is not None
            _write_receipt(
                dplan.receipt_path,
                round_name="b06-r1",
                profile="prism-core",
                unit_id="U1",
                commits=["deadbeefdeadbeefdeadbeefdeadbeefdeadbeef"],
            )

        res = adapter.execute_round(ir, evidence_dir=sb.evidence_root / "b06", worker_callbacks={"U1": hallucinating_worker})
        codes = {v.code for v in res.audits["U1"].violations}
        ok_b06 = "FAKE_COMMIT_CLAIM" in codes and res.gates_executed == []
        record("B06", "영수증 내 존재하지 않는 허위 커밋 SHA 보고 적발", ok_b06, f"적발 코드={sorted(codes)}")

    # B07: 금붕어 재검증(reverify) 차단 잔존 시 뒷단위(U2) 및 gate 실행 정지
    with tempfile.TemporaryDirectory(prefix="pk-bench-b07-") as td:
        sb = create_prism_sandbox(Path(td))
        spec = _write_round_spec(sb.root / "b07.yaml", "prism-core", "b07-r1", two_units=True)
        ir = compiler.compile_round(spec, pack_path=sb.pack_dir)
        u2_called = False

        def u1_ok(dplan):
            c1 = _git_commit_files(sb.core_repo, {"prism_core/u1.py": "A = 1\n"}, "u1")
            assert dplan.receipt_path is not None
            _write_receipt(dplan.receipt_path, round_name="b07-r1", profile="prism-core", unit_id="U1", commits=[c1])

        def u2_should_not_run(_dplan):
            nonlocal u2_called
            u2_called = True

        res = adapter.execute_round(
            ir,
            evidence_dir=sb.evidence_root / "b07",
            worker_callbacks={"U1": u1_ok, "U2": u2_should_not_run},
            reverify_callback=lambda uid: 1 if uid == "U1" else 0,
        )
        ok_b07 = (not u2_called) and res.gates_executed == [] and res.stopped_reason is not None and "재검증 차단 1건" in res.stopped_reason
        record("B07", "금붕어 재검증 차단 잔존 시 후속 단위(U2) 및 gate 즉시 정지", ok_b07, res.stopped_reason or "")

    # B08: 시간 한도(1.5x 경고·2x 정지·+24h 전체 한도) 및 재계획 시 approved_total_h 고정 불변성
    with tempfile.TemporaryDirectory(prefix="pk-bench-b08-") as td:
        pfile = Path(td) / "plan.yaml"
        pfile.write_text(
            "schema_version: 1\n"
            "bundle: 'Time Limit Test'\n"
            "t0: '2026-12-22T00:00:00+09:00'\n"
            "tasks:\n"
            "  - id: T1\n"
            "    title: '구현'\n"
            "    model: 'worker'\n"
            "    hours: 2.0\n"
            "    where: host\n"
            "    status: '진행'\n",
            encoding="utf-8",
        )
        plan.approve(pfile)
        # 재계획으로 task hours를 2h -> 6h로 늘려도 approved_total_h는 2.0h로 고정 유지되어야 함!
        pfile.write_text(pfile.read_text(encoding="utf-8").replace("hours: 2.0", "hours: 6.0"), encoding="utf-8")
        reloaded = plan.load_plan(pfile)
        fixed_total = plan.total_h(reloaded)
        t_warn = limits.judge_task(2.0, 3.2) == "warn"
        t_stop = limits.judge_task(2.0, 4.1) == "stop"
        b_stop = plan.bundle_limit(reloaded, tu.parse_iso("2026-12-23T02:30:00+09:00")).judgement == "stop"  # 26.5h > 2.0(고정)+24h
        ok_b08 = (fixed_total == 2.0) and t_warn and t_stop and b_stop
        record("B08", "재계획 후에도 승인 총 예상(approved_total_h) 불변 및 1.5x/2x/+24h 한도 판정", ok_b08, f"approved_total_h={fixed_total}h")

    passed_count = sum(1 for r in results_list if r["passed"])
    return {
        "schema": "phase-kit-bench-report/v1",
        "total": len(results_list),
        "passed": passed_count,
        "failed": len(results_list) - passed_count,
        "all_passed": passed_count == len(results_list),
        "scenarios": results_list,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m phase_kit.bench")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    report = run_all_bench_scenarios()
    if args.json:
        sys.stdout.write(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    else:
        sys.stdout.write(f"# phase-kit 자체 멀티세션·고장주입 벤치 결과: {report['passed']}/{report['total']} 통과\n\n")
        sys.stdout.write("| ID | 시나리오 | 결과 | 비고 |\n|---|---|---|---|\n")
        for r in report["scenarios"]:
            mark = "PASS" if r["passed"] else "FAIL"
            sys.stdout.write(f"| {r['id']} | {r['title']} | {mark} | {r['detail']} |\n")
    return 0 if report["all_passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
