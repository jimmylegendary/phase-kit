"""Adapter-universal pre-execution snapshot and post-execution empirical acceptance CLI.

Enforces the unified `snapshot -> dispatch -> collect -> audit -> accept` pipeline across EVERY executor
adapter (managed-worker, standing-worker, workflow-js, local-bench, harness-bundle) so worker self-reports
never unlock downstream units without passing the 6-point empirical git audit.

CLI:
  python -m phase_kit.audit snapshot <round.yaml> --unit <ID> [--pack <dir>] [--receipt-path <json>] -o <baseline.json>
  python -m phase_kit.audit verify <round.yaml> --unit <ID> --baseline <baseline.json> [--pack <dir>] [-o <decision.json>]
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from phase_kit import compiler
from phase_kit.executors import get_adapter


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="python -m phase_kit.audit",
        description="Capture pre-execution git baselines and run independent 6-point empirical acceptance audits for any adapter.",
    )
    sub = ap.add_subparsers(dest="cmd", required=True, metavar="<command>")

    p_snap = sub.add_parser("snapshot", help="Capture pre-execution repository baseline before dispatching a unit")
    p_snap.add_argument("spec", help="Path to round spec YAML")
    p_snap.add_argument("--unit", required=True, help="Target unit ID")
    p_snap.add_argument("--pack", default=None, help="Project pack directory or pack.yaml")
    p_snap.add_argument("--policy", default=None, help="Phase policy YAML path")
    p_snap.add_argument("--adapter", default="managed-worker", help="Executor adapter name")
    p_snap.add_argument("--receipt-path", dest="receipt_path", default=None, help="External worker receipt JSON path")
    p_snap.add_argument("--attempt-id", dest="attempt_id", default=None, help="Explicit attempt identifier")
    p_snap.add_argument("-o", "--output", required=True, help="Output baseline JSON path (outside all repositories)")

    p_ver = sub.add_parser("verify", help="Audit worker receipt and live git worktrees against a captured baseline")
    p_ver.add_argument("spec", help="Path to round spec YAML")
    p_ver.add_argument("--unit", required=True, help="Target unit ID")
    p_ver.add_argument("--baseline", required=True, help="Path to baseline JSON created by 'snapshot'")
    p_ver.add_argument("--pack", default=None, help="Project pack directory or pack.yaml")
    p_ver.add_argument("--policy", default=None, help="Phase policy YAML path")
    p_ver.add_argument("--adapter", default="managed-worker", help="Executor adapter name")
    p_ver.add_argument("--reverify-blocking", dest="reverify_blocking", type=int, default=0, help="Remaining goldfish reverify blockers")
    p_ver.add_argument("-o", "--output", default=None, help="Optional output path for persisted AcceptanceDecision JSON")

    args = ap.parse_args(argv)
    try:
        ir = compiler.compile_round(args.spec, pack_path=args.pack, policy_path=args.policy)
        adapter = get_adapter(args.adapter)
        if args.cmd == "snapshot":
            baseline = adapter.begin_unit(
                ir,
                args.unit,
                receipt_path=args.receipt_path,
                attempt_id=args.attempt_id,
            )
            out_p = Path(args.output)
            out_p.parent.mkdir(parents=True, exist_ok=True)
            out_p.write_text(json.dumps(baseline.to_dict(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            sys.stdout.write(f"Baseline captured: unit={args.unit} attempt={baseline.attempt_id} -> {out_p}\n")
            return 0

        raw_base = json.loads(Path(args.baseline).read_text(encoding="utf-8"))
        from phase_kit.guards import UnitBaseline

        baseline = UnitBaseline.from_dict(raw_base)
        decision = adapter.verify_and_accept_unit(
            ir,
            args.unit,
            baseline,
            reverify_blocking=args.reverify_blocking,
        )
        payload = json.dumps(decision.to_dict(), ensure_ascii=False, indent=2) + "\n"
        if args.output:
            out_p = Path(args.output)
            out_p.parent.mkdir(parents=True, exist_ok=True)
            out_p.write_text(payload, encoding="utf-8")
        sys.stdout.write(payload)
        return 0 if decision.accepted else 2
    except Exception as exc:
        sys.stderr.write(f"error: {exc}\n")
        return 1


if __name__ == "__main__":
    sys.exit(main())
