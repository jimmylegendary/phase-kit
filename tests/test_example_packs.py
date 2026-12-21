"""합성 공개 예제 팩 2종(멀티레포 소유권 & 공유 모노레포 longest-prefix write_scope) 및 경량 프로필 시험."""
from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from phase_kit import compiler, schema
from phase_kit.executors import get_adapter

ROOT = Path(__file__).resolve().parent.parent
MULTI_REPO_PACK = ROOT / "examples" / "multi-repo-pack"
SHARED_MONO_PACK = ROOT / "examples" / "shared-monorepo-pack"


def test_multi_repo_example_pack_compiles_and_enforces_ownership_and_routing(tmp_path):
    sample_round = MULTI_REPO_PACK / "sample-round.yaml"
    ir = compiler.compile_round(sample_round, pack_path=MULTI_REPO_PACK)
    assert ir.target_workspace_id == "ws_acme_core"
    assert "추가 작업 저장소: **/srv/acme/repos/acme-contracts**" in ir.common

    adapter = get_adapter("managed-worker")
    pre = adapter.prepare_prereview(ir).prompt
    u1 = adapter.prepare_unit(ir, "U1").prompt
    assert "ACME-1-schema-contract-sync" in pre
    assert "/tmp/acme-core-evidence/acme-core-p1-r1/U1-receipt.json" in u1

    # 1) 타 세션 소유(acme-gateway) 및 forbidden(acme-gateway-prod) 승격 차단
    raw = yaml.safe_load(sample_round.read_text(encoding="utf-8"))
    for bad_repo in ("acme-gateway", "acme-gateway-prod"):
        bad = dict(raw, authorized_work_repos=[bad_repo])
        bp = tmp_path / f"bad-{bad_repo}.yaml"
        bp.write_text(yaml.safe_dump(bad, allow_unicode=True), encoding="utf-8")
        with pytest.raises(compiler.CompileError, match="타 세션 소유|forbidden"):
            compiler.compile_round(bp, pack_path=MULTI_REPO_PACK)

    # 2) 필수 교훈 누락 차단
    empty_lessons = tmp_path / "empty.yaml"
    empty_lessons.write_text("schema_version: 1\nlessons: []\n", encoding="utf-8")
    with pytest.raises(compiler.CompileError, match="필수 정본 교훈"):
        compiler.compile_round(sample_round, pack_path=MULTI_REPO_PACK, lessons_path=empty_lessons)

    # 3) 저장소 내부 영수증 경로 차단
    with pytest.raises(ValueError, match="저장소"):
        adapter.prepare_unit(ir, "U1", receipt_path="/srv/acme/repos/acme-core/leak.json")

    # 4) 팩에 선언된 routing_policy 금지 패턴 작동 확인
    with pytest.raises(ValueError, match="라우팅 정책 위반"):
        adapter.select_worker(ir, "vendor/model-deprecated-preview-1")
    ok_target = adapter.select_worker(ir, "claude/sonnet")
    assert ok_target.workspace_id == "ws_acme_core"


def test_shared_monorepo_example_pack_enforces_longest_prefix_write_scope(tmp_path):
    pack = schema.load_pack(SHARED_MONO_PACK)
    profiles = schema.load_all_pack_profiles(pack)
    assert set(profiles) == {"atlas-lead", "atlas-engine", "atlas-eval"}

    lead = profiles["atlas-lead"]
    engine = profiles["atlas-engine"]
    eval_p = profiles["atlas-eval"]

    # 1) 리더는 상위 docs/·packages/ 개괄 파일은 수정 가능하지만 하위 packages/engine/·packages/eval/은 각 마스터 소유
    assert schema.check_write_scope_access(lead, "atlas", "docs/roadmap.md", profiles)[0] is True
    ok_sub, reason_sub = schema.check_write_scope_access(lead, "atlas", "packages/engine/core.py", profiles)
    assert ok_sub is False and "atlas-engine" in reason_sub

    # 2) engine 세션은 packages/engine/ 허용, read_only(docs/00-invariants.md) 및 eval 영역은 거절
    assert schema.check_write_scope_access(engine, "atlas", "packages/engine/core.py", profiles)[0] is True
    assert schema.check_write_scope_access(engine, "atlas", "docs/00-invariants.md", profiles)[0] is False
    assert schema.check_write_scope_access(engine, "atlas", "packages/eval/runner.py", profiles)[0] is False
    assert schema.check_write_scope_access(eval_p, "atlas", "packages/eval/runner.py", profiles)[0] is True

    # 3) 기본 routing_policy가 None인 팩은 워커 모델을 제한하지 않음
    spec = {
        "meta": {"name": "atlas-r1", "description": "엔진 모듈 개선"},
        "profile": "atlas-engine",
        "units": [{"id": "U1", "title": "엔진 최적화", "accept": ["시험 통과"], "prompt": "구현하라."}],
    }
    sp = tmp_path / "atlas-r1.yaml"
    sp.write_text(yaml.safe_dump(spec, allow_unicode=True), encoding="utf-8")
    ir = compiler.compile_round(sp, pack_path=SHARED_MONO_PACK)
    assert ir.pack.routing_policy is None
    assert ir.target_workspace_id == "ws_atlas_engine"
    assert "공개 저장소 보호(atlas)" in ir.common
    adapter = get_adapter("managed-worker")
    assert adapter.select_worker(ir, "any-provider/any-custom-model").provider_model == "any-provider/any-custom-model"
