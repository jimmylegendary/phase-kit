"""Phase policy pack loader and validator.

Loads phase execution rules from a declarative YAML policy pack rather than hardcoded constants.
Policy rules bind to explicit lifecycle stages:
- compile-time: require_regression_gate, prereview_max_findings, prereview_category_ids, verify_buckets
- execution/acceptance-time: time_limits, stop_on_reverify_blocking, reverify_skip_small_*, forbid_skip_and_xfail, prereview_required
- report/evolution-time: require_demo_scenario, evolution_triggers
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from phase_kit import resources
from phase_kit import timeutil as tu


class PolicyError(ValueError):
    """Raised when a phase policy YAML file fails validation."""


@dataclass(frozen=True)
class TimeLimitsPolicy:
    task_warn_factor: float = 1.5
    task_warn_min_extra_h: float = 0.5
    task_stop_factor: float = 2.0
    task_stop_min_extra_h: float = 1.0
    bundle_grace_h: float = 24.0
    exclude_only_approval_wait: bool = True


@dataclass(frozen=True)
class GoldfishPolicy:
    prereview_required: bool = True
    prereview_max_findings: int = 15
    prereview_category_ids: tuple[str, ...] = ("A", "B", "C", "D")
    verify_buckets: tuple[str, ...] = ("blocking", "decision_request", "unverified", "note")
    stop_on_reverify_blocking: bool = True
    reverify_skip_small_default: bool = True
    reverify_small_max_diff_lines: int = 50
    reverify_small_max_diff_files: int = 3


@dataclass(frozen=True)
class PhasePolicy:
    name: str
    version: str
    description: str
    require_demo_scenario: bool
    require_regression_gate: bool
    forbid_skip_and_xfail: bool
    time_limits: TimeLimitsPolicy
    goldfish: GoldfishPolicy
    evolution_triggers: tuple[dict[str, str], ...]


def _is_pos_finite(v: Any) -> bool:
    return tu.is_finite_num(v) and float(v) > 0


def _is_pos_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and v > 0


def load_policy(path: str | Path | None = None) -> PhasePolicy:
    target = Path(path) if path is not None else resources.builtin_path("policies/default-phase-policy.yaml")
    if not target.is_file():
        raise PolicyError(f"Policy file not found: {target}")
    try:
        raw = yaml.safe_load(target.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise PolicyError(f"Invalid YAML syntax in policy file ({target}): {exc}") from exc

    if not isinstance(raw, dict) or raw.get("schema_version") != 1 or isinstance(raw.get("schema_version"), bool):
        raise PolicyError(f"Policy file ({target}) must be a mapping with schema_version: 1")
    name = raw.get("name")
    version = raw.get("version")
    desc = raw.get("description", "")
    if not isinstance(name, str) or not name.strip():
        raise PolicyError("Policy 'name' must be a non-empty string")
    if not isinstance(version, str) or not version.strip():
        raise PolicyError("Policy 'version' must be a non-empty string")

    pr = raw.get("progressive_resolution") or {}
    tl_raw = raw.get("time_limits") or {}
    gf_raw = raw.get("goldfish_review") or {}
    if not isinstance(tl_raw, dict) or not isinstance(gf_raw, dict) or not isinstance(pr, dict):
        raise PolicyError("Policy sections must be mappings")

    for k in ("task_warn_factor", "task_warn_min_extra_h", "task_stop_factor", "task_stop_min_extra_h", "bundle_grace_h"):
        if not _is_pos_finite(tl_raw.get(k)):
            raise PolicyError(f"time_limits.{k} must be a finite number greater than 0")
    if tl_raw["task_stop_factor"] < tl_raw["task_warn_factor"]:
        raise PolicyError("task_stop_factor must be greater than or equal to task_warn_factor")

    tl = TimeLimitsPolicy(
        task_warn_factor=float(tl_raw["task_warn_factor"]),
        task_warn_min_extra_h=float(tl_raw["task_warn_min_extra_h"]),
        task_stop_factor=float(tl_raw["task_stop_factor"]),
        task_stop_min_extra_h=float(tl_raw["task_stop_min_extra_h"]),
        bundle_grace_h=float(tl_raw["bundle_grace_h"]),
        exclude_only_approval_wait=bool(tl_raw.get("exclude_only_approval_wait", True)),
    )

    cats = gf_raw.get("prereview_categories") or []
    cat_ids = tuple(str(c["id"]) for c in cats if isinstance(c, dict) and c.get("id"))
    buckets = tuple(str(b) for b in (gf_raw.get("verify_buckets") or ()))
    if not cat_ids or not buckets:
        raise PolicyError("goldfish_review categories and verify_buckets must be non-empty")
    max_findings = gf_raw.get("prereview_max_findings", 15)
    max_lines = gf_raw.get("reverify_small_max_diff_lines", 50)
    max_files = gf_raw.get("reverify_small_max_diff_files", 3)
    if not _is_pos_int(max_findings) or not _is_pos_int(max_lines) or not _is_pos_int(max_files):
        raise PolicyError("goldfish_review integer thresholds must be positive integers")

    gf = GoldfishPolicy(
        prereview_required=bool(gf_raw.get("prereview_required", True)),
        prereview_max_findings=max_findings,
        prereview_category_ids=cat_ids,
        verify_buckets=buckets,
        stop_on_reverify_blocking=bool(gf_raw.get("stop_on_reverify_blocking", True)),
        reverify_skip_small_default=bool(gf_raw.get("reverify_skip_small_default", True)),
        reverify_small_max_diff_lines=max_lines,
        reverify_small_max_diff_files=max_files,
    )

    triggers_raw = raw.get("evolution_triggers") or []
    if not isinstance(triggers_raw, list) or not triggers_raw:
        raise PolicyError("evolution_triggers must be a non-empty list")
    triggers = tuple({"id": str(t["id"]), "title": str(t["title"])} for t in triggers_raw)

    return PhasePolicy(
        name=name.strip(),
        version=version.strip(),
        description=str(desc),
        require_demo_scenario=bool(pr.get("require_demo_scenario", True)),
        require_regression_gate=bool(pr.get("require_regression_gate", True)),
        forbid_skip_and_xfail=bool(pr.get("forbid_skip_and_xfail", True)),
        time_limits=tl,
        goldfish=gf,
        evolution_triggers=triggers,
    )
