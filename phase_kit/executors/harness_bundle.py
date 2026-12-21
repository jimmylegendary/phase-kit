"""Standardized external harness bundle adapter and recorded-round replay equivalence comparator.

- Serializes CompiledRoundIR into a portable bundle (`phase-kit-round-bundle/v1`) consumable by external CLI harnesses.
- Provides compare_recorded_round() to verify acceptance equivalence between receipts recorded by an earlier
  backend (e.g., managed-worker or local-bench) and a candidate backend during migration or regression testing.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from phase_kit import guards
from phase_kit.compiler import CompiledRoundIR
from phase_kit.executors.base import DispatchPlan, ExecutorAdapter, NormalizedReceipt


@dataclass(frozen=True)
class ReplayComparison:
    equivalent: bool
    mismatches: tuple[str, ...]


def compare_recorded_round(
    baseline: list[NormalizedReceipt],
    candidate: list[NormalizedReceipt],
) -> ReplayComparison:
    """Compare acceptance equivalence between baseline round receipts and candidate executor receipts."""
    diffs: list[str] = []
    if len(baseline) != len(candidate):
        diffs.append(f"Executed unit count mismatch: baseline={len(baseline)}, candidate={len(candidate)}")
    for b, c in zip(baseline, candidate):
        if b.unit_id != c.unit_id:
            diffs.append(f"Unit order mismatch: {b.unit_id} != {c.unit_id}")
            continue
        if b.verdict != c.verdict:
            diffs.append(f"Unit {b.unit_id} verdict mismatch: {b.verdict} != {c.verdict}")
        if b.audit_passed != c.audit_passed:
            diffs.append(f"Unit {b.unit_id} audit_passed mismatch: {b.audit_passed} != {c.audit_passed}")
        b_done = {r.get("item") for r in b.req_map if isinstance(r, dict) and r.get("status") == "done"}
        c_done = {r.get("item") for r in c.req_map if isinstance(r, dict) and r.get("status") == "done"}
        if b_done != c_done:
            diffs.append(f"Unit {b.unit_id} completed acceptance item set mismatch: {sorted(b_done)} != {sorted(c_done)}")
    return ReplayComparison(equivalent=len(diffs) == 0, mismatches=tuple(diffs))


class HarnessBundleAdapter(ExecutorAdapter):
    name = "harness-bundle"

    def build_bundle_dict(self, ir: CompiledRoundIR) -> dict[str, Any]:
        return {
            "schema": "phase-kit-round-bundle/v1",
            "round_name": ir.spec["meta"]["name"],
            "description": ir.spec["meta"]["description"],
            "policy": {
                "name": ir.policy.name,
                "version": ir.policy.version,
                "time_limits": ir.policy.time_limits.__dict__,
                "stop_on_reverify_blocking": ir.policy.goldfish.stop_on_reverify_blocking,
            },
            "pack": ir.pack.name,
            "profile": ir.profile["name"],
            "target_workspace_id": ir.target_workspace_id,
            "repos": ir.profile["repos"],
            "write_scope": ir.profile.get("write_scope") or {},
            "receipt_contract": ir.receipt_contract.schema_id,
            "units": [
                {
                    "id": u["id"],
                    "title": u["title"],
                    "group": u["group"],
                    "accept": u["accept"],
                    "prompt": u["prompt"],
                    "smoke": u["smoke"],
                    "receipt_path": str(ir.default_receipt_path(u["id"])),
                }
                for u in ir.spec["units"]
            ],
            "gates": ir.spec["gates"],
        }

    def prepare_prereview(self, ir: CompiledRoundIR) -> DispatchPlan:
        bundle = self.build_bundle_dict(ir)
        return DispatchPlan(
            adapter=self.name,
            kind="prereview",
            round_name=ir.spec["meta"]["name"],
            profile_name=ir.profile["name"],
            prompt=json.dumps({"stage": "prereview", "bundle": bundle}, ensure_ascii=False, indent=2) + "\n",
            target_workspace_id=ir.target_workspace_id,
            metadata={"bundle_schema": "phase-kit-round-bundle/v1", "stage": "prereview"},
        )

    def prepare_unit(
        self,
        ir: CompiledRoundIR,
        unit_id: str,
        *,
        receipt_path: str | Path | None = None,
    ) -> DispatchPlan:
        matches = [u for u in ir.spec["units"] if u["id"] == unit_id]
        if not matches:
            raise ValueError(f"Unit '{unit_id}' not found in round spec")
        rcpt = (
            guards.validate_receipt_path_outside_repos(receipt_path, ir.profile)
            if receipt_path is not None
            else ir.default_receipt_path(unit_id)
        )
        bundle = self.build_bundle_dict(ir)
        payload = {"stage": "unit", "unit_id": unit_id, "receipt_path": str(rcpt), "bundle": bundle}
        return DispatchPlan(
            adapter=self.name,
            kind="unit",
            round_name=ir.spec["meta"]["name"],
            profile_name=ir.profile["name"],
            unit_id=unit_id,
            prompt=json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            target_workspace_id=ir.target_workspace_id,
            receipt_path=str(rcpt),
            metadata={"bundle_schema": "phase-kit-round-bundle/v1", "stage": "unit"},
        )
