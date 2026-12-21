"""Unit tests for core tools (policy, limits, plan, render, status, results) and all 5 executor adapters."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from phase_kit import compiler, limits, plan, policy, render, results, status, timeutil as tu
from phase_kit.executors import (
    NormalizedReceipt,
    available_adapters,
    compare_recorded_round,
    get_adapter,
)
from phase_kit.executors.workflow_js import check_js_source

ROOT = Path(__file__).resolve().parent.parent


def test_policy_pack_drives_limits_and_custom_policy_swaps_cleanly(tmp_path):
    default_pol = policy.load_policy()
    assert limits.judge_task(2.0, 3.0, pol=default_pol) == "ok"
    assert limits.judge_task(2.0, 3.01, pol=default_pol) == "warn"
    assert limits.judge_task(2.0, 4.01, pol=default_pol) == "stop"
    assert limits.warn_at(0.5, pol=default_pol) == 1.0

    custom_pol_path = tmp_path / "strict-policy.yaml"
    raw = yaml.safe_load((ROOT / "policies" / "default-phase-policy.yaml").read_text(encoding="utf-8"))
    raw["name"] = "strict-custom-policy"
    raw["time_limits"]["task_warn_factor"] = 1.2
    raw["time_limits"]["task_warn_min_extra_h"] = 0.25
    raw["time_limits"]["task_stop_factor"] = 1.5
    raw["time_limits"]["task_stop_min_extra_h"] = 0.5
    raw["time_limits"]["bundle_grace_h"] = 12.0
    custom_pol_path.write_text(yaml.safe_dump(raw, allow_unicode=True), encoding="utf-8")

    strict_pol = policy.load_policy(custom_pol_path)
    assert limits.judge_task(2.0, 2.5, pol=strict_pol) == "warn"
    assert limits.judge_task(2.0, 3.1, pol=strict_pol) == "stop"
    t0 = tu.parse_iso("2026-01-15T00:00:00+09:00")
    now = tu.parse_iso("2026-01-15T17:00:00+09:00")
    assert limits.judge_bundle(t0, 4.0, now, pol=default_pol).judgement == "warn"
    assert limits.judge_bundle(t0, 4.0, now, pol=strict_pol).judgement == "stop"


def test_plan_lifecycle_check_approve_set_status_and_write_table(tmp_path):
    plan_yaml = tmp_path / "plan.yaml"
    plan_yaml.write_text(
        "# Preserve top-of-file header comment\n"
        "schema_version: 1\n"
        "bundle: 'P1 Core Separation'\n"
        "t0: '2026-01-15T06:00:00+09:00'\n"
        "tasks:\n"
        "  - id: T1\n"
        "    title: 'Implement schema'\n"
        "    model: 'sonnet'\n"
        "    hours: 1.5\n"
        "    where: host\n"
        "    status: 'pending'  # Preserve inline comment\n"
        "  - id: T2\n"
        "    title: 'Verify adapters'\n"
        "    model: 'opus'\n"
        "    hours: 2.0\n"
        "    depends_on: [T1]\n"
        "    where: host\n"
        "    status: 'pending'\n",
        encoding="utf-8",
    )
    changed, approved_h, mk = plan.approve(plan_yaml)
    assert changed is True and approved_h == 3.5 and mk == 3.5

    plan.set_status(
        plan_yaml,
        "T1",
        "done",
        started="2026-01-15T06:00:00+09:00",
        finished="2026-01-15T07:10:00+09:00",
    )
    updated_text = plan_yaml.read_text(encoding="utf-8")
    assert "# Preserve top-of-file header comment" in updated_text
    assert "# Preserve inline comment" in updated_text

    md_path = tmp_path / "PLAN.md"
    md_path.write_text(f"# Phase Plan\n{plan.TABLE_BEGIN}\nold table\n{plan.TABLE_END}\nFooter section\n", encoding="utf-8")
    table = plan.write_table(plan_yaml, md_path)
    assert "3.5h (locked)" in table
    assert "Footer section" in md_path.read_text(encoding="utf-8")


def test_render_status_and_results_tools(tmp_path):
    out = render.fill("Report: {{title}} ({{count}} items)", {"title": "healthy", "count": 2})
    assert out == "Report: healthy (2 items)"
    with pytest.raises(render.TemplateError, match="Missing placeholder values"):
        render.fill("{{missing}}", {})

    run_dir = tmp_path / "wf_run_1"
    run_dir.mkdir()
    (run_dir / "journal.jsonl").write_text(
        json.dumps({"type": "started", "key": "k1", "agentId": "a1", "label": "reverify:U1", "phase": "Build"}) + "\n"
        + json.dumps({"type": "result", "key": "k1", "agentId": "a1", "result": {"refuted": True, "blocking": ["unrepaired defect"], "decision_request": [], "unverified": []}}) + "\n",
        encoding="utf-8",
    )
    (run_dir / "agent-a1.jsonl").write_text(
        json.dumps({"type": "assistant", "timestamp": "2026-01-15T01:00:00Z", "message": {"content": "done"}}) + "\n",
        encoding="utf-8",
    )
    rc = status.main([str(run_dir), "--now", "2026-01-15T01:05:00Z", "--json"])
    assert rc == status.EXIT_STOP

    res_file = tmp_path / "out.json"
    res_file.write_text(
        json.dumps({
            "reviews": [{
                "id": "U1",
                "impl": {"verdict": "done", "commits": ["abcdef1"], "req_map": [{"item": "(1)", "status": "done", "evidence": "ok"}]},
                "reverify": {"refuted": False, "blocking": []},
                "smoke": {"verdict": "pass", "budget_exceeded": False, "runs": []},
            }],
            "gates": {"g1": {"verdict": "pass"}},
        }),
        encoding="utf-8",
    )
    summary = results.summarize(json.loads(res_file.read_text(encoding="utf-8")))
    assert summary["cautions"] == []
    assert summary["units"][0]["acceptance"]["done"] == 1


def test_all_five_executor_adapters_and_round_replay_comparison(tmp_path):
    assert set(available_adapters()) == {
        "managed-worker", "standing-worker", "workflow-js", "local-bench", "harness-bundle",
    }

    pdir = tmp_path / "profiles"
    pdir.mkdir()
    (pdir / "svc.yaml").write_text(
        yaml.safe_dump({
            "schema_version": 2,
            "name": "svc",
            "status": "active",
            "runtime": "antigravity",
            "description": "Service profile",
            "session": {"workspace_id": "ws_svc_1"},
            "repos": [{"name": "svc-repo", "path": "/tmp/svc-repo", "role": "work", "branch": "main"}],
            "evidence_root": "/tmp/svc-ev",
        }, allow_unicode=True),
        encoding="utf-8",
    )
    pack_file = tmp_path / "pack.yaml"
    pack_file.write_text(
        yaml.safe_dump({
            "schema_version": 1,
            "name": "svc-pack",
            "profiles_dir": str(pdir),
            "standing_worker": {
                "control_script": "/tmp/fake-control.mjs",
                "approved_workers": ["w-1"],
                "approved_models": ["model-worker-a"],
                "schema_prefix": "svc-standing",
            },
        }, allow_unicode=True),
        encoding="utf-8",
    )
    spec_file = tmp_path / "round.yaml"
    spec_file.write_text(
        yaml.safe_dump({
            "meta": {"name": "svc-r1", "description": "Common adapter verification"},
            "profile": "svc",
            "units": [{"id": "U1", "title": "Add feature", "accept": ["Pass check 1"], "prompt": "Safely escape Date literals too."}],
            "gates": [{"name": "g-main", "prompt": "Run pytest", "stop_on_fail": True}],
        }, allow_unicode=True),
        encoding="utf-8",
    )

    ir = compiler.compile_round(spec_file, pack_path=pack_file)

    pm = get_adapter("managed-worker").prepare_unit(ir, "U1")
    assert pm.metadata["notifyOnFinish"] is True and pm.target_workspace_id == "ws_svc_1"

    sw_adapter = get_adapter("standing-worker")
    manifest = sw_adapter.compile_manifest(
        ir,
        {"workers": [{"worker_id": "w-1", "model": "model-worker-a"}]},
        tmp_path / "standing-out",
    )
    assert manifest["schema"] == "svc-standing-round/v1"
    assert manifest["control_script"] == "/tmp/fake-control.mjs"
    with pytest.raises(ValueError, match="Unapproved standing worker ID"):
        sw_adapter.compile_manifest(
            ir,
            {"workers": [{"worker_id": "unapproved-worker", "model": "model-worker-a"}]},
            tmp_path / "standing-bad",
        )

    wf_plan = get_adapter("workflow-js").prepare_unit(ir, "U1")
    assert check_js_source(wf_plan.prompt) == []
    bad_js = wf_plan.prompt + "\nconst t = Date.now()\n"
    assert any("forbidden wall-clock function" in e for e in check_js_source(bad_js))

    hb_plan = get_adapter("harness-bundle").prepare_unit(ir, "U1")
    hb_payload = json.loads(hb_plan.prompt)
    assert hb_payload["bundle"]["schema"] == "phase-kit-round-bundle/v1"

    r_base = [NormalizedReceipt("svc-r1", "svc", "U1", "done", ["a.py"], ["1111111"], [{"item": "(1)", "status": "done", "evidence": "ok"}], [], "ok", [], "summary", adapter="managed-worker")]
    r_same = [NormalizedReceipt("svc-r1", "svc", "U1", "done", ["a.py"], ["2222222"], [{"item": "(1)", "status": "done", "evidence": "ok"}], [], "ok", [], "summary", adapter="harness-bundle")]
    r_diff = [NormalizedReceipt("svc-r1", "svc", "U1", "partial", ["a.py"], [], [{"item": "(1)", "status": "partial", "evidence": "wip"}], [], "wip", [], "summary", adapter="harness-bundle")]

    assert compare_recorded_round(r_base, r_same).equivalent is True
    cmp_bad = compare_recorded_round(r_base, r_diff)
    assert cmp_bad.equivalent is False and any("verdict mismatch" in m for m in cmp_bad.mismatches)

    dict_rcpt = NormalizedReceipt.from_dict({
        "round": "svc-r1", "profile": "svc", "unit_id": "U1", "verdict": "done",
        "files": ["a.py"], "commits": ["3333333"],
        "req_map": {"(1)": {"item": "Pass check 1", "status": "done", "evidence": "2 passed"}},
        "commands": [], "evidence": "ok", "blockers": [], "summary": "summary",
    }, adapter="managed-worker")
    assert compare_recorded_round(r_base, [dict_rcpt]).equivalent is True
