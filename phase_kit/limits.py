"""시간 한도 규칙 판정기 (정책 팩 기반).

기본값은 policies/default-phase-policy.yaml을 따르며, 다른 정책 팩을 주입해 한도 계수를 교체할 수 있다.
"""
from __future__ import annotations

import sys
from dataclasses import dataclass
from datetime import datetime

from phase_kit import policy as policy_mod
from phase_kit import timeutil as tu

OK, WARN, STOP = "ok", "warn", "stop"
_SEVERITY = {OK: 0, WARN: 1, STOP: 2}
_EPS_S = 1e-6


def _tl(pol: policy_mod.PhasePolicy | policy_mod.TimeLimitsPolicy | None) -> policy_mod.TimeLimitsPolicy:
    if pol is None:
        return policy_mod.load_policy().time_limits
    if isinstance(pol, policy_mod.PhasePolicy):
        return pol.time_limits
    return pol


def worst(*judgements: str | None) -> str:
    best = OK
    for j in judgements:
        if j is not None and _SEVERITY[j] > _SEVERITY[best]:
            best = j
    return best


def warn_at(hours: float, pol: policy_mod.PhasePolicy | policy_mod.TimeLimitsPolicy | None = None) -> float:
    tl = _tl(pol)
    return max(tl.task_warn_factor * hours, hours + tl.task_warn_min_extra_h)


def stop_at(hours: float, pol: policy_mod.PhasePolicy | policy_mod.TimeLimitsPolicy | None = None) -> float:
    tl = _tl(pol)
    return max(tl.task_stop_factor * hours, hours + tl.task_stop_min_extra_h)


def _exceeds(value_h: float, limit_h: float) -> bool:
    return value_h * 3600.0 > limit_h * 3600.0 + _EPS_S


def judge_task(
    hours: float,
    elapsed_h: float,
    approval_wait_h: float = 0.0,
    pol: policy_mod.PhasePolicy | policy_mod.TimeLimitsPolicy | None = None,
) -> str:
    if hours <= 0:
        raise ValueError("계획 소요(hours)는 0보다 커야 합니다")
    effective = elapsed_h - approval_wait_h
    if _exceeds(effective, stop_at(hours, pol)):
        return STOP
    if _exceeds(effective, warn_at(hours, pol)):
        return WARN
    return OK


@dataclass(frozen=True)
class BundleLimit:
    t0: datetime
    total_h: float
    approval_wait_h: float
    grace_h: float
    expected_done: datetime
    deadline: datetime
    elapsed_h: float
    judgement: str


def bundle_deadline(
    t0: datetime,
    total_h: float,
    approval_wait_h: float = 0.0,
    pol: policy_mod.PhasePolicy | policy_mod.TimeLimitsPolicy | None = None,
) -> datetime:
    tl = _tl(pol)
    return tu.add_hours(t0, total_h + tl.bundle_grace_h + approval_wait_h)


def judge_bundle(
    t0: datetime,
    total_h: float,
    now: datetime,
    approval_wait_h: float = 0.0,
    pol: policy_mod.PhasePolicy | policy_mod.TimeLimitsPolicy | None = None,
) -> BundleLimit:
    if total_h <= 0:
        raise ValueError("묶음 총 예상(total)은 0보다 커야 합니다")
    tl = _tl(pol)
    elapsed = tu.hours_between(t0, now) - approval_wait_h
    if _exceeds(elapsed, total_h + tl.bundle_grace_h):
        judgement = STOP
    elif _exceeds(elapsed, total_h):
        judgement = WARN
    else:
        judgement = OK
    return BundleLimit(
        t0=t0,
        total_h=total_h,
        approval_wait_h=approval_wait_h,
        grace_h=tl.bundle_grace_h,
        expected_done=tu.add_hours(t0, total_h + approval_wait_h),
        deadline=bundle_deadline(t0, total_h, approval_wait_h, tl),
        elapsed_h=elapsed,
        judgement=judgement,
    )


def _rule_note(hours: float, tl: policy_mod.TimeLimitsPolicy) -> str:
    w_by_factor = tl.task_warn_factor * hours >= hours + tl.task_warn_min_extra_h
    s_by_factor = tl.task_stop_factor * hours >= hours + tl.task_stop_min_extra_h
    w_min = round(tl.task_warn_min_extra_h * 60)
    s_h = tu.fmt_hours(tl.task_stop_min_extra_h).replace("h", "시간")
    warn_note = (
        f"계획 {tu.fmt_hours(hours)}×{tu.fmt_num(tl.task_warn_factor)}"
        if w_by_factor
        else f"계획 {tu.fmt_hours(hours)}+{w_min}분(최소 규칙)"
    )
    stop_note = (
        f"계획 {tu.fmt_hours(hours)}×{tu.fmt_num(tl.task_stop_factor)}"
        if s_by_factor
        else f"계획 {tu.fmt_hours(hours)}+{s_h}(최소 규칙)"
    )
    return f"1단 경고 {tu.fmt_hours(warn_at(hours, tl))}({warn_note}), 2단 정지 {tu.fmt_hours(stop_at(hours, tl))}({stop_note})"


def explain_task(
    hours: float,
    elapsed_h: float,
    approval_wait_h: float = 0.0,
    pol: policy_mod.PhasePolicy | policy_mod.TimeLimitsPolicy | None = None,
) -> str:
    tl = _tl(pol)
    judgement = judge_task(hours, elapsed_h, approval_wait_h, tl)
    effective = elapsed_h - approval_wait_h
    wait_note = f"(승인 대기 {tu.fmt_hours(approval_wait_h)} 뺌) " if approval_wait_h else ""
    head = f"경과 {wait_note}{tu.fmt_hours(effective)}"
    if judgement == STOP:
        return f"stop {head} — 2단 정지 기준을 넘었습니다. 그 task를 멈추고 보고하세요. {_rule_note(hours, tl)}"
    if judgement == WARN:
        return f"warn {head} — 1단 경고 기준을 넘었습니다. 원인을 보고 다시 계획하세요. {_rule_note(hours, tl)}"
    return f"ok {head} — 기준 안입니다. {_rule_note(hours, tl)}"


def explain_bundle(lim: BundleLimit, now: datetime) -> str:
    wait = f" + 승인 대기 {tu.fmt_hours(lim.approval_wait_h)}" if lim.approval_wait_h else ""
    rule = (
        f"전체 한도 {tu.fmt_human(lim.deadline)} "
        f"(T0 {tu.fmt_human(lim.t0)} + 총 예상 {tu.fmt_hours(lim.total_h)} + {tu.fmt_hours(lim.grace_h)}{wait}), "
        f"예상 완료 {tu.fmt_human(lim.expected_done)}"
    )
    head = f"지금 {tu.fmt_human(now)} 실효 경과 {tu.fmt_hours(lim.elapsed_h)}"
    if lim.judgement == STOP:
        return f"stop {head} — 전체 한도를 넘었습니다. 모든 작업을 멈추고 보고하세요. {rule}"
    if lim.judgement == WARN:
        return f"warn {head} — 예상 완료를 넘었습니다(전체 한도 안). 원인과 남은 시간을 보고하세요. {rule}"
    return f"ok {head} — 예상 안입니다. {rule}"


def _build_parser():
    parser = tu.make_parser(
        "python -m phase_kit.limits",
        "시간 한도 판정(task 1단·2단, 묶음 전체). 첫 단어가 ok|warn|stop 이다.",
        error_exit=1,
    )
    parser.add_argument("--policy", default=None, help="정책 팩 YAML 경로(기본: default-phase-policy.yaml)")
    sub = parser.add_subparsers(dest="cmd", required=True, title="명령", metavar="<명령>")
    task = sub.add_parser("task", help="task 경과 판정")
    task.add_argument("hours", type=float, help="계획 소요(시간)")
    task.add_argument("elapsed_h", type=float, help="경과(시간, 그 task 시작부터)")
    task.add_argument("--wait", type=float, default=0.0, help="승인 대기(시간)")
    bundle = sub.add_parser("bundle", help="묶음 전체 한도 판정")
    bundle.add_argument("--t0", required=True, help="승인 시각(ISO 8601, 시간대 필수)")
    bundle.add_argument("--total", required=True, type=float, help="총 예상(시간)")
    bundle.add_argument("--wait", type=float, default=0.0, help="승인 대기(시간)")
    bundle.add_argument("--now", default=None, help="기준 시각(ISO 8601, 기본: 지금)")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    try:
        pol = policy_mod.load_policy(args.policy)
        if args.cmd == "task":
            if args.hours <= 0:
                raise ValueError("hours는 0보다 커야 합니다")
            if args.elapsed_h < 0:
                raise ValueError("elapsed_h는 0 이상이어야 합니다")
            if args.wait < 0:
                raise ValueError("--wait는 0 이상이어야 합니다")
            print(explain_task(args.hours, args.elapsed_h, args.wait, pol))
            return 0
        t0 = tu.parse_iso(args.t0, "--t0")
        now = tu.parse_iso(args.now, "--now") if args.now else tu.now_utc()
        if args.total <= 0:
            raise ValueError("--total은 0보다 커야 합니다")
        if args.wait < 0:
            raise ValueError("--wait는 0 이상이어야 합니다")
        print(explain_bundle(judge_bundle(t0, args.total, now, args.wait, pol), now))
        return 0
    except (ValueError, tu.TimeError, policy_mod.PolicyError) as exc:
        print(f"오류: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
