"""기본 phase 정책 pack 로더 및 검증기.

phase 규칙(1.5x/+30m 경고, 2x/+1h 정지, +24h 전체 한도, 금붕어 4분류, 재검증 차단 정지, 5대 트리거)을
코드 상수 대신 정책 팩 YAML에서 읽는다. 외부 실행 하니스가 층별로 규칙을 흡수할 때 이 정책 팩만 교체·위임할 수 있다.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_POLICY_PATH = ROOT / "policies" / "default-phase-policy.yaml"


class PolicyError(ValueError):
    """정책 팩 검증 오류."""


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


def _is_pos_num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0


def load_policy(path: str | Path | None = None) -> PhasePolicy:
    target = Path(path) if path is not None else DEFAULT_POLICY_PATH
    if not target.is_file():
        raise PolicyError(f"정책 파일이 없습니다: {target}")
    try:
        raw = yaml.safe_load(target.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise PolicyError(f"정책 YAML 문법 오류({target}): {exc}") from exc

    if not isinstance(raw, dict) or raw.get("schema_version") != 1 or isinstance(raw.get("schema_version"), bool):
        raise PolicyError(f"정책 파일({target})에는 schema_version: 1 매핑이 필요합니다")
    name = raw.get("name")
    version = raw.get("version")
    desc = raw.get("description", "")
    if not isinstance(name, str) or not name.strip():
        raise PolicyError("정책 name이 비었습니다")
    if not isinstance(version, str) or not version.strip():
        raise PolicyError("정책 version이 비었습니다")

    pr = raw.get("progressive_resolution") or {}
    tl_raw = raw.get("time_limits") or {}
    gf_raw = raw.get("goldfish_review") or {}
    if not isinstance(tl_raw, dict) or not isinstance(gf_raw, dict) or not isinstance(pr, dict):
        raise PolicyError("정책 섹션 형식이 올바르지 않습니다")

    for k in ("task_warn_factor", "task_warn_min_extra_h", "task_stop_factor", "task_stop_min_extra_h", "bundle_grace_h"):
        if not _is_pos_num(tl_raw.get(k)):
            raise PolicyError(f"time_limits.{k}는 0보다 큰 숫자여야 합니다")
    if tl_raw["task_stop_factor"] < tl_raw["task_warn_factor"]:
        raise PolicyError("task_stop_factor는 task_warn_factor 이상이어야 합니다")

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
        raise PolicyError("goldfish_review 분류/버킷이 비었습니다")

    gf = GoldfishPolicy(
        prereview_required=bool(gf_raw.get("prereview_required", True)),
        prereview_max_findings=int(gf_raw.get("prereview_max_findings", 15)),
        prereview_category_ids=cat_ids,
        verify_buckets=buckets,
        stop_on_reverify_blocking=bool(gf_raw.get("stop_on_reverify_blocking", True)),
        reverify_skip_small_default=bool(gf_raw.get("reverify_skip_small_default", True)),
        reverify_small_max_diff_lines=int(gf_raw.get("reverify_small_max_diff_lines", 50)),
        reverify_small_max_diff_files=int(gf_raw.get("reverify_small_max_diff_files", 3)),
    )

    triggers_raw = raw.get("evolution_triggers") or []
    if not isinstance(triggers_raw, list) or not triggers_raw:
        raise PolicyError("evolution_triggers 목록이 필요합니다")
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
