"""빌드 타임 SKILL.md 슬롯 합성, 바이트 단위 동치(SHA-256), 이중 로딩 금지 시험."""
from __future__ import annotations

import copy
from pathlib import Path

import pytest
import yaml

from phase_kit import skill_builder

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_SLOTS = ROOT / "packs" / "default" / "skill_slots.yaml"
BUILT_DEFAULT_SKILL = ROOT / "SKILL.md"
ACME_SLOTS = ROOT / "examples" / "multi-repo-pack" / "skill_slots.yaml"
BUILT_ACME_SKILL = ROOT / "examples" / "multi-repo-pack" / "SKILL.md"


def test_default_slots_match_built_skill_md_byte_for_byte():
    rendered = skill_builder.build_skill_markdown(DEFAULT_SLOTS)
    ok, msg = skill_builder.verify_byte_parity(rendered, BUILT_DEFAULT_SKILL)
    assert ok, msg
    for bad_runtime_inherit in ("먼저 부모", "parent SKILL.md를 읽", "부모 SKILL.md를 읽"):
        assert bad_runtime_inherit not in rendered


def test_example_derived_pack_slots_reconstruct_derived_skill_md_byte_for_byte():
    rendered = skill_builder.build_skill_markdown(ACME_SLOTS)
    ok, msg = skill_builder.verify_byte_parity(rendered, BUILT_ACME_SKILL)
    assert ok, msg
    assert "### 프로젝트 워커 라우팅 정책 (예제 Slot)" in rendered
    assert "### Acme 도메인 불변 가드레일 (예제 Slot)" in rendered


def test_skill_builder_enforces_version_pin_and_declared_slots_only(tmp_path):
    base = yaml.safe_load(DEFAULT_SLOTS.read_text(encoding="utf-8"))

    bad_ver = copy.deepcopy(base)
    bad_ver["parent_version"] = "9.9.9"
    p1 = tmp_path / "bad_ver.yaml"
    p1.write_text(yaml.safe_dump(bad_ver, allow_unicode=True), encoding="utf-8")
    with pytest.raises(skill_builder.SkillBuildError, match="버전 고정"):
        skill_builder.build_skill_markdown(p1)

    bad_slot = copy.deepcopy(base)
    bad_slot["slots"]["undeclared_extra_slot"] = "침범"
    p2 = tmp_path / "bad_slot.yaml"
    p2.write_text(yaml.safe_dump(bad_slot, allow_unicode=True), encoding="utf-8")
    with pytest.raises(skill_builder.SkillBuildError, match="선언하지 않은 slot"):
        skill_builder.build_skill_markdown(p2)

    missing_slot = copy.deepcopy(base)
    del missing_slot["slots"]["skill_name"]
    p3 = tmp_path / "missing_slot.yaml"
    p3.write_text(yaml.safe_dump(missing_slot, allow_unicode=True), encoding="utf-8")
    with pytest.raises(skill_builder.SkillBuildError, match="필수 slot이 누락"):
        skill_builder.build_skill_markdown(p3)
