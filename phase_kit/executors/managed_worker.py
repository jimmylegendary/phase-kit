"""Managed subagent worker (create_agent, notifyOnFinish: true) executor adapter.

- Isolates asynchronous completion notifications (notifyOnFinish), optional usage quota probes,
  and worker routing policies outside the compiler core.
- When pack.routing_policy is None, zero model bans or pool ratio restrictions are enforced.
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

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

    def _routing_metadata(self, ir: CompiledRoundIR) -> dict[str, Any]:
        rp = ir.pack.routing_policy
        meta: dict[str, Any] = {
            "tool": "create_agent",
            "notifyOnFinish": True,
            "workspaceId": ir.target_workspace_id,
            "ownerAgentId": ir.target_agent_id,
        }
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
        spec = ir.spec
        profile = ir.profile
        works = [f"{guards.effective_repo_path(r)} ({r['name']})" for r in profile["repos"] if r["role"] == "work"]
        work_str = ", ".join(works) if works else "(no work repositories)"

        lines: list[str] = [
            'You are the "Goldfish Pre-Reviewer". You have zero implementation conversation context. Your mission is to read the round instructions about to be dispatched to managed workers (notifyOnFinish: true) and catch anything that will block execution, cause misinterpretation, or waste significant time.',
            "Modify zero files (read, grep, and lightweight inspection commands only — no test runs, container launches, builds, or file writes). Return plain text only so the lead session can archive it as `goldfish-review.txt`. Finish within 15 minutes.",
            "",
            f"[Target Round] {spec['meta']['name']} — {spec['meta']['description']}",
            f"- Profile: {profile['name']} (runtime: {profile['runtime']}, status: {profile['status']})",
            f"- Source spec: {ir.spec_path}",
            f"- Decisions reference: {spec.get('decisions_ref') or '(no decisions_ref in spec — note in Premise Check whether an external decision table exists)'}",
            f"- Base commit: {spec.get('base_commit') or '(no base_commit specified)'}",
            f"- Work repositories: {work_str}",
            "",
            "[Master Lessons — Planning & Pre-Review Criteria (audience: master)]",
        ]
        if ir.master_lessons:
            for les in ir.master_lessons:
                lines.append(f"- ({les['id']}) {les['rule']}")
        else:
            lines.append("- (no master-specific lessons)")

        lines.extend([
            "",
            "[Profile Common Rules & Agent Lessons (COMMON — injected into every unit worker, includes audience: agent)]",
            ir.common,
            "",
            "[Gate Common Rules & Gate-Only Lessons (audience: gate)]",
            ir.gate_common,
        ])
        if not ir.gate_lessons:
            lines.append("(no gate-only lessons beyond shared agent+gate rules in COMMON above)")

        if spec["prior"]:
            lines.extend(["", "[Prior Stage Summary (prior)]"])
            for p in spec["prior"]:
                lines.append(f"- {p['id']} ({p['verdict']}): {p['summary']}")

        if spec["facts"]:
            lines.extend(["", "[Initial Operational Facts (facts)]"])
            for f in spec["facts"]:
                lines.append(f"- {f['id']}: {f['text']}")

        lines.extend(["", f"[Unit Specifications ({len(spec['units'])})]"])
        for u in spec["units"]:
            rcpt = ir.default_receipt_path(u["id"])
            lines.append(f"### Unit {u['id']} — {u['title']} (default receipt: {rcpt})")
            lines.append("Acceptance criteria:")
            for idx, item in enumerate(u["accept"], 1):
                lines.append(f"  ({idx}) {item}")
            lines.append("Work instructions:")
            lines.append(u["prompt"].strip())
            if u["smoke"]:
                lines.append("Unit smoke command:")
                lines.append(u["smoke"].strip())
            lines.append("")

        lines.append(f"[End-of-Round Gates ({len(spec['gates'])})]")
        if spec["gates"]:
            for g in spec["gates"]:
                lines.append(
                    f"- {g['name']} (checklist {'attached' if g['with_checklist'] else 'omitted'}, "
                    f"on failure {'stop' if g['stop_on_fail'] else 'continue'}): {g['prompt'].strip()}"
                )
        else:
            lines.append("- (no gates)")

        lines.extend([
            "",
            "[What to Find — Priority Order]",
            "A. Blocker: Facts that will fail or violate boundaries as written (missing paths/files/functions/flags/markers, ownership conflicts, lock deadlocks, port/resource floor collisions). Cite `file:line`.",
            "B. Ambiguity / Missing Fact: Phrasing workers could interpret differently, or unclear pass/fail boundaries.",
            "C. Risk / Time Waste: Duplicate heavy test executions, host load pressure, or worktree pollution (repo_dirty) risks.",
            "D. Minor / Missing Check: Additional checks for the end-of-round gate or direct lead audit.",
            "",
            "[Return Format — Plain Text]",
            '`#<n> [A|B|C|D] <location (unit ID + acceptance # or gate name)> — <one-line issue> / Evidence (<file:line>) / Proposal (<1-2 drop-in replacement sentences>)`. At most 15 findings ordered by severity, followed by 5-8 lines of "Premise Check" (`premise -> valid/invalid + evidence`).',
        ])
        prompt = "\n".join(lines).rstrip() + "\n"
        return DispatchPlan(
            adapter=self.name,
            kind="prereview",
            round_name=spec["meta"]["name"],
            profile_name=profile["name"],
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
            guards.validate_receipt_path_outside_repos(receipt_path, profile)
            if receipt_path is not None
            else ir.default_receipt_path(unit_id)
        )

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
            "[External Receipt JSON & Completion Rules — notifyOnFinish: true]",
            f"- External receipt JSON path: `{rcpt}` (never create scratch, log, or receipt files inside any git repository).",
            f"- Upon finishing, write UTF-8 JSON to `{rcpt}` with fields: "
            f'`round` ("{spec["meta"]["name"]}"), `profile` ("{profile["name"]}"), `unit_id` ("{unit["id"]}"), '
            '`verdict` ("done" | "partial" | "blocked"), `files` (list of modified/created files), `commits` (list of created commit SHAs), '
            '`req_map` (entries for "(1)".."(N)" with `item`, `status`, and `evidence`), `commands` (executed test/verification commands and pass counts), '
            '`evidence` (key empirical metrics), `blockers` (blocker descriptions if any, else empty list), `summary` (3-6 line summary), '
            '`guide_delta` (operational facts for downstream units, or empty string).',
            "- The parent lead session re-enters on `notifyOnFinish: true` to audit the receipt against live git state and diffs; "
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
            metadata=self._routing_metadata(ir),
        )
