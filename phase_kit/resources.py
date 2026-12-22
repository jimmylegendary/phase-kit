"""Built-in runtime resource locator supporting both source checkouts and non-editable wheel installs."""
from __future__ import annotations

import os
from pathlib import Path

PACKAGE_DIR = Path(__file__).resolve().parent
REPO_ROOT = PACKAGE_DIR.parent
BUNDLED_ROOT = PACKAGE_DIR / "_bundled"

BUNDLED_RELATIVE_FILES: tuple[str, ...] = (
    "policies/default-phase-policy.yaml",
    "lessons/core.yaml",
    "packs/default/pack.yaml",
    "packs/default/skill_slots.yaml",
    "skill_templates/parent_SKILL.md.tmpl",
    "prompts/cron_monitor.txt",
    "prompts/gate_common.txt",
    "prompts/goldfish_prereview.txt",
    "prompts/goldfish_verify.txt",
    "prompts/report_checkpoint.txt",
    "prompts/report_milestone.txt",
    "prompts/report_phase_end.txt",
    "prompts/verify_rule.txt",
)


def builtin_path(rel_path: str) -> Path:
    """Resolve a built-in phase-kit asset path from either a source checkout or bundled wheel data."""
    force_bundled = os.environ.get("PK_FORCE_BUNDLED") == "1"
    repo_candidate = REPO_ROOT / rel_path
    if not force_bundled and repo_candidate.exists():
        return repo_candidate
    bundled_candidate = BUNDLED_ROOT / rel_path
    return bundled_candidate
