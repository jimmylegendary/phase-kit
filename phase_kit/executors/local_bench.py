"""Isolated local sandbox and fault-injection benchmark executor adapter.

Executes the unified `begin_unit -> worker_callback -> verify_and_accept_unit -> real gate_callback`
lifecycle so every benchmark run exercises the exact same baseline, stale-receipt anti-reuse,
6-point empirical git audit, and acceptance decision contract as external executors.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from phase_kit import guards
from phase_kit.compiler import CompiledRoundIR
from phase_kit.executors.base import AcceptanceDecision, DispatchPlan, ExecutorAdapter, NormalizedReceipt
from phase_kit.executors.managed_worker import ManagedWorkerAdapter


@dataclass
class LocalBenchRunResult:
    round_name: str
    receipts: list[NormalizedReceipt] = field(default_factory=list)
    audits: dict[str, guards.AuditReport] = field(default_factory=dict)
    decisions: dict[str, AcceptanceDecision] = field(default_factory=dict)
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
            baseline = self.begin_unit(ir, uid, receipt_path=rcpt_path)

            cb = worker_callbacks.get(uid)
            if cb is None:
                res.stopped_reason = f"No worker callback registered for unit {uid}"
                break
            cb(dplan)

            rem_blocks = reverify_callback(uid) if reverify_callback is not None else 0
            decision = self.verify_and_accept_unit(
                ir,
                uid,
                baseline,
                reverify_blocking=rem_blocks,
            )
            res.decisions[uid] = decision
            res.audits[uid] = decision.audit_report
            res.receipts.append(decision.worker_receipt)

            if not decision.audit_report.passed:
                res.stopped_reason = decision.halt_reason
                break
            if rem_blocks > 0 and ir.policy.goldfish.stop_on_reverify_blocking:
                res.stopped_reason = decision.halt_reason
                break
            if decision.worker_receipt.verdict == "blocked" and unit.get("stop_on_blocked", False):
                res.stopped_reason = f"Unit {uid} verdict=blocked (stop_on_blocked=True) — halted"
                break
            if not decision.accepted:
                res.stopped_reason = decision.halt_reason
                break

        if res.stopped_reason is None:
            for gate in ir.spec["gates"]:
                gname = gate["name"]
                if gate_callback is None:
                    res.gate_verdicts[gname] = "not_run"
                    if gate.get("stop_on_fail") or ir.policy.require_regression_gate:
                        res.stopped_reason = f"Gate '{gname}' was not executed (no gate_callback provided) — refusing unverified pass"
                        break
                    continue
                res.gates_executed.append(gname)
                gverdict = gate_callback(gname)
                res.gate_verdicts[gname] = gverdict
                if gate.get("stop_on_fail") and gverdict != "pass":
                    res.stopped_reason = f"Gate {gname} failed ({gverdict}) — halted"
                    break

        return res
