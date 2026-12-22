"""Managed subagent worker (create_agent, notifyOnFinish: true) executor adapter.

- Isolates asynchronous completion notifications (notifyOnFinish), optional usage quota probes,
  and worker routing policies outside the compiler core.
- Integrates with `python -m phase_kit.audit snapshot` / `verify` so every worker completion passes
  the 6-point empirical git audit before unlocking downstream units.
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

from phase_kit import compiler as compiler_mod
from phase_kit import guards
from phase_kit.compiler import CompiledRoundIR
from phase_kit.executors.base import DispatchPlan, ExecutorAdapter, QuotaSnapshot


class ManagedWorkerAdapter(ExecutorAdapter):
    name = "managed-worker"

    def check_capacity(self, ir: CompiledRoundIR, *, live: bool = False) -> QuotaSnapshot:
        rp = ir.pack.routing_policy
        if rp is None or not rp.usage_check_cmd or not live:
            return QuotaSnapshot(
                pools={},
                source="routing_policy_unset" if rp is None else "dry_run",
            )
        cp = subprocess.run(rp.usage_check_cmd, shell=True, capture_output=True, text=True, timeout=15)
        if cp.returncode != 0:
            return QuotaSnapshot(pools={}, source=f"cmd_failed:{cp.returncode}")
        try:
            parsed = json.loads(cp.stdout)
            return QuotaSnapshot(pools=parsed if isinstance(parsed, dict) else {"items": parsed}, source="usage_live")
        except json.JSONDecodeError:
            return QuotaSnapshot(pools={}, source="invalid_json")

    def _routing_metadata(self, ir: CompiledRoundIR, *, unit_id: str | None = None, baseline_path: Path | None = None) -> dict[str, Any]:
        rp = ir.pack.routing_policy
        meta: dict[str, Any] = {
            "tool": "create_agent",
            "notifyOnFinish": True,
            "workspaceId": ir.target_workspace_id,
            "ownerAgentId": ir.target_agent_id,
        }
        if unit_id is not None and baseline_path is not None:
            meta["audit_snapshot_cmd"] = f"python -m phase_kit.audit snapshot {ir.spec_path} --unit {unit_id} -o {baseline_path}"
            meta["audit_verify_cmd"] = f"python -m phase_kit.audit verify {ir.spec_path} --unit {unit_id} --baseline {baseline_path}"
        if rp is not None:
            meta["routing_policy"] = {
                "usage_check_cmd": rp.usage_check_cmd,
                "forbidden_patterns": list(rp.forbidden_patterns),
                "allowed_pools": list(rp.allowed_pools),
                "min_pool_share": dict(rp.min_pool_share),
                "guidance": rp.guidance,
            }
        return meta

    def prepare_prereview(self, ir: CompiledRoundIR) -> DispatchPlan:
        prompt = compiler_mod.render_full_prereview_text(ir, header_tag="Managed Worker Path")
        return DispatchPlan(
            adapter=self.name,
            kind="prereview",
            round_name=ir.spec["meta"]["name"],
            profile_name=ir.profile["name"],
            prompt=prompt,
            target_workspace_id=ir.target_workspace_id,
            target_agent_id=ir.target_agent_id,
            metadata=self._routing_metadata(ir),
        )

    def prepare_unit(
        self,
        ir: CompiledRoundIR,
        unit_id: str,
        *,
        receipt_path: str | Path | None = None,
    ) -> DispatchPlan:
        spec = ir.spec
        profile = ir.profile
        matches = [u for u in spec["units"] if u["id"] == unit_id]
        if not matches:
            known = ", ".join(u["id"] for u in spec["units"])
            raise ValueError(f"Unit '{unit_id}' not found in round spec (available units: {known})")
        unit = matches[0]
        rcpt = (
            guards.validate_receipt_path_outside_repos(receipt_path, profile, all_profiles=ir.all_profiles)
            if receipt_path is not None
            else ir.default_receipt_path(unit_id)
        )
        baseline_p = ir.default_baseline_path(unit_id)

        lines: list[str] = [
            f"You are the managed worker assigned to unit `{unit['id']}` ({unit['title']}) in round `{spec['meta']['name']}`.",
            f"- Active profile: `{profile['name']}` (runtime: `{profile['runtime']}`)",
            f"- Source spec: `{ir.spec_path}`",
        ]
        if spec.get("base_commit"):
            lines.append(f"- Base commit: `{spec['base_commit']}`")

        lines.extend(["", ir.common])

        if spec["prior"]:
            lines.extend(["", "[Prior Stage Summary]"])
            for p in spec["prior"]:
                lines.append(f"- {p['id']} ({p['verdict']}): {p['summary']}")

        if spec["facts"]:
            lines.extend(["", "[Operational Facts — Verified by Prior Stages]"])
            for f in spec["facts"]:
                lines.append(f"- {f['id']}: {f['text']}")

        lines.extend([
            "",
            f"[Unit Work Instructions — {unit['id']}: {unit['title']}]",
            unit["prompt"].strip(),
            "",
            "Acceptance criteria (record empirical evidence for each numbered item in req_map):",
        ])
        for idx, item in enumerate(unit["accept"], 1):
            lines.append(f"({idx}) {item}")

        if unit["smoke"]:
            lines.extend([
                "",
                f"[Unit Smoke Verification — {unit['id']}]",
                unit["smoke"].strip(),
            ])

        lines.extend([
            "",
            "[External Receipt JSON & Empirical Audit Rules — notifyOnFinish: true]",
            f"- External receipt JSON path: `{rcpt}` (never create scratch, log, or receipt files inside any git repository).",
            f"- Upon finishing, write UTF-8 JSON to `{rcpt}` with fields: "
            f'`round` ("{spec["meta"]["name"]}"), `profile` ("{profile["name"]}"), `unit_id` ("{unit["id"]}"), '
            '`verdict` ("done" | "partial" | "blocked"), `files` (list of modified/created files), '
            '`commits` (list of newly created hex commit SHAs during this unit, optionally prefixed `<repo>:<sha>`), '
            '`req_map` (unique entries for "(1)".."(N)" with `item`, `status`, and `evidence`), `commands` (executed test/verification commands and pass counts), '
            '`evidence` (key empirical metrics), `blockers` (blocker descriptions if any, else empty list), `summary` (3-6 line summary), '
            '`guide_delta` (operational facts for downstream units, or empty string).',
            "- The parent lead session runs `python -m phase_kit.audit verify` on `notifyOnFinish: true` to verify your receipt against pre/post git snapshots; "
            "confirm the receipt file is written, report a concise summary, and end your turn.",
        ])
        prompt = "\n".join(lines).rstrip() + "\n"
        return DispatchPlan(
            adapter=self.name,
            kind="unit",
            round_name=spec["meta"]["name"],
            profile_name=profile["name"],
            unit_id=unit_id,
            prompt=prompt,
            target_workspace_id=ir.target_workspace_id,
            target_agent_id=ir.target_agent_id,
            receipt_path=str(rcpt),
            baseline_path=str(baseline_p),
            metadata=self._routing_metadata(ir, unit_id=unit_id, baseline_path=baseline_p),
        )
