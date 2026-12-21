"""[Bench B] /tmp 합성 멀티레포·멀티세션 샌드박스 및 8대 고장주입(Fault-Injection) 자동 채점 시험."""
from __future__ import annotations

from phase_kit import bench


def test_multirepo_multisession_fault_injection_bench_suite():
    report = bench.run_all_bench_scenarios()
    assert report["total"] == 8
    failed = [s for s in report["scenarios"] if not s["passed"]]
    assert not failed, f"벤치 실패 시나리오: {failed}"
    assert report["all_passed"] is True
