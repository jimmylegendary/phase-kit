"""Workflow JS script generator and wrapped `node --check` + lexical deterministic-clock verifier adapter."""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from phase_kit import compiler as compiler_mod
from phase_kit import guards
from phase_kit.compiler import CompiledRoundIR, default_prompts_dir, read_prompt
from phase_kit.executors.base import DispatchPlan, ExecutorAdapter

ENGINE_TEMPLATE = Path(__file__).resolve().parent / "round-engine.js"
META_EXPORT_RE = re.compile(r"^export\s+const\s+meta\b", re.MULTILINE)
_DATE_IDENT_RE = re.compile(r"(?<![A-Za-z0-9_$])Date(?![A-Za-z0-9_$])")
_COMPUTED_GLOBAL_RE = re.compile(r"\b(?:globalThis|window|self|global)\s*\[")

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
    return s


def strip_js_comments_and_strings(src: str) -> str:
    """Replace JS comments and string/template text with spaces while preserving line numbers and `${...}` expressions."""
    out: list[str] = []
    n = len(src)
    i = 0
    expr_brace_stack: list[int] = []

    while i < n:
        ch = src[i]
        nxt = src[i + 1] if i + 1 < n else ""

        # Line comment //
        if ch == "/" and nxt == "/":
            out.append("  ")
            i += 2
            while i < n and src[i] != "\n":
                out.append(" ")
                i += 1
            continue

        # Block comment /* ... */
        if ch == "/" and nxt == "*":
            out.append("  ")
            i += 2
            while i < n and not (src[i] == "*" and i + 1 < n and src[i + 1] == "/"):
                out.append("\n" if src[i] == "\n" else " ")
                i += 1
            if i < n:
                out.append("  ")
                i += 2
            continue

        # Single or double quoted string
        if ch in ("'", '"'):
            quote = ch
            out.append(" ")
            i += 1
            while i < n:
                c = src[i]
                if c == "\\":
                    out.append("\n" if (i + 1 < n and src[i + 1] == "\n") else "  ")
                    i += 2
                    continue
                out.append("\n" if c == "\n" else " ")
                i += 1
                if c == quote:
                    break
            continue

        # Template literal `...` (keep `${ ... }` expressions live!)
        if ch == "`":
            out.append(" ")
            i += 1
            while i < n:
                c = src[i]
                if c == "\\":
                    out.append("\n" if (i + 1 < n and src[i + 1] == "\n") else "  ")
                    i += 2
                    continue
                if c == "$" and i + 1 < n and src[i + 1] == "{":
                    out.append("  ")
                    i += 2
                    expr_brace_stack.append(0)
                    break
                out.append("\n" if c == "\n" else " ")
                i += 1
                if c == "`":
                    break
            continue

        if expr_brace_stack:
            if ch == "{":
                expr_brace_stack[-1] += 1
                out.append(ch)
                i += 1
                continue
            if ch == "}":
                if expr_brace_stack[-1] == 0:
                    expr_brace_stack.pop()
                    out.append(" ")
                    i += 1
                    # Resume consuming enclosing template literal text
                    while i < n:
                        c = src[i]
                        if c == "\\":
                            out.append("\n" if (i + 1 < n and src[i + 1] == "\n") else "  ")
                            i += 2
                            continue
                        if c == "$" and i + 1 < n and src[i + 1] == "{":
                            out.append("  ")
                            i += 2
                            expr_brace_stack.append(0)
                            break
                        out.append("\n" if c == "\n" else " ")
                        i += 1
                        if c == "`":
                            break
                    continue
                expr_brace_stack[-1] -= 1

        out.append(ch)
        i += 1

    return "".join(out)


def check_js_source(src: str, label: str = "script") -> list[str]:
    errs: list[str] = []
    m = META_EXPORT_RE.search(src)
    if not m:
        return ["Script is missing 'export const meta' declaration"]
    body = src[:m.start()] + "const meta" + src[m.end():]
    wrapped = "export default async function run({ agent, parallel, phase, log, args }) {" + body + "\n}\n"

    code_only = strip_js_comments_and_strings(src)
    for m_date in _DATE_IDENT_RE.finditer(code_only):
        line_no = code_only.count("\n", 0, m_date.start()) + 1
        errs.append(f"{label} line {line_no}: forbidden wall-clock function/global 'Date' in executable code")
    for m_comp in _COMPUTED_GLOBAL_RE.finditer(code_only):
        line_no = code_only.count("\n", 0, m_comp.start()) + 1
        errs.append(f"{label} line {line_no}: forbidden computed global lookup (potential wall-clock Date bypass)")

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

    def _build_script_for_units(
        self,
        ir: CompiledRoundIR,
        *,
        units: list[dict[str, Any]],
        gates: list[dict[str, Any]],
        receipt_path: str | None = None,
    ) -> str:
        if ir.profile["runtime"] not in ("claude", "antigravity", "agnostic"):
            raise ValueError(
                f"Profile '{ir.profile['name']}' (runtime={ir.profile['runtime']}) is not supported by the workflow-js adapter"
            )
        pdir = default_prompts_dir()
        prompts = {
            "common": ir.common,
            "gate_common": ir.gate_common,
            "verify_rule": read_prompt(pdir, "verify_rule.txt"),
            "goldfish": read_prompt(pdir, "goldfish_verify.txt"),
            "ret_impl": RET_IMPL,
            "ret_smoke": RET_SMOKE,
            "ret_gate": RET_GATE,
        }
        round_meta: dict[str, Any] = {
            "name": ir.spec["meta"]["name"],
            "profile": ir.profile["name"],
            "spec_path": str(ir.spec_path),
        }
        if receipt_path is not None:
            round_meta["receipt_path"] = receipt_path

        spec_json = {
            "round": round_meta,
            "default_model": ir.spec["default_model"],
            "default_effort": ir.spec["default_effort"],
            "options": ir.spec["options"],
            "smoke_note": (ir.profile.get("budgets") or {}).get("smoke_note"),
            "prompts": prompts,
            "prior": ir.spec["prior"],
            "facts": ir.spec["facts"],
            "units": units,
            "gates": gates,
        }
        phases = [{"title": "Build", "detail": f"Execute {len(units)} unit(s)"}]
        if gates:
            phases.append({"title": "Gate", "detail": f"Execute {len(gates)} end-of-round gate(s)"})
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

    def build_script(self, ir: CompiledRoundIR) -> str:
        """Build the full multi-unit round workflow script."""
        return self._build_script_for_units(ir, units=ir.spec["units"], gates=ir.spec["gates"])

    def prepare_round(self, ir: CompiledRoundIR) -> DispatchPlan:
        script = self.build_script(ir)
        return DispatchPlan(
            adapter=self.name,
            kind="round",
            round_name=ir.spec["meta"]["name"],
            profile_name=ir.profile["name"],
            prompt=script,
            metadata={"checked_with_node": True, "scope": "round"},
        )

    def prepare_prereview(self, ir: CompiledRoundIR) -> DispatchPlan:
        prompt = compiler_mod.render_full_prereview_text(ir, header_tag="Workflow JS Path")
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
        matches = [u for u in ir.spec["units"] if u["id"] == unit_id]
        if not matches:
            known = ", ".join(u["id"] for u in ir.spec["units"])
            raise ValueError(f"Unit '{unit_id}' not found in round spec (available units: {known})")
        rcpt = (
            guards.validate_receipt_path_outside_repos(receipt_path, ir.profile, all_profiles=ir.all_profiles)
            if receipt_path is not None
            else ir.default_receipt_path(unit_id)
        )
        baseline_p = ir.default_baseline_path(unit_id)
        script = self._build_script_for_units(
            ir,
            units=[matches[0]],
            gates=[],
            receipt_path=str(rcpt),
        )
        return DispatchPlan(
            adapter=self.name,
            kind="unit",
            round_name=ir.spec["meta"]["name"],
            profile_name=ir.profile["name"],
            unit_id=unit_id,
            prompt=script,
            receipt_path=str(rcpt),
            baseline_path=str(baseline_p),
            metadata={"checked_with_node": True, "scope": "unit"},
        )
