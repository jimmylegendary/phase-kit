"""Tests for build-time SKILL.md slot composition, SHA-256 byte parity, and zero runtime double-loading."""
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
    for bad_runtime_inherit in ("read parent SKILL.md first", "load parent SKILL.md"):
        assert bad_runtime_inherit not in rendered.lower()


def test_example_derived_pack_slots_reconstruct_derived_skill_md_byte_for_byte():
    rendered = skill_builder.build_skill_markdown(ACME_SLOTS)
    ok, msg = skill_builder.verify_byte_parity(rendered, BUILT_ACME_SKILL)
    assert ok, msg
    assert "### Project Worker Routing Policy (Example Slot)" in rendered
    assert "### Acme Domain Invariant Guardrails (Example Slot)" in rendered


def test_skill_builder_enforces_version_pin_and_declared_slots_only(tmp_path):
    base = yaml.safe_load(DEFAULT_SLOTS.read_text(encoding="utf-8"))

    bad_ver = copy.deepcopy(base)
    bad_ver["parent_version"] = "9.9.9"
    p1 = tmp_path / "bad_ver.yaml"
    p1.write_text(yaml.safe_dump(bad_ver, allow_unicode=True), encoding="utf-8")
    with pytest.raises(skill_builder.SkillBuildError, match="version pin mismatch"):
        skill_builder.build_skill_markdown(p1)

    bad_slot = copy.deepcopy(base)
    bad_slot["slots"]["undeclared_extra_slot"] = "intrusion"
    p2 = tmp_path / "bad_slot.yaml"
    p2.write_text(yaml.safe_dump(bad_slot, allow_unicode=True), encoding="utf-8")
    with pytest.raises(skill_builder.SkillBuildError, match="undeclared slot"):
        skill_builder.build_skill_markdown(p2)

    missing_slot = copy.deepcopy(base)
    del missing_slot["slots"]["skill_name"]
    p3 = tmp_path / "missing_slot.yaml"
    p3.write_text(yaml.safe_dump(missing_slot, allow_unicode=True), encoding="utf-8")
    with pytest.raises(skill_builder.SkillBuildError, match="Missing required slot"):
        skill_builder.build_skill_markdown(p3)
