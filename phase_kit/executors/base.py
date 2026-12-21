"""ExecutorAdapter interface and executor-neutral dispatch plan and receipt data structures.

Consumes CompiledRoundIR produced by phase_kit.compiler and emits dispatch plans or replayable bundles
for each execution backend (managed-worker, standing-worker, workflow-js, local-bench, harness-bundle).
"""
from __future__ import annotations

import abc
import fnmatch
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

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
    kind: str  # "prereview" | "unit" | "bundle"
    round_name: str
    profile_name: str
    prompt: str
    unit_id: str | None = None
    target_workspace_id: str | None = None
    target_agent_id: str | None = None
    receipt_path: str | None = None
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
    audit_passed: bool = True
    audit_violations: list[str] = field(default_factory=list)

    @classmethod
    def from_dict(cls, raw: dict[str, Any], *, adapter: str = "unknown") -> NormalizedReceipt:
        raw_rm = raw.get("req_map")
        norm_rm: list[dict[str, Any]] = []
        if isinstance(raw_rm, list):
            norm_rm = [dict(x) for x in raw_rm if isinstance(x, dict)]
        elif isinstance(raw_rm, dict):
            for k, v in raw_rm.items():
                if isinstance(v, dict):
                    norm_rm.append({**v, "item": str(k)})
        return cls(
            round_name=str(raw.get("round") or ""),
            profile_name=str(raw.get("profile") or ""),
            unit_id=str(raw.get("unit_id") or ""),
            verdict=str(raw.get("verdict") or "blocked"),
            files=list(raw.get("files") or []),
            commits=list(raw.get("commits") or []),
            req_map=norm_rm,
            commands=list(raw.get("commands") or []),
            evidence=raw.get("evidence"),
            blockers=list(raw.get("blockers") or []),
            summary=str(raw.get("summary") or ""),
            guide_delta=str(raw.get("guide_delta") or ""),
            adapter=adapter,
        )

    def to_receipt_json(self) -> dict[str, Any]:
        return {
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


def validate_worker_against_routing(
    candidate_model: str,
    routing_policy: RoutingPolicy | None,
) -> None:
    """Enforce forbidden model patterns only when the project pack explicitly declares a routing_policy."""
    if routing_policy is None:
        return
    for pat in routing_policy.forbidden_patterns:
        if fnmatch.fnmatch(candidate_model, pat) or pat in candidate_model:
            raise ValueError(
                f"Routing policy violation: model '{candidate_model}' matches forbidden pattern '{pat}'"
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
        validate_worker_against_routing(candidate_model, ir.pack.routing_policy)
        return WorkerTarget(
            provider_model=candidate_model,
            workspace_id=ir.target_workspace_id,
            notify_on_finish=True,
            reason="routing_policy_checked" if ir.pack.routing_policy else "unrestricted_default",
        )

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
