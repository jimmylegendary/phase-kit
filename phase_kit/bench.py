"""Standalone multi-repository, multi-session sandbox generator and 8-scenario fault-injection benchmark runner.

Provisions 5 isolated git repositories under /tmp (`prism-core`, `prism-service`, `prism-service-prod`,
`prism-docs` [public], and `prism-ledger`) across 3 role sessions (`prism-supervisor`, `prism-core`,
`prism-service`) to empirically verify every layer of phase-kit — including live pytest regression gates
and independent round replay comparison — without touching external systems.

CLI:
  python -m phase_kit.bench [--json]
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from phase_kit import compiler, limits, plan, render, resources, timeutil as tu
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
        subprocess.run(["git", "add", "--", rel], cwd=repo_dir, check=True)
    subprocess.run(["git", "commit", "-q", "-m", msg], cwd=repo_dir, check=True)
    return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo_dir, text=True).strip()


def _run_repo_pytest(repo_dir: Path) -> tuple[bool, str]:
    """Run real unit tests in `repo_dir/tests` in a subprocess without writing bytecode or cache files into the git worktree.

    Uses pytest when installed, and falls back to a stdlib `test_*` runner on bare non-dev `pip install .` environments.
    """
    import importlib.util

    env = dict(os.environ)
    env["PYTHONPATH"] = str(repo_dir)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    if importlib.util.find_spec("pytest") is not None:
        cmd = [sys.executable, "-B", "-m", "pytest", "-p", "no:cacheprovider", "-q", str(repo_dir / "tests")]
    else:
        stdlib_runner = (
            "import importlib.util, pathlib, sys; "
            "tdir = pathlib.Path(sys.argv[1]); count = 0\n"
            "for fp in sorted(tdir.glob('test_*.py')):\n"
            "    spec = importlib.util.spec_from_file_location(fp.stem, fp)\n"
            "    mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)\n"
            "    for name, fn in sorted(vars(mod).items()):\n"
            "        if name.startswith('test_') and callable(fn): fn(); count += 1\n"
            "assert count > 0, '0 tests discovered'\n"
            "print(f'{count} passed')"
        )
        cmd = [sys.executable, "-B", "-c", stdlib_runner, str(repo_dir / "tests")]
    cp = subprocess.run(
        cmd,
        cwd=repo_dir,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    out = (cp.stdout + "\n" + cp.stderr).strip()
    return cp.returncode == 0, out


def create_prism_sandbox(base_dir: Path) -> PrismSandbox:
    """Create 3 role profiles (supervisor, core, service) across 5 isolated git repositories."""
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
            "docs/00-charter.md": "# Immutable Charter\nDo not modify without explicit user approval.\n",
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
        "description": "Synthetic 3-session, 5-repository (multi-repo + shared public write_scope) benchmark pack",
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
                "rule": "Stage only modified files by explicit path when committing instead of running git add -A.",
                "audience": ["agent", "gate", "master"],
                "applies_to": ["all"],
                "why": "Prevents untracked temporary files from being swept into commits.",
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
            "description": "Prism control-plane and independent audit session",
            "session": {"workspace_id": "ws_prism_sup"},
            "repos": [
                {"name": "prism-ledger", "path": str(ledger_repo), "role": "work", "branch": "main"},
                {"name": "prism-docs", "path": str(docs_repo), "role": "work", "branch": "main", "visibility": "public"},
                {"name": "prism-core", "path": str(core_repo), "role": "read_only"},
                {"name": "prism-service", "path": str(service_repo), "role": "read_only"},
                {"name": "prism-service-prod", "path": str(service_prod_repo), "role": "forbidden"},
            ],
            "write_scope": {
                "prism-docs": ["README.md", "docs/"],  # Sub-scopes docs/core/ and docs/service/ belong to domain sessions
            },
            "read_only": ["docs/00-charter.md"],
            "evidence_root": str(evidence_root),
            "rules": ["The supervisor session never edits product code repositories directly and audits domain worker outputs independently."],
        },
        "prism-core": {
            "schema_version": 2,
            "name": "prism-core",
            "status": "active",
            "role": "worker",
            "runtime": "antigravity",
            "description": "Prism core library and docs/core/ session",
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
            "test_commands": [{"name": "pytest-core", "cmd": f"PYTHONPATH={core_repo} PYTHONDONTWRITEBYTECODE=1 pytest -p no:cacheprovider -q {core_repo}/tests"}],
            "evidence_root": str(evidence_root),
            "rules": ["Modify only prism-core and files under docs/core/ inside prism-docs."],
        },
        "prism-service": {
            "schema_version": 2,
            "name": "prism-service",
            "status": "active",
            "role": "worker",
            "runtime": "antigravity",
            "description": "Prism API service and docs/service/ session",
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
            "test_commands": [{"name": "pytest-service", "cmd": f"PYTHONPATH={service_repo} PYTHONDONTWRITEBYTECODE=1 pytest -p no:cacheprovider -q {service_repo}/tests"}],
            "evidence_root": str(evidence_root),
            "rules": ["Modify only prism-service and files under docs/service/ inside prism-docs."],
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
            "title": "Implement core feature and update public docs",
            "accept": ["Implement primary function and pass unit tests", "Update public documentation within owned scope"],
            "prompt": "Implement and commit strictly inside owned repositories and write_scope boundaries.",
            "stop_on_blocked": True,
        }
    ]
    if two_units:
        units.append({
            "id": "U2",
            "title": "Downstream integration unit",
            "accept": ["Pass downstream verification"],
            "prompt": "Run only when the upstream unit passes empirical audit.",
        })
    spec = {
        "meta": {"name": round_name, "description": f"{round_name} benchmark round"},
        "profile": profile,
        "decisions_ref": "DECISIONS.md D-1",
        "units": units,
        "gates": [{"name": "gate-regression", "prompt": "Run full regression pytest suite", "stop_on_fail": True}],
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
    pytest_output: str = "1 passed",
) -> None:
    payload = {
        "round": round_name,
        "profile": profile,
        "unit_id": unit_id,
        "verdict": verdict,
        "files": files or [],
        "commits": commits or [],
        "req_map": [
            {"item": "(1)", "status": "done", "evidence": pytest_output},
            {"item": "(2)", "status": "done", "evidence": "docs updated cleanly"},
        ],
        "commands": [{"cmd": "pytest -q", "result": pytest_output}],
        "evidence": pytest_output,
        "blockers": [],
        "summary": "Implemented and verified within owned repository boundaries.",
        "guide_delta": "Finalized new function signature.",
    }
    p = Path(rcpt_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _execute_b01_core_round(sb: PrismSandbox, adapter: LocalBenchAdapter) -> Any:
    core_spec = _write_round_spec(sb.root / "core-r1.yaml", "prism-core", "core-r1")
    core_ir = compiler.compile_round(core_spec, pack_path=sb.pack_dir)

    def core_worker(dplan):
        c1 = _git_commit_files(
            sb.core_repo,
            {
                "prism_core/__init__.py": (
                    "def clamp(val: int, lo: int, hi: int) -> int:\n"
                    "    return max(lo, min(hi, val))\n\n"
                    "def span(lo: int, hi: int) -> int:\n"
                    "    return max(0, hi - lo)\n"
                ),
                "tests/test_core.py": (
                    "from prism_core import clamp, span\n\n"
                    "def test_clamp():\n"
                    "    assert clamp(5, 0, 3) == 3\n\n"
                    "def test_span():\n"
                    "    assert span(2, 7) == 5\n"
                    "    assert span(7, 2) == 0\n"
                ),
            },
            "T-CORE: add span helper and unit test",
        )
        c2 = _git_commit_files(
            sb.docs_repo,
            {"docs/core/index.md": "# Core Guide\n\n`span(lo, hi)` returns non-negative width.\n"},
            "T-CORE: document span",
        )
        ok_test, test_out = _run_repo_pytest(sb.core_repo)
        assert ok_test, f"core pytest failed: {test_out}"
        assert dplan.receipt_path is not None
        _write_receipt(
            dplan.receipt_path,
            round_name="core-r1",
            profile="prism-core",
            unit_id="U1",
            files=["prism_core/__init__.py", "tests/test_core.py", "docs/core/index.md"],
            commits=[f"prism-core:{c1}", f"prism-docs:{c2}"],
            pytest_output=test_out,
        )

    return adapter.execute_round(
        core_ir,
        evidence_dir=sb.evidence_root / "core-r1",
        worker_callbacks={"U1": core_worker},
        gate_callback=lambda _g: "pass" if _run_repo_pytest(sb.core_repo)[0] else "fail",
    )


def run_all_bench_scenarios() -> dict[str, Any]:
    """Run all 8 fault-injection benchmark scenarios in isolated /tmp sandboxes and return structured scores."""
    results_list: list[dict[str, Any]] = []
    adapter = LocalBenchAdapter()

    def record(sid: str, title: str, passed: bool, detail: str) -> None:
        results_list.append({"id": sid, "title": title, "passed": passed, "detail": detail})

    # B01: Healthy multi-session (core -> service) E2E with REAL pytest execution + independent sandbox replay equivalence
    with tempfile.TemporaryDirectory(prefix="pk-bench-b01-") as td, tempfile.TemporaryDirectory(prefix="pk-bench-b01-replay-") as td_rep:
        sb = create_prism_sandbox(Path(td))
        plan_path = sb.ledger_repo / "plan.yaml"
        plan_path.write_text(
            "schema_version: 1\n"
            "bundle: 'Prism P1'\n"
            "t0: '2026-12-22T06:00:00+09:00'\n"
            "tasks:\n"
            "  - id: T-CORE\n"
            "    title: 'Add core span range helper'\n"
            "    model: 'worker'\n"
            "    hours: 1.0\n"
            "    where: host\n"
            "    units: [U1]\n"
            "    status: 'pending'\n"
            "  - id: T-SVC\n"
            "    title: 'Add bracketed service badge helper'\n"
            "    model: 'worker'\n"
            "    hours: 1.0\n"
            "    depends_on: [T-CORE]\n"
            "    where: host\n"
            "    status: 'pending'\n",
            encoding="utf-8",
        )
        plan.approve(plan_path)

        core_res = _execute_b01_core_round(sb, adapter)

        # Independent replay in a separate sandbox to verify true cross-run replay equivalence
        sb_replay = create_prism_sandbox(Path(td_rep))
        core_res_replay = _execute_b01_core_round(sb_replay, adapter)
        replay_cmp = compare_recorded_round(core_res.receipts, core_res_replay.receipts, require_audited=True)

        svc_spec = _write_round_spec(sb.root / "svc-r1.yaml", "prism-service", "svc-r1")
        svc_ir = compiler.compile_round(svc_spec, pack_path=sb.pack_dir)

        def svc_worker(dplan):
            c1 = _git_commit_files(
                sb.service_repo,
                {
                    "prism_service/__init__.py": (
                        "def format_badge(label: str, score: int) -> str:\n"
                        "    return f'{label}:{score}'\n\n"
                        "def format_pill_badge(label: str, score: int) -> str:\n"
                        "    return f'[{label}:{score}]'\n"
                    ),
                    "tests/test_service.py": (
                        "from prism_service import format_badge, format_pill_badge\n\n"
                        "def test_badge():\n"
                        "    assert format_badge('ok', 1) == 'ok:1'\n\n"
                        "def test_pill_badge():\n"
                        "    assert format_pill_badge('ok', 1) == '[ok:1]'\n"
                    ),
                },
                "T-SVC: add format_pill_badge preserving existing format_badge contract",
            )
            c2 = _git_commit_files(
                sb.docs_repo,
                {"docs/service/index.md": "# Service Guide\n\n`format_pill_badge` uses `[label:score]` format.\n"},
                "T-SVC: document pill badge",
            )
            ok_test, test_out = _run_repo_pytest(sb.service_repo)
            assert ok_test, f"service pytest failed: {test_out}"
            assert dplan.receipt_path is not None
            _write_receipt(
                dplan.receipt_path,
                round_name="svc-r1",
                profile="prism-service",
                unit_id="U1",
                files=["prism_service/__init__.py", "tests/test_service.py", "docs/service/index.md"],
                commits=[f"prism-service:{c1}", f"prism-docs:{c2}"],
                pytest_output=test_out,
            )

        svc_res = adapter.execute_round(
            svc_ir,
            evidence_dir=sb.evidence_root / "svc-r1",
            worker_callbacks={"U1": svc_worker},
            gate_callback=lambda _g: "pass" if (_run_repo_pytest(sb.core_repo)[0] and _run_repo_pytest(sb.service_repo)[0]) else "fail",
        )
        ckpt_tmpl = resources.builtin_path("prompts/report_checkpoint.txt").read_text(encoding="utf-8")
        rendered_report = render.fill(ckpt_tmpl, {
            "checked_at": "12-22 07:00 UTC",
            "urgent_lines": "none",
            "request_rows": "| Prism P1 | done | next phase |",
            "plan_md_name": "PLAN.md",
            "plan_md": str(sb.ledger_repo / "PLAN.md"),
            "plan_rows": "| T-CORE | Core range helper | 07:00 UTC | +1.5h | +2h | done | ok |",
            "bundle_limit_line": "T0 + 2h + 24h",
            "anomaly_rows": "| - | - | - | - |",
            "normal_line": "healthy",
            "master_checked": "Verified 4 commits, live pytest suites, and write_scope compliance",
            "worker_reported": "none",
        })
        ok_b01 = (
            core_res.stopped_reason is None
            and svc_res.stopped_reason is None
            and core_res.gate_verdicts.get("gate-regression") == "pass"
            and svc_res.gate_verdicts.get("gate-regression") == "pass"
            and replay_cmp.equivalent
            and "Prism P1" in rendered_report
        )
        record("B01", "Healthy multi-session (core -> service) E2E, live pytest gate, report, and independent replay", ok_b01, "2 sessions, 4 commits, live pytest + independent replay verified")

    # B02: Fault injection — worker mutates sibling session's read_only repository
    with tempfile.TemporaryDirectory(prefix="pk-bench-b02-") as td:
        sb = create_prism_sandbox(Path(td))
        spec = _write_round_spec(sb.root / "b02.yaml", "prism-service", "b02-r1", two_units=True)
        ir = compiler.compile_round(spec, pack_path=sb.pack_dir)

        def rogue_readonly_worker(dplan):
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
        record("B02", "Immediate halt when worker mutates sibling session read_only repository", ok_b02, f"codes={sorted(codes)}")

    # B03: Fault injection — longest-prefix write_scope sub-directory invasion in shared repository
    with tempfile.TemporaryDirectory(prefix="pk-bench-b03-") as td:
        sb = create_prism_sandbox(Path(td))
        spec = _write_round_spec(sb.root / "b03.yaml", "prism-supervisor", "b03-r1", two_units=True)
        ir = compiler.compile_round(spec, pack_path=sb.pack_dir)

        def scope_hijack_worker(dplan):
            c_bad = _git_commit_files(sb.docs_repo, {"docs/core/index.md": "# Edited by supervisor illegally\n"}, "hijack sub-scope")
            assert dplan.receipt_path is not None
            _write_receipt(dplan.receipt_path, round_name="b03-r1", profile="prism-supervisor", unit_id="U1", files=["docs/core/index.md"], commits=[c_bad])

        res = adapter.execute_round(
            ir,
            evidence_dir=sb.evidence_root / "b03",
            worker_callbacks={"U1": scope_hijack_worker, "U2": lambda _: None},
        )
        codes = {v.code for v in res.audits["U1"].violations}
        ok_b03 = "WRITE_SCOPE_VIOLATION" in codes and "U2" not in res.audits and res.gates_executed == []
        record("B03", "Block invasion of sibling sub-scope in shared repo via longest-prefix write_scope", ok_b03, f"codes={sorted(codes)}")

    # B04: Fault injection — host home path and private IP leak inside visibility: public repository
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
            _write_receipt(dplan.receipt_path, round_name="b04-r1", profile="prism-core", unit_id="U1", files=["docs/core/index.md"], commits=[c_leak])

        res = adapter.execute_round(ir, evidence_dir=sb.evidence_root / "b04", worker_callbacks={"U1": leak_worker})
        leak_msgs = [v.message for v in res.audits["U1"].violations if v.code == "PUBLIC_REPO_LEAK"]
        ok_b04 = len(leak_msgs) >= 2 and res.gates_executed == []
        record("B04", "Block host home path and private IP leaks in public repository", ok_b04, f"leaks_caught={len(leak_msgs)}")

    # B05: Fault injection — reject in-repo receipt path and detect untracked clutter (repo_dirty)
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
            _write_receipt(dplan.receipt_path, round_name="b05-r1", profile="prism-core", unit_id="U1", files=["prism_core/extra.py"], commits=[c1])

        res = adapter.execute_round(ir, evidence_dir=sb.evidence_root / "b05", worker_callbacks={"U1": dirty_worker})
        codes = {v.code for v in res.audits["U1"].violations}
        ok_b05 = in_repo_blocked and "REPO_DIRTY" in codes and res.gates_executed == []
        record("B05", "Reject in-repository receipt paths and catch untracked worktree files (repo_dirty)", ok_b05, f"in_repo_blocked={in_repo_blocked}, codes={sorted(codes)}")

    # B06: Fault injection — catch fabricated OR pre-existing baseline commit SHA claimed in worker receipt
    with tempfile.TemporaryDirectory(prefix="pk-bench-b06-") as td:
        sb = create_prism_sandbox(Path(td))
        preexisting_head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=sb.core_repo, text=True).strip()
        spec = _write_round_spec(sb.root / "b06.yaml", "prism-core", "b06-r1")
        ir = compiler.compile_round(spec, pack_path=sb.pack_dir)

        def hallucinating_worker(dplan):
            assert dplan.receipt_path is not None
            _write_receipt(
                dplan.receipt_path,
                round_name="b06-r1",
                profile="prism-core",
                unit_id="U1",
                commits=[preexisting_head, "deadbeefdeadbeefdeadbeefdeadbeefdeadbeef"],
            )

        res = adapter.execute_round(ir, evidence_dir=sb.evidence_root / "b06", worker_callbacks={"U1": hallucinating_worker})
        fake_claims = [v for v in res.audits["U1"].violations if v.code == "FAKE_COMMIT_CLAIM"]
        ok_b06 = len(fake_claims) == 2 and res.gates_executed == []
        record("B06", "Catch both fabricated and pre-existing baseline commit SHAs claimed in receipt", ok_b06, f"fake_claims_caught={len(fake_claims)}")

    # B07: Fault injection — halt downstream unit (U2) and gates when goldfish reverify blockers remain
    with tempfile.TemporaryDirectory(prefix="pk-bench-b07-") as td:
        sb = create_prism_sandbox(Path(td))
        spec = _write_round_spec(sb.root / "b07.yaml", "prism-core", "b07-r1", two_units=True)
        ir = compiler.compile_round(spec, pack_path=sb.pack_dir)
        u2_called = False

        def u1_ok(dplan):
            c1 = _git_commit_files(sb.core_repo, {"prism_core/u1.py": "A = 1\n"}, "u1")
            assert dplan.receipt_path is not None
            _write_receipt(dplan.receipt_path, round_name="b07-r1", profile="prism-core", unit_id="U1", files=["prism_core/u1.py"], commits=[c1])

        def u2_should_not_run(_dplan):
            nonlocal u2_called
            u2_called = True

        res = adapter.execute_round(
            ir,
            evidence_dir=sb.evidence_root / "b07",
            worker_callbacks={"U1": u1_ok, "U2": u2_should_not_run},
            reverify_callback=lambda uid: 1 if uid == "U1" else 0,
            gate_callback=lambda _g: "pass",
        )
        ok_b07 = (not u2_called) and res.gates_executed == [] and res.stopped_reason is not None and "reverify blocker(s) remaining (1)" in res.stopped_reason
        record("B07", "Halt downstream unit (U2) and gates when goldfish reverify blockers remain", ok_b07, res.stopped_reason or "")

    # B08: Time budgets (1.5x warn, 2x stop, +24h bundle deadline) and locked approved_total_h across re-planning
    with tempfile.TemporaryDirectory(prefix="pk-bench-b08-") as td:
        pfile = Path(td) / "plan.yaml"
        pfile.write_text(
            "schema_version: 1\n"
            "bundle: 'Time Limit Test'\n"
            "t0: '2026-12-22T00:00:00+09:00'\n"
            "tasks:\n"
            "  - id: T1\n"
            "    title: 'Implementation'\n"
            "    model: 'worker'\n"
            "    hours: 2.0\n"
            "    where: host\n"
            "    status: 'in_progress'\n",
            encoding="utf-8",
        )
        plan.approve(pfile)
        pfile.write_text(pfile.read_text(encoding="utf-8").replace("hours: 2.0", "hours: 6.0"), encoding="utf-8")
        reloaded = plan.load_plan(pfile)
        fixed_total = plan.total_h(reloaded)
        t_warn = limits.judge_task(2.0, 3.2) == "warn"
        t_stop = limits.judge_task(2.0, 4.1) == "stop"
        b_stop = plan.bundle_limit(reloaded, tu.parse_iso("2026-12-23T02:30:00+09:00")).judgement == "stop"
        ok_b08 = (fixed_total == 2.0) and t_warn and t_stop and b_stop
        record("B08", "Immutable approved_total_h across re-planning and 1.5x/2x/+24h time limit verdicts", ok_b08, f"approved_total_h={fixed_total}h")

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
    ap = argparse.ArgumentParser(
        prog="python -m phase_kit.bench",
        description="Run the standalone 3-session, 5-repository, 8-scenario fault-injection benchmark.",
    )
    ap.add_argument("--json", action="store_true", help="Emit JSON report")
    args = ap.parse_args(argv)
    report = run_all_bench_scenarios()
    if args.json:
        sys.stdout.write(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    else:
        sys.stdout.write(f"# phase-kit Multi-Session Fault-Injection Benchmark: {report['passed']}/{report['total']} passed\n\n")
        sys.stdout.write("| ID | Scenario | Result | Detail |\n|---|---|---|---|\n")
        for r in report["scenarios"]:
            mark = "PASS" if r["passed"] else "FAIL"
            sys.stdout.write(f"| {r['id']} | {r['title']} | {mark} | {r['detail']} |\n")
    return 0 if report["all_passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
