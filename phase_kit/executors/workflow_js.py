"""Workflow JS 스크립트 생성 및 감싼 node --check 검증 실행자 어댑터."""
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
    "[반환] 스키마대로: verdict(done|partial|blocked), files, commits, req_map, commands, evidence, "
    "blockers, summary, guide_delta, diff_lines, diff_files, fail_to_pass. StructuredOutput으로 반환한다."
)
RET_SMOKE = (
    "[반환] 스키마대로(SMOKE): verdict(pass|fail|partial|blocked), budget_exceeded, runs, evidence, "
    "blockers, summary, guide_delta. 저장소 파일은 고치지 않는다."
)
RET_GATE = (
    "[반환] 스키마대로(SMOKE): verdict(pass|fail|partial|blocked), budget_exceeded, runs, evidence, "
    "blockers, summary, guide_delta. 저장소 파일은 고치지 않는다."
)


def _js_json(obj: Any) -> str:
    s = json.dumps(obj, ensure_ascii=False, indent=2)
    s = s.replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")
    return s.replace("Date", "D\\u0061te")


def check_js_source(src: str, label: str = "스크립트") -> list[str]:
    errs: list[str] = []
    m = META_EXPORT_RE.search(src)
    if not m:
        return ["스크립트에 export const meta 선언이 없습니다"]
    body = src[:m.start()] + "const meta" + src[m.end():]
    wrapped = "export default async function run({ agent, parallel, phase, log, args }) {" + body + "\n}\n"
    for i, line in enumerate(src.split("\n"), 1):
        if FORBIDDEN_TIME_RE.search(line):
            errs.append(f"{label} {i}줄: 시각 함수(new Date·Date.now) 사용 금지: {line.strip()[:80]}")
    node = shutil.which("node")
    if not node:
        return errs + ["PATH에서 node를 찾을 수 없습니다"]
    with tempfile.TemporaryDirectory(prefix="pk-check-") as d:
        f = Path(d) / "wrapped.mjs"
        f.write_text(wrapped, encoding="utf-8")
        r = subprocess.run([node, "--check", str(f)], capture_output=True, text=True, timeout=30)
        if r.returncode != 0:
            errs.append(f"{label} 문법 오류:\n{r.stderr.strip()[:400]}")
    return errs


class WorkflowJsAdapter(ExecutorAdapter):
    name = "workflow-js"

    def build_script(self, ir: CompiledRoundIR) -> str:
        if ir.profile["runtime"] not in ("claude", "antigravity", "agnostic"):
            raise ValueError(
                f"프로필 '{ir.profile['name']}'(runtime={ir.profile['runtime']})은 workflow-js 어댑터 대상이 아닙니다"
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
        phases = [{"title": "Build", "detail": f"단위 {len(ir.spec['units'])}개 실행"}]
        if ir.spec["gates"]:
            phases.append({"title": "Gate", "detail": f"라운드 끝 gate {len(ir.spec['gates'])}개 실행"})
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
            f"- {u['id']} — {u['title']} (수용 항목 {len(u['accept'])}개{', smoke 있음' if u['smoke'] else ''})"
            for u in ir.spec["units"]
        ]
        gate_lines = [
            f"- {g['name']} (모델 {g['model'] or ir.spec['default_model']}, 확인 항목 {'붙임' if g['with_checklist'] else '안 붙임'}, 실패 시 {'멈춤' if g['stop_on_fail'] else '계속'})"
            for g in ir.spec["gates"]
        ]
        values: dict[str, str | None] = {
            "round_name": ir.spec["meta"]["name"],
            "profile_name": ir.profile["name"],
            "unit_list": "\n".join(unit_lines),
            "gate_list": "\n".join(gate_lines) if gate_lines else "- (gate 없음)",
            "script_path": "(생성 스크립트 경로)",
            "spec_path": str(ir.spec_path),
            "decisions_ref": ir.spec.get("decisions_ref") or "(decisions_ref 없음)",
            "work_repo": ctx["work_repo"] or "(작업 저장소 없음)",
            "master_lessons": "\n".join(f"- {l['rule']}" for l in ir.master_lessons) if ir.master_lessons else "- (해당 교훈 없음)",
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
