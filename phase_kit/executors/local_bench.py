"""Isolated local sandbox and fault-injection benchmark executor adapter (runs full round verification without live agent runtimes).

Per unit:
1. Snapshot repository git states prior to execution (guards.take_repo_snapshots)
2. Invoke injected worker callback -> write external JSON receipt
3. Evaluate optional goldfish reverify callback -> halt immediately on remaining blockers per policy.goldfish.stop_on_reverify_blocking
4. Run 6-point empirical git audit (guards.audit_unit_execution) -> halt downstream pipeline on any violation
5. Execute end-of-round gates once all units pass
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from phase_kit import guards
from phase_kit.compiler import CompiledRoundIR
from phase_kit.executors.base import DispatchPlan, ExecutorAdapter, NormalizedReceipt
from phase_kit.executors.managed_worker import ManagedWorkerAdapter


@dataclass
class LocalBenchRunResult:
    round_name: str
    receipts: list[NormalizedReceipt] = field(default_factory=list)
    audits: dict[str, guards.AuditReport] = field(default_factory=dict)
    gates_executed: list[str] = field(default_factory=list)
    gate_verdicts: dict[str, str] = field(default_factory=dict)
    stopped_reason: str | None = None


WorkerCallback = Callable[[DispatchPlan], None]
ReverifyCallback = Callable[[str], int]  # unit_id -> remaining blocking count
GateCallback = Callable[[str], str]      # gate_name -> "pass" | "fail"


class LocalBenchAdapter(ExecutorAdapter):
    name = "local-bench"

    def __init__(self) -> None:
        self._prompt_delegate = ManagedWorkerAdapter()

    def prepare_prereview(self, ir: CompiledRoundIR) -> DispatchPlan:
        plan = self._prompt_delegate.prepare_prereview(ir)
        plan.adapter = self.name
        plan.metadata = {"mode": "isolated_local_bench"}
        return plan

    def prepare_unit(
        self,
        ir: CompiledRoundIR,
        unit_id: str,
        *,
        receipt_path: str | Path | None = None,
    ) -> DispatchPlan:
        plan = self._prompt_delegate.prepare_unit(ir, unit_id, receipt_path=receipt_path)
        plan.adapter = self.name
        plan.metadata = {"mode": "isolated_local_bench"}
        return plan

    def execute_round(
        self,
        ir: CompiledRoundIR,
        *,
        evidence_dir: Path,
        worker_callbacks: dict[str, WorkerCallback],
        reverify_callback: ReverifyCallback | None = None,
        gate_callback: GateCallback | None = None,
    ) -> LocalBenchRunResult:
        evidence_dir.mkdir(parents=True, exist_ok=True)
        res = LocalBenchRunResult(round_name=ir.spec["meta"]["name"])

        for unit in ir.spec["units"]:
            uid = unit["id"]
            if res.stopped_reason is not None:
                break
            rcpt_path = evidence_dir / f"{uid}-receipt.json"
            dplan = self.prepare_unit(ir, uid, receipt_path=rcpt_path)

            before_snaps = guards.take_repo_snapshots(ir.profile)
            cb = worker_callbacks.get(uid)
            if cb is None:
                res.stopped_reason = f"No worker callback registered for unit {uid}"
                break
            cb(dplan)

            audit = guards.audit_unit_execution(
                round_name=ir.spec["meta"]["name"],
                profile=ir.profile,
                unit=unit,
                receipt_path=rcpt_path,
                before_snapshots=before_snaps,
                pack=ir.pack,
                all_profiles=ir.all_profiles,
            )
            res.audits[uid] = audit

            norm = (
                NormalizedReceipt.from_dict(audit.receipt, adapter=self.name)
                if audit.receipt is not None
                else NormalizedReceipt(
                    round_name=ir.spec["meta"]["name"],
                    profile_name=ir.profile["name"],
                    unit_id=uid,
                    verdict="blocked",
                    files=[],
                    commits=[],
                    req_map=[],
                    commands=[],
                    evidence=None,
                    blockers=["Receipt missing or corrupted"],
                    summary="Receipt validation failed",
                    adapter=self.name,
                )
            )
            norm.audit_passed = audit.passed
            norm.audit_violations = [f"{v.code}: {v.message}" for v in audit.violations]
            res.receipts.append(norm)

            if not audit.passed:
                codes = ", ".join(v.code for v in audit.violations)
                res.stopped_reason = f"Unit {uid} empirical audit violation ({codes}) — downstream pipeline halted"
                break

            if reverify_callback is not None:
                remaining_blocks = reverify_callback(uid)
                if remaining_blocks > 0 and ir.policy.goldfish.stop_on_reverify_blocking:
                    res.stopped_reason = f"Unit {uid} reverify blocker(s) remaining ({remaining_blocks}) — halted per policy"
                    break

            if norm.verdict == "blocked" and unit.get("stop_on_blocked", False):
                res.stopped_reason = f"Unit {uid} verdict=blocked (stop_on_blocked=True) — halted"
                break

        if res.stopped_reason is None:
            for gate in ir.spec["gates"]:
                gname = gate["name"]
                res.gates_executed.append(gname)
                gverdict = gate_callback(gname) if gate_callback is not None else "pass"
                res.gate_verdicts[gname] = gverdict
                if gate.get("stop_on_fail") and gverdict != "pass":
                    res.stopped_reason = f"Gate {gname} failed ({gverdict}) — halted"
                    break

        return res
