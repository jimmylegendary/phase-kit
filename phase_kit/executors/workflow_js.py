"""Workflow JS script generator and wrapped `node --check` + deterministic-clock verifier adapter."""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from phase_kit.compiler import DEFAULT_PROMPTS_DIR, CompiledRoundIR, fill_optional_line_template, profile_template_context, read_prompt
from phase_kit.executors.base import DispatchPlan, ExecutorAdapter

ENGINE_TEMPLATE = Path(__file__).resolve().parent / "round-engine.js"
META_EXPORT_RE = re.compile(r"^export\s+const\s+meta\b", re.MULTILINE)
FORBIDDEN_TIME_RE = re.compile(r"\bnew\s+Date\b|\bDate\s*\.\s*now\b|\bDate\s*\(")

RET_IMPL = (
    "[Return] Follow IMPL schema: verdict (done|partial|blocked), files, commits, req_map, commands, evidence, "
    "blockers, summary, guide_delta, diff_lines, diff_files, fail_to_pass. Return via StructuredOutput."
)
RET_SMOKE = (
    "[Return] Follow SMOKE schema: verdict (pass|fail|partial|blocked), budget_exceeded, runs, evidence, "
    "blockers, summary, guide_delta. Do not modify repository files."
)
RET_GATE = (
    "[Return] Follow SMOKE schema: verdict (pass|fail|partial|blocked), budget_exceeded, runs, evidence, "
    "blockers, summary, guide_delta. Do not modify repository files."
)


def _js_json(obj: Any) -> str:
    s = json.dumps(obj, ensure_ascii=False, indent=2)
    s = s.replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")
    return s.replace("Date", "D\\u0061te")


def check_js_source(src: str, label: str = "script") -> list[str]:
    errs: list[str] = []
    m = META_EXPORT_RE.search(src)
    if not m:
        return ["Script is missing 'export const meta' declaration"]
    body = src[:m.start()] + "const meta" + src[m.end():]
    wrapped = "export default async function run({ agent, parallel, phase, log, args }) {" + body + "\n}\n"
    for i, line in enumerate(src.split("\n"), 1):
        if FORBIDDEN_TIME_RE.search(line):
            errs.append(f"{label} line {i}: forbidden wall-clock function (new Date / Date.now): {line.strip()[:80]}")
    node = shutil.which("node")
    if not node:
        return errs + ["node binary not found on PATH"]
    with tempfile.TemporaryDirectory(prefix="pk-check-") as d:
        f = Path(d) / "wrapped.mjs"
        f.write_text(wrapped, encoding="utf-8")
        r = subprocess.run([node, "--check", str(f)], capture_output=True, text=True, timeout=30)
        if r.returncode != 0:
            errs.append(f"{label} syntax error:\n{r.stderr.strip()[:400]}")
    return errs


class WorkflowJsAdapter(ExecutorAdapter):
    name = "workflow-js"

    def build_script(self, ir: CompiledRoundIR) -> str:
        if ir.profile["runtime"] not in ("claude", "antigravity", "agnostic"):
            raise ValueError(
                f"Profile '{ir.profile['name']}' (runtime={ir.profile['runtime']}) is not supported by the workflow-js adapter"
            )
        prompts = {
            "common": ir.common,
            "gate_common": ir.gate_common,
            "verify_rule": read_prompt(DEFAULT_PROMPTS_DIR, "verify_rule.txt"),
            "goldfish": read_prompt(DEFAULT_PROMPTS_DIR, "goldfish_verify.txt"),
            "ret_impl": RET_IMPL,
            "ret_smoke": RET_SMOKE,
            "ret_gate": RET_GATE,
        }
        spec_json = {
            "round": {"name": ir.spec["meta"]["name"], "profile": ir.profile["name"], "spec_path": str(ir.spec_path)},
            "default_model": ir.spec["default_model"],
            "default_effort": ir.spec["default_effort"],
            "options": ir.spec["options"],
            "smoke_note": (ir.profile.get("budgets") or {}).get("smoke_note"),
            "prompts": prompts,
            "prior": ir.spec["prior"],
            "facts": ir.spec["facts"],
            "units": ir.spec["units"],
            "gates": ir.spec["gates"],
        }
        phases = [{"title": "Build", "detail": f"Execute {len(ir.spec['units'])} unit(s)"}]
        if ir.spec["gates"]:
            phases.append({"title": "Gate", "detail": f"Execute {len(ir.spec['gates'])} end-of-round gate(s)"})
        meta = {"name": ir.spec["meta"]["name"], "description": ir.spec["meta"]["description"], "phases": phases}

        template = ENGINE_TEMPLATE.read_text(encoding="utf-8")
        out_lines: list[str] = []
        for line in template.split("\n"):
            if line.startswith("export const meta = /*@@META@@*/"):
                out_lines.append("export const meta = " + _js_json(meta))
            elif line.startswith("const SPEC = /*@@SPEC@@*/"):
                out_lines.append("const SPEC = " + _js_json(spec_json))
            else:
                out_lines.append(line)
        script = "\n".join(out_lines)
        errs = check_js_source(script)
        if errs:
            raise ValueError("\n".join(errs))
        return script

    def prepare_prereview(self, ir: CompiledRoundIR) -> DispatchPlan:
        ctx = profile_template_context(ir.profile, ir.spec)
        unit_lines = [
            f"- {u['id']} — {u['title']} ({len(u['accept'])} acceptance items{', includes smoke' if u['smoke'] else ''})"
            for u in ir.spec["units"]
        ]
        gate_lines = [
            f"- {g['name']} (model {g['model'] or ir.spec['default_model']}, checklist {'attached' if g['with_checklist'] else 'omitted'}, on fail {'stop' if g['stop_on_fail'] else 'continue'})"
            for g in ir.spec["gates"]
        ]
        values: dict[str, str | None] = {
            "round_name": ir.spec["meta"]["name"],
            "profile_name": ir.profile["name"],
            "unit_list": "\n".join(unit_lines),
            "gate_list": "\n".join(gate_lines) if gate_lines else "- (no gates)",
            "script_path": "(generated workflow script path)",
            "spec_path": str(ir.spec_path),
            "decisions_ref": ir.spec.get("decisions_ref") or "(no decisions_ref)",
            "work_repo": ctx["work_repo"] or "(no work repository)",
            "master_lessons": "\n".join(f"- {l['rule']}" for l in ir.master_lessons) if ir.master_lessons else "- (no master lessons)",
        }
        prompt = fill_optional_line_template(
            read_prompt(DEFAULT_PROMPTS_DIR, "goldfish_prereview.txt"),
            values,
            "goldfish_prereview.txt",
        ) + "\n"
        return DispatchPlan(
            adapter=self.name,
            kind="prereview",
            round_name=ir.spec["meta"]["name"],
            profile_name=ir.profile["name"],
            prompt=prompt,
        )

    def prepare_unit(
        self,
        ir: CompiledRoundIR,
        unit_id: str,
        *,
        receipt_path: str | Path | None = None,
    ) -> DispatchPlan:
        script = self.build_script(ir)
        return DispatchPlan(
            adapter=self.name,
            kind="bundle",
            round_name=ir.spec["meta"]["name"],
            profile_name=ir.profile["name"],
            unit_id=unit_id,
            prompt=script,
            metadata={"checked_with_node": True},
        )
