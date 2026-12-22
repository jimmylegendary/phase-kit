"""Tests for synthetic example packs (multi-repo ownership & shared-monorepo longest-prefix write_scope) and lightweight v2 profiles."""
from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from phase_kit import compiler, schema
from phase_kit.executors import QuotaSnapshot, get_adapter

ROOT = Path(__file__).resolve().parent.parent
MULTI_REPO_PACK = ROOT / "examples" / "multi-repo-pack"
SHARED_MONO_PACK = ROOT / "examples" / "shared-monorepo-pack"


def test_multi_repo_example_pack_compiles_and_enforces_ownership_and_routing(tmp_path):
    sample_round = MULTI_REPO_PACK / "sample-round.yaml"
    ir = compiler.compile_round(sample_round, pack_path=MULTI_REPO_PACK)
    assert ir.target_workspace_id == "ws_acme_core"
    assert "Additional work repository: **/srv/acme/repos/acme-contracts**" in ir.common
    # Promoted read_only repository without explicit push config must NOT invent git push origin main
    assert "git push origin main`." not in ir.common.splitlines()[2]

    adapter = get_adapter("managed-worker")
    pre = adapter.prepare_prereview(ir).prompt
    u1 = adapter.prepare_unit(ir, "U1").prompt
    assert "ACME-1-schema-contract-sync" in pre
    assert "/tmp/acme-core-evidence/acme-core-p1-r1/U1-receipt.json" in u1

    # 1) Block unauthorized promotion of sibling-session-owned (acme-gateway) and forbidden (acme-gateway-prod) repos
    raw = yaml.safe_load(sample_round.read_text(encoding="utf-8"))
    for bad_repo in ("acme-gateway", "acme-gateway-prod"):
        bad = dict(raw, authorized_work_repos=[bad_repo])
        bp = tmp_path / f"bad-{bad_repo}.yaml"
        bp.write_text(yaml.safe_dump(bad, allow_unicode=True), encoding="utf-8")
        with pytest.raises(compiler.CompileError, match="sibling-session-owned|forbidden"):
            compiler.compile_round(bp, pack_path=MULTI_REPO_PACK)

    # 2) Block missing required pack lessons
    empty_lessons = tmp_path / "empty.yaml"
    empty_lessons.write_text("schema_version: 1\nlessons: []\n", encoding="utf-8")
    with pytest.raises(compiler.CompileError, match="requires canonical lesson"):
        compiler.compile_round(sample_round, pack_path=MULTI_REPO_PACK, lessons_path=empty_lessons)

    # 3) Block receipt paths located inside any git repository
    with pytest.raises(ValueError, match="resides inside repository"):
        adapter.prepare_unit(ir, "U1", receipt_path="/srv/acme/repos/acme-core/leak.json")

    # 4) Enforce opt-in routing_policy forbidden patterns, allowed_pools, and quota exhaustion
    with pytest.raises(ValueError, match="Routing policy violation"):
        adapter.select_worker(ir, "vendor/model-deprecated-preview-1")
    with pytest.raises(ValueError, match="not in allowed_pools"):
        adapter.select_worker(ir, "unapproved-vendor/custom-model")
    with pytest.raises(ValueError, match="quota violation"):
        adapter.select_worker(ir, "claude/sonnet", quota=QuotaSnapshot(pools={"claude/sonnet": {"remainingPct": 0}}))
    ok_target = adapter.select_worker(ir, "claude/sonnet", quota=QuotaSnapshot(pools={"claude/sonnet": {"remainingPct": 80}}))
    assert ok_target.workspace_id == "ws_acme_core"


def test_shared_monorepo_example_pack_enforces_longest_prefix_write_scope(tmp_path):
    pack = schema.load_pack(SHARED_MONO_PACK)
    profiles = schema.load_all_pack_profiles(pack)
    assert set(profiles) == {"atlas-lead", "atlas-engine", "atlas-eval"}

    lead = profiles["atlas-lead"]
    engine = profiles["atlas-engine"]
    eval_p = profiles["atlas-eval"]

    # 1) Lead may edit top-level docs/ and packages/ overview files, while packages/engine/ and packages/eval/ belong to domain profiles
    assert schema.check_write_scope_access(lead, "atlas", "docs/roadmap.md", profiles)[0] is True
    ok_sub, reason_sub = schema.check_write_scope_access(lead, "atlas", "packages/engine/core.py", profiles)
    assert ok_sub is False and "atlas-engine" in reason_sub

    # 2) Engine session owns packages/engine/, while read_only (docs/00-invariants.md) and eval paths are denied
    assert schema.check_write_scope_access(engine, "atlas", "packages/engine/core.py", profiles)[0] is True
    assert schema.check_write_scope_access(engine, "atlas", "docs/00-invariants.md", profiles)[0] is False
    assert schema.check_write_scope_access(engine, "atlas", "packages/eval/runner.py", profiles)[0] is False
    assert schema.check_write_scope_access(eval_p, "atlas", "packages/eval/runner.py", profiles)[0] is True

    # 3) Packs with routing_policy=None impose zero worker model restrictions, while policy enforces regression gates
    gateless_spec = {
        "meta": {"name": "atlas-gateless", "description": "Missing gate check"},
        "profile": "atlas-engine",
        "units": [{"id": "U1", "title": "Optimize engine", "accept": ["Pass unit tests"], "prompt": "Implement optimization."}],
    }
    gp = tmp_path / "atlas-gateless.yaml"
    gp.write_text(yaml.safe_dump(gateless_spec, allow_unicode=True), encoding="utf-8")
    with pytest.raises(compiler.CompileError, match="requires at least one end-of-round regression gate"):
        compiler.compile_round(gp, pack_path=SHARED_MONO_PACK)

    spec = {
        **gateless_spec,
        "meta": {"name": "atlas-r1", "description": "Engine module optimization"},
        "default_model": "codex/gpt-5.4",
        "gates": [{"name": "gate-engine", "prompt": "pytest -q tests/engine", "stop_on_fail": True}],
    }
    sp = tmp_path / "atlas-r1.yaml"
    sp.write_text(yaml.safe_dump(spec, allow_unicode=True), encoding="utf-8")
    ir = compiler.compile_round(sp, pack_path=SHARED_MONO_PACK)
    assert ir.pack.routing_policy is None
    assert ir.target_workspace_id == "ws_atlas_engine"
    assert "Public repository hygiene (atlas)" in ir.common
    adapter = get_adapter("managed-worker")
    assert adapter.select_worker(ir, "any-provider/any-custom-model").provider_model == "any-provider/any-custom-model"
