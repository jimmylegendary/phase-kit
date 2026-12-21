"""Policy-driven time budget evaluator (task tier-1 warn, tier-2 stop, and phase bundle deadline).

Defaults to policies/default-phase-policy.yaml; callers may inject a custom PhasePolicy or TimeLimitsPolicy.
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
        raise ValueError("Planned duration (hours) must be greater than 0")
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
        raise ValueError("Bundle total hours (total) must be greater than 0")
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
    s_h = tu.fmt_hours(tl.task_stop_min_extra_h)
    warn_note = (
        f"planned {tu.fmt_hours(hours)}x{tu.fmt_num(tl.task_warn_factor)}"
        if w_by_factor
        else f"planned {tu.fmt_hours(hours)}+{w_min}m (min-floor rule)"
    )
    stop_note = (
        f"planned {tu.fmt_hours(hours)}x{tu.fmt_num(tl.task_stop_factor)}"
        if s_by_factor
        else f"planned {tu.fmt_hours(hours)}+{s_h} (min-floor rule)"
    )
    return f"tier-1 warn {tu.fmt_hours(warn_at(hours, tl))} ({warn_note}), tier-2 stop {tu.fmt_hours(stop_at(hours, tl))} ({stop_note})"


def explain_task(
    hours: float,
    elapsed_h: float,
    approval_wait_h: float = 0.0,
    pol: policy_mod.PhasePolicy | policy_mod.TimeLimitsPolicy | None = None,
) -> str:
    tl = _tl(pol)
    judgement = judge_task(hours, elapsed_h, approval_wait_h, tl)
    effective = elapsed_h - approval_wait_h
    wait_note = f"(minus {tu.fmt_hours(approval_wait_h)} approval wait) " if approval_wait_h else ""
    head = f"elapsed {wait_note}{tu.fmt_hours(effective)}"
    if judgement == STOP:
        return f"stop {head} — exceeded tier-2 stop threshold. Halt this task and report. {_rule_note(hours, tl)}"
    if judgement == WARN:
        return f"warn {head} — exceeded tier-1 warning threshold. Diagnose and re-plan. {_rule_note(hours, tl)}"
    return f"ok {head} — within budget. {_rule_note(hours, tl)}"


def explain_bundle(lim: BundleLimit, now: datetime) -> str:
    wait = f" + {tu.fmt_hours(lim.approval_wait_h)} approval wait" if lim.approval_wait_h else ""
    rule = (
        f"bundle deadline {tu.fmt_human(lim.deadline)} "
        f"(T0 {tu.fmt_human(lim.t0)} + approved total {tu.fmt_hours(lim.total_h)} + {tu.fmt_hours(lim.grace_h)}{wait}), "
        f"planned finish {tu.fmt_human(lim.expected_done)}"
    )
    head = f"now {tu.fmt_human(now)} effective elapsed {tu.fmt_hours(lim.elapsed_h)}"
    if lim.judgement == STOP:
        return f"stop {head} — exceeded phase bundle deadline. Halt all work and report. {rule}"
    if lim.judgement == WARN:
        return f"warn {head} — past planned finish (within bundle deadline). Report root cause and remaining estimate. {rule}"
    return f"ok {head} — within planned schedule. {rule}"


def _build_parser():
    parser = tu.make_parser(
        "python -m phase_kit.limits",
        "Evaluate task tier-1/tier-2 and phase bundle time limits. First output token is ok|warn|stop.",
        error_exit=1,
    )
    parser.add_argument("--policy", default=None, help="Path to phase policy YAML (default: default-phase-policy.yaml)")
    sub = parser.add_subparsers(dest="cmd", required=True, metavar="<command>")
    task = sub.add_parser("task", help="Evaluate single task elapsed hours")
    task.add_argument("hours", type=float, help="Planned duration in hours")
    task.add_argument("elapsed_h", type=float, help="Elapsed hours since task start")
    task.add_argument("--wait", type=float, default=0.0, help="User approval wait hours to subtract")
    bundle = sub.add_parser("bundle", help="Evaluate phase bundle deadline")
    bundle.add_argument("--t0", required=True, help="Approval timestamp (ISO 8601 with timezone)")
    bundle.add_argument("--total", required=True, type=float, help="Approved total hours")
    bundle.add_argument("--wait", type=float, default=0.0, help="User approval wait hours to subtract")
    bundle.add_argument("--now", default=None, help="Reference timestamp (ISO 8601; defaults to current UTC)")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    try:
        pol = policy_mod.load_policy(args.policy)
        if args.cmd == "task":
            if args.hours <= 0:
                raise ValueError("hours must be greater than 0")
            if args.elapsed_h < 0:
                raise ValueError("elapsed_h must be >= 0")
            if args.wait < 0:
                raise ValueError("--wait must be >= 0")
            print(explain_task(args.hours, args.elapsed_h, args.wait, pol))
            return 0
        t0 = tu.parse_iso(args.t0, "--t0")
        now = tu.parse_iso(args.now, "--now") if args.now else tu.now_utc()
        if args.total <= 0:
            raise ValueError("--total must be greater than 0")
        if args.wait < 0:
            raise ValueError("--wait must be >= 0")
        print(explain_bundle(judge_bundle(t0, args.total, now, args.wait, pol), now))
        return 0
    except (ValueError, tu.TimeError, policy_mod.PolicyError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
