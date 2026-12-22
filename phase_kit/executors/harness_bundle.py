"""Standardized external harness bundle adapter and recorded-round replay equivalence comparator.

- Serializes CompiledRoundIR into a complete portable bundle (`phase-kit-round-bundle/v1`) preserving
  common instructions, gate rules, models/efforts, stop conditions, and receipt paths.
- Provides compare_recorded_round() to verify acceptance and audit equivalence across independent runs.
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
    *,
    require_audited: bool = False,
) -> ReplayComparison:
    """Compare acceptance and audit equivalence between baseline round receipts and candidate executor receipts."""
    diffs: list[str] = []
    if len(baseline) != len(candidate):
        diffs.append(f"Executed unit count mismatch: baseline={len(baseline)}, candidate={len(candidate)}")
    for b, c in zip(baseline, candidate):
        if b.unit_id != c.unit_id:
            diffs.append(f"Unit order mismatch: {b.unit_id} != {c.unit_id}")
            continue
        if b.verdict != c.verdict:
            diffs.append(f"Unit {b.unit_id} verdict mismatch: {b.verdict} != {c.verdict}")
        if b.audit_status != c.audit_status:
            diffs.append(f"Unit {b.unit_id} audit_status mismatch: {b.audit_status} != {c.audit_status}")
        if require_audited and (b.audit_status != "passed" or c.audit_status != "passed"):
            diffs.append(f"Unit {b.unit_id} lacks verified passed audit status ({b.audit_status} / {c.audit_status})")
        b_done = {r.get("item") for r in b.req_map if isinstance(r, dict) and r.get("status") == "done"}
        c_done = {r.get("item") for r in c.req_map if isinstance(r, dict) and r.get("status") == "done"}
        if b_done != c_done:
            diffs.append(f"Unit {b.unit_id} completed acceptance item set mismatch: {sorted(b_done)} != {sorted(c_done)}")
    return ReplayComparison(equivalent=len(diffs) == 0, mismatches=tuple(diffs))


class HarnessBundleAdapter(ExecutorAdapter):
    name = "harness-bundle"

    def build_bundle_dict(
        self,
        ir: CompiledRoundIR,
        *,
        receipt_overrides: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        overrides = receipt_overrides or {}
        return {
            "schema": "phase-kit-round-bundle/v1",
            "round_name": ir.spec["meta"]["name"],
            "description": ir.spec["meta"]["description"],
            "default_model": ir.spec["default_model"],
            "default_effort": ir.spec["default_effort"],
            "decisions_ref": ir.spec.get("decisions_ref"),
            "base_commit": ir.spec.get("base_commit"),
            "extra_rules": list(ir.spec["extra_rules"]),
            "options": dict(ir.spec["options"]),
            "prior": list(ir.spec["prior"]),
            "facts": list(ir.spec["facts"]),
            "prompts": {
                "common": ir.common,
                "gate_common": ir.gate_common,
            },
            "policy": {
                "name": ir.policy.name,
                "version": ir.policy.version,
                "prereview_required": ir.policy.goldfish.prereview_required,
                "forbid_skip_and_xfail": ir.policy.forbid_skip_and_xfail,
                "require_regression_gate": ir.policy.require_regression_gate,
                "time_limits": ir.policy.time_limits.__dict__,
                "stop_on_reverify_blocking": ir.policy.goldfish.stop_on_reverify_blocking,
            },
            "pack": ir.pack.name,
            "profile": ir.profile["name"],
            "target_workspace_id": ir.target_workspace_id,
            "target_agent_id": ir.target_agent_id,
            "repos": ir.profile["repos"],
            "write_scope": ir.profile.get("write_scope") or {},
            "receipt_contract": ir.receipt_contract.schema_id,
            "units": [
                {
                    "id": u["id"],
                    "title": u["title"],
                    "group": u["group"],
                    "models": dict(u["models"]),
                    "efforts": dict(u["efforts"]),
                    "accept": list(u["accept"]),
                    "prompt": u["prompt"],
                    "smoke": u["smoke"],
                    "stop_on_blocked": u["stop_on_blocked"],
                    "stop_on_smoke_fail": u["stop_on_smoke_fail"],
                    "baseline_path": str(ir.default_baseline_path(u["id"])),
                    "receipt_path": overrides.get(u["id"], str(ir.default_receipt_path(u["id"]))),
                }
                for u in ir.spec["units"]
            ],
            "gates": list(ir.spec["gates"]),
        }

    def prepare_round(self, ir: CompiledRoundIR) -> DispatchPlan:
        bundle = self.build_bundle_dict(ir)
        return DispatchPlan(
            adapter=self.name,
            kind="round",
            round_name=ir.spec["meta"]["name"],
            profile_name=ir.profile["name"],
            prompt=json.dumps({"stage": "round", "bundle": bundle}, ensure_ascii=False, indent=2) + "\n",
            target_workspace_id=ir.target_workspace_id,
            target_agent_id=ir.target_agent_id,
            metadata={"bundle_schema": "phase-kit-round-bundle/v1", "stage": "round"},
        )

    def prepare_prereview(self, ir: CompiledRoundIR) -> DispatchPlan:
        bundle = self.build_bundle_dict(ir)
        return DispatchPlan(
            adapter=self.name,
            kind="prereview",
            round_name=ir.spec["meta"]["name"],
            profile_name=ir.profile["name"],
            prompt=json.dumps({"stage": "prereview", "bundle": bundle}, ensure_ascii=False, indent=2) + "\n",
            target_workspace_id=ir.target_workspace_id,
            target_agent_id=ir.target_agent_id,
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
            guards.validate_receipt_path_outside_repos(receipt_path, ir.profile, all_profiles=ir.all_profiles)
            if receipt_path is not None
            else ir.default_receipt_path(unit_id)
        )
        baseline_p = ir.default_baseline_path(unit_id)
        bundle = self.build_bundle_dict(ir, receipt_overrides={unit_id: str(rcpt)})
        payload = {
            "stage": "unit",
            "unit_id": unit_id,
            "baseline_path": str(baseline_p),
            "receipt_path": str(rcpt),
            "audit_cli": f"python -m phase_kit.audit verify {ir.spec_path} --unit {unit_id} --baseline {baseline_p}",
            "bundle": bundle,
        }
        return DispatchPlan(
            adapter=self.name,
            kind="unit",
            round_name=ir.spec["meta"]["name"],
            profile_name=ir.profile["name"],
            unit_id=unit_id,
            prompt=json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            target_workspace_id=ir.target_workspace_id,
            target_agent_id=ir.target_agent_id,
            receipt_path=str(rcpt),
            baseline_path=str(baseline_p),
            metadata={"bundle_schema": "phase-kit-round-bundle/v1", "stage": "unit"},
        )
