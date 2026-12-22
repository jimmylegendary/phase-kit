"""Pluggable executor adapter registry."""
from __future__ import annotations

from phase_kit.executors.base import (
    AcceptanceDecision,
    DispatchPlan,
    ExecutorAdapter,
    NormalizedReceipt,
    QuotaSnapshot,
    WorkerTarget,
)
from phase_kit.executors.harness_bundle import HarnessBundleAdapter, ReplayComparison, compare_recorded_round
from phase_kit.executors.local_bench import LocalBenchAdapter, LocalBenchRunResult
from phase_kit.executors.managed_worker import ManagedWorkerAdapter
from phase_kit.executors.standing_worker import StandingWorkerAdapter
from phase_kit.executors.workflow_js import WorkflowJsAdapter

_ADAPTERS: dict[str, type[ExecutorAdapter]] = {
    ManagedWorkerAdapter.name: ManagedWorkerAdapter,
    StandingWorkerAdapter.name: StandingWorkerAdapter,
    WorkflowJsAdapter.name: WorkflowJsAdapter,
    LocalBenchAdapter.name: LocalBenchAdapter,
    HarnessBundleAdapter.name: HarnessBundleAdapter,
}


def available_adapters() -> tuple[str, ...]:
    return tuple(_ADAPTERS.keys())


def get_adapter(name: str) -> ExecutorAdapter:
    cls = _ADAPTERS.get(name)
    if cls is None:
        known = ", ".join(available_adapters())
        raise KeyError(f"Unknown executor adapter '{name}' (available: {known})")
    return cls()


__all__ = [
    "AcceptanceDecision",
    "DispatchPlan",
    "ExecutorAdapter",
    "HarnessBundleAdapter",
    "LocalBenchAdapter",
    "LocalBenchRunResult",
    "ManagedWorkerAdapter",
    "NormalizedReceipt",
    "QuotaSnapshot",
    "ReplayComparison",
    "StandingWorkerAdapter",
    "WorkerTarget",
    "WorkflowJsAdapter",
    "available_adapters",
    "compare_recorded_round",
    "get_adapter",
]
