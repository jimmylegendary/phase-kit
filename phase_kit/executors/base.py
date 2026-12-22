"""ExecutorAdapter interface, executor-neutral dispatch plans, normalized receipts, and unified acceptance decisions.

Separates worker self-reported claims (`NormalizedReceipt` with `audit_status="unverified"`) from
independently observed git audits (`guards.AuditReport`) and final `AcceptanceDecision` gates across
every backend (managed-worker, standing-worker, workflow-js, local-bench, harness-bundle).
"""
from __future__ import annotations

import abc
import fnmatch
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from phase_kit import guards

if TYPE_CHECKING:
    from phase_kit.compiler import CompiledRoundIR
    from phase_kit.schema import RoutingPolicy


@dataclass(frozen=True)
class QuotaSnapshot:
    pools: dict[str, dict[str, Any]] = field(default_factory=dict)
    source: str = "unprobed"


@dataclass(frozen=True)
class WorkerTarget:
    provider_model: str
    workspace_id: str | None = None
    mode_id: str | None = None
    notify_on_finish: bool = True
    reason: str = ""


@dataclass
class DispatchPlan:
    adapter: str
    kind: str  # "prereview" | "unit" | "round" | "bundle"
    round_name: str
    profile_name: str
    prompt: str
    unit_id: str | None = None
    target_workspace_id: str | None = None
    target_agent_id: str | None = None
    receipt_path: str | None = None
    baseline_path: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": "phase-kit-dispatch-plan/v1",
            "adapter": self.adapter,
            "kind": self.kind,
            "round_name": self.round_name,
            "profile_name": self.profile_name,
            "unit_id": self.unit_id,
            "target_workspace_id": self.target_workspace_id,
            "target_agent_id": self.target_agent_id,
            "receipt_path": self.receipt_path,
            "baseline_path": self.baseline_path,
            "metadata": self.metadata,
            "prompt": self.prompt,
        }


@dataclass
class NormalizedReceipt:
    round_name: str
    profile_name: str
    unit_id: str
    verdict: str  # "done" | "partial" | "blocked"
    files: list[str]
    commits: list[str]
    req_map: list[dict[str, Any]]
    commands: list[Any]
    evidence: Any
    blockers: list[str]
    summary: str
    guide_delta: str = ""
    adapter: str = "unknown"
    audit_status: str = "unverified"  # "unverified" | "passed" | "failed"
    audit_violations: list[str] = field(default_factory=list)

    @property
    def audit_passed(self) -> bool:
        return self.audit_status == "passed"

    @audit_passed.setter
    def audit_passed(self, val: bool) -> None:
        self.audit_status = "passed" if val else "failed"

    @classmethod
    def from_dict(cls, raw: dict[str, Any], *, adapter: str = "unknown") -> NormalizedReceipt:
        norm_rm, _ = guards.normalize_req_map(raw.get("req_map"))
        audit_status = "unverified"
        audit_violations: list[str] = []
        audit_raw = raw.get("audit")
        if isinstance(audit_raw, dict):
            st = audit_raw.get("status")
            if st in ("unverified", "passed", "failed"):
                audit_status = st
            elif isinstance(audit_raw.get("passed"), bool):
                audit_status = "passed" if audit_raw["passed"] else "failed"
            if isinstance(audit_raw.get("violations"), list):
                audit_violations = [str(v) for v in audit_raw["violations"]]
        return cls(
            round_name=str(raw.get("round") or ""),
            profile_name=str(raw.get("profile") or ""),
            unit_id=str(raw.get("unit_id") or ""),
            verdict=str(raw.get("verdict") or "blocked"),
            files=list(raw.get("files") or []) if isinstance(raw.get("files"), list) else [],
            commits=list(raw.get("commits") or []) if isinstance(raw.get("commits"), list) else [],
            req_map=norm_rm or [],
            commands=list(raw.get("commands") or []) if isinstance(raw.get("commands"), list) else [],
            evidence=raw.get("evidence"),
            blockers=list(raw.get("blockers") or []) if isinstance(raw.get("blockers"), list) else [],
            summary=str(raw.get("summary") or ""),
            guide_delta=str(raw.get("guide_delta") or ""),
            adapter=str(raw.get("adapter") or adapter),
            audit_status=audit_status,
            audit_violations=audit_violations,
        )

    def to_receipt_json(self, *, include_audit: bool = True) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "round": self.round_name,
            "profile": self.profile_name,
            "unit_id": self.unit_id,
            "verdict": self.verdict,
            "files": self.files,
            "commits": self.commits,
            "req_map": self.req_map,
            "commands": self.commands,
            "evidence": self.evidence,
            "blockers": self.blockers,
            "summary": self.summary,
            "guide_delta": self.guide_delta,
        }
        if include_audit:
            payload["adapter"] = self.adapter
            payload["audit"] = {
                "status": self.audit_status,
                "violations": list(self.audit_violations),
            }
        return payload


@dataclass
class AcceptanceDecision:
    accepted: bool
    round_name: str
    profile_name: str
    unit_id: str
    attempt_id: str
    adapter: str
    worker_receipt: NormalizedReceipt
    audit_report: guards.AuditReport
    reverify_blocking: int = 0
    halt_reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": "phase-kit-acceptance-decision/v1",
            "accepted": self.accepted,
            "round_name": self.round_name,
            "profile_name": self.profile_name,
            "unit_id": self.unit_id,
            "attempt_id": self.attempt_id,
            "adapter": self.adapter,
            "reverify_blocking": self.reverify_blocking,
            "halt_reason": self.halt_reason,
            "worker_receipt": self.worker_receipt.to_receipt_json(include_audit=True),
            "audit_report": self.audit_report.to_dict(),
        }


def _matches_pool_pattern(candidate_model: str, pool_pat: str) -> bool:
    if candidate_model == pool_pat or fnmatch.fnmatch(candidate_model, pool_pat):
        return True
    if candidate_model.startswith(pool_pat + "-") or candidate_model.startswith(pool_pat + ":"):
        return True
    return False


def validate_worker_against_routing(
    candidate_model: str,
    routing_policy: RoutingPolicy | None,
    *,
    quota: QuotaSnapshot | None = None,
) -> None:
    """Enforce forbidden_patterns, allowed_pools, and quota floors when the project pack declares a routing_policy."""
    if routing_policy is None:
        return
    for pat in routing_policy.forbidden_patterns:
        if fnmatch.fnmatch(candidate_model, pat) or pat in candidate_model:
            raise ValueError(
                f"Routing policy violation: model '{candidate_model}' matches forbidden pattern '{pat}'"
            )
    matched_pool: str | None = None
    if routing_policy.allowed_pools:
        for pool in routing_policy.allowed_pools:
            if _matches_pool_pattern(candidate_model, pool):
                matched_pool = pool
                break
        if matched_pool is None:
            raise ValueError(
                f"Routing policy violation: model '{candidate_model}' is not in allowed_pools ({list(routing_policy.allowed_pools)})"
            )

    if quota is not None and quota.pools:
        pool_key = matched_pool if (matched_pool and matched_pool in quota.pools) else (
            candidate_model if candidate_model in quota.pools else ("default" if "default" in quota.pools else None)
        )
        if pool_key is not None and isinstance(quota.pools.get(pool_key), dict):
            pinfo = quota.pools[pool_key]
            rem = pinfo.get("remainingPct")
            if pinfo.get("exhausted") is True or (isinstance(rem, (int, float)) and float(rem) <= 0):
                raise ValueError(f"Routing policy quota violation: pool '{pool_key}' is exhausted")
            min_share = routing_policy.min_pool_share.get(pool_key)
            if min_share is not None and isinstance(rem, (int, float)) and float(rem) < float(min_share) * 100.0:
                raise ValueError(
                    f"Routing policy quota violation: pool '{pool_key}' remainingPct ({rem}%) is below floor ({min_share * 100.0}%)"
                )


class ExecutorAdapter(abc.ABC):
    """Abstract adapter interface shared across all execution backends."""

    name: str = "abstract"

    def check_capacity(self, ir: CompiledRoundIR) -> QuotaSnapshot:
        return QuotaSnapshot(pools={}, source="not_configured")

    def select_worker(
        self,
        ir: CompiledRoundIR,
        candidate_model: str,
        *,
        quota: QuotaSnapshot | None = None,
    ) -> WorkerTarget:
        validate_worker_against_routing(candidate_model, ir.pack.routing_policy, quota=quota)
        return WorkerTarget(
            provider_model=candidate_model,
            workspace_id=ir.target_workspace_id,
            notify_on_finish=True,
            reason="routing_policy_checked" if ir.pack.routing_policy else "unrestricted_default",
        )

    def begin_unit(
        self,
        ir: CompiledRoundIR,
        unit_id: str,
        *,
        receipt_path: str | Path | None = None,
        attempt_id: str | None = None,
    ) -> guards.UnitBaseline:
        """Capture pre-execution git snapshots and receipt state for unified empirical audit."""
        matches = [u for u in ir.spec["units"] if u["id"] == unit_id]
        if not matches:
            known = ", ".join(u["id"] for u in ir.spec["units"])
            raise ValueError(f"Unit '{unit_id}' not found in round spec (available units: {known})")
        rcpt = (
            guards.validate_receipt_path_outside_repos(receipt_path, ir.profile, all_profiles=ir.all_profiles)
            if receipt_path is not None
            else ir.default_receipt_path(unit_id)
        )
        return guards.capture_unit_baseline(
            round_name=ir.spec["meta"]["name"],
            profile=ir.profile,
            unit_id=unit_id,
            receipt_path=rcpt,
            attempt_id=attempt_id,
            all_profiles=ir.all_profiles,
        )

    def verify_and_accept_unit(
        self,
        ir: CompiledRoundIR,
        unit_id: str,
        baseline: guards.UnitBaseline,
        *,
        reverify_blocking: int = 0,
    ) -> AcceptanceDecision:
        """Run the independent 6-point empirical git audit against a captured UnitBaseline and emit an AcceptanceDecision."""
        matches = [u for u in ir.spec["units"] if u["id"] == unit_id]
        if not matches:
            raise ValueError(f"Unit '{unit_id}' not found in round spec")
        unit = matches[0]
        if baseline.round_name != ir.spec["meta"]["name"] or baseline.unit_id != unit_id:
            raise ValueError(
                f"Baseline mismatch: baseline is for {baseline.round_name}/{baseline.unit_id}, expected {ir.spec['meta']['name']}/{unit_id}"
            )

        audit = guards.audit_unit_execution(
            round_name=ir.spec["meta"]["name"],
            profile=ir.profile,
            unit=unit,
            receipt_path=baseline.receipt_path,
            before_snapshots=baseline.repos,
            pack=ir.pack,
            all_profiles=ir.all_profiles,
            policy=ir.policy,
            preexisting_receipt_sha256=baseline.preexisting_receipt_sha256,
            expected_attempt_id=baseline.attempt_id,
        )
        norm = (
            NormalizedReceipt.from_dict(audit.receipt, adapter=self.name)
            if audit.receipt is not None
            else NormalizedReceipt(
                round_name=ir.spec["meta"]["name"],
                profile_name=ir.profile["name"],
                unit_id=unit_id,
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
        norm.audit_status = "passed" if audit.passed else "failed"
        norm.audit_violations = [f"{v.code}: {v.message}" for v in audit.violations]

        halt_reason: str | None = None
        if not audit.passed:
            codes = ", ".join(v.code for v in audit.violations)
            halt_reason = f"Unit {unit_id} empirical audit violation ({codes}) — downstream pipeline halted"
        elif reverify_blocking > 0 and ir.policy.goldfish.stop_on_reverify_blocking:
            halt_reason = f"Unit {unit_id} reverify blocker(s) remaining ({reverify_blocking}) — halted per policy"
        elif norm.verdict != "done":
            halt_reason = f"Unit {unit_id} verdict={norm.verdict} — not accepted as done"

        return AcceptanceDecision(
            accepted=(halt_reason is None and audit.passed and norm.verdict == "done"),
            round_name=ir.spec["meta"]["name"],
            profile_name=ir.profile["name"],
            unit_id=unit_id,
            attempt_id=baseline.attempt_id,
            adapter=self.name,
            worker_receipt=norm,
            audit_report=audit,
            reverify_blocking=reverify_blocking,
            halt_reason=halt_reason,
        )

    def prepare_round(self, ir: CompiledRoundIR) -> DispatchPlan:
        raise NotImplementedError(f"Adapter '{self.name}' dispatches per-unit; use prepare_unit() instead")

    @abc.abstractmethod
    def prepare_prereview(self, ir: CompiledRoundIR) -> DispatchPlan:
        raise NotImplementedError

    @abc.abstractmethod
    def prepare_unit(
        self,
        ir: CompiledRoundIR,
        unit_id: str,
        *,
        receipt_path: str | Path | None = None,
    ) -> DispatchPlan:
        raise NotImplementedError
