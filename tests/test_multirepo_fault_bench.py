"""Automated multi-repository, multi-session sandbox and 8-scenario fault-injection benchmark test."""
from __future__ import annotations

from phase_kit import bench


def test_multirepo_multisession_fault_injection_bench_suite():
    report = bench.run_all_bench_scenarios()
    assert report["total"] == 8
    failed = [s for s in report["scenarios"] if not s["passed"]]
    assert not failed, f"Failed benchmark scenarios: {failed}"
    assert report["all_passed"] is True
