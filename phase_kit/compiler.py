"""실행자 무관 라운드 컴파일러 (Spec + PolicyPack + ProjectPack -> CompiledRoundIR + ReceiptContract).

이 계층에는 특정 에이전트 런타임이나 외부 하니스 CLI 호출 코드가 전혀 들어가지 않는다.
모든 실행·발주는 CompiledRoundIR을 입력받는 phase_kit.executors 어댑터가 담당한다.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from phase_kit import guards
from phase_kit import policy as policy_mod
from phase_kit import schema

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_PROMPTS_DIR = ROOT / "prompts"

PLACEHOLDER_RE = re.compile(r"\{\{([a-z][a-z0-9_]*)\}\}")
MODELS = ("haiku", "sonnet", "opus")
EFFORTS = ("medium", "high", "xhigh", "max")
STAGES = ("impl", "impl-cont", "verify", "repair", "reverify", "smoke")

KNOWN_SPEC_KEYS = {
    "meta", "profile", "default_model", "default_effort", "decisions_ref", "extra_rules",
    "base_commit", "prior", "facts", "units", "gates", "options", "authorized_work_repos",
}
KNOWN_UNIT_KEYS = {
    "id", "title", "models", "efforts", "group", "accept", "prompt", "smoke",
    "stop_on_blocked", "stop_on_smoke_fail",
}
KNOWN_GATE_KEYS = {"name", "model", "effort", "prompt", "with_checklist", "stop_on_fail"}
KNOWN_OPTION_KEYS = {"reverify_skip_small", "facts_max_chars"}


class CompileError(ValueError):
    """라운드 컴파일 오류(한국어 오류 목록)."""

    def __init__(self, errors: str | list[str]):
        if isinstance(errors, str):
            errors = [errors]
        self.errors = list(errors)
        super().__init__("\n".join(self.errors))


@dataclass(frozen=True)
class ReceiptContract:
    schema_id: str = "phase-kit-unit-receipt/v1"
    required_fields: tuple[str, ...] = guards.REQUIRED_RECEIPT_FIELDS


@dataclass
class CompiledRoundIR:
    spec_path: Path
    spec: dict[str, Any]
    pack: schema.ProjectPack
    policy: policy_mod.PhasePolicy
    profile: dict[str, Any]
    all_profiles: dict[str, dict[str, Any]]
    common: str
    gate_common: str
    agent_lessons: list[dict[str, Any]]
    gate_lessons: list[dict[str, Any]]
    master_lessons: list[dict[str, Any]]
    target_workspace_id: str | None
    target_agent_id: str | None
    receipt_contract: ReceiptContract = field(default_factory=ReceiptContract)
    warnings: list[str] = field(default_factory=list)

    def default_receipt_path(self, unit_id: str) -> Path:
        ev_root = (self.profile.get("evidence_root") or "/tmp/pk-evidence").rstrip("/")
        rname = self.spec["meta"]["name"]
        return guards.validate_receipt_path_outside_repos(f"{ev_root}/{rname}/{unit_id}-receipt.json", self.profile)

    def to_summary_dict(self) -> dict[str, Any]:
        return {
            "schema": "phase-kit-compiled-ir/v1",
            "round_name": self.spec["meta"]["name"],
            "description": self.spec["meta"]["description"],
            "pack": self.pack.name,
            "policy": f"{self.policy.name}@{self.policy.version}",
            "profile": self.profile["name"],
            "runtime": self.profile["runtime"],
            "target_workspace_id": self.target_workspace_id,
            "target_agent_id": self.target_agent_id,
            "work_repos": [r["name"] for r in self.profile["repos"] if r["role"] == "work"],
            "write_scope": self.profile.get("write_scope") or {},
            "lesson_ids": {
                "agent": [l["id"] for l in self.agent_lessons],
                "gate": [l["id"] for l in self.gate_lessons],
                "master": [l["id"] for l in self.master_lessons],
            },
            "units": [u["id"] for u in self.spec["units"]],
            "gates": [g["name"] for g in self.spec["gates"]],
            "has_routing_policy": self.pack.routing_policy is not None,
            "receipt_contract": self.receipt_contract.schema_id,
        }


def _dots(items: list[Any]) -> str:
    return "·".join(str(i) for i in items)


def _fmt_num(x: Any) -> str | None:
    if x is None:
        return None
    if isinstance(x, float) and x.is_integer():
        return str(int(x))
    return str(x)


def read_prompt(prompts_dir: Path, name: str) -> str:
    p = prompts_dir / name
    if not p.is_file():
        raise CompileError(f"프롬프트 파일이 없습니다: {p}")
    return p.read_text(encoding="utf-8").strip()


def fill_optional_line_template(text: str, values: dict[str, str | None], name: str) -> str:
    found = set(PLACEHOLDER_RE.findall(text))
    unknown = sorted(found - set(values))
    if unknown:
        raise CompileError(f"{name}: 채우지 못하는 자리표가 있습니다: " + ", ".join("{{" + u + "}}" for u in unknown))
    out: list[str] = []
    for line in text.split("\n"):
        keys = PLACEHOLDER_RE.findall(line)
        if any(values[k] is None for k in keys):
            continue
        out.append(PLACEHOLDER_RE.sub(lambda m: str(values[m.group(1)]), line))
    return "\n".join(out)


def find_placeholders(obj: Any, where: str, skip_keys: tuple[str, ...] = ()) -> list[str]:
    hits: list[str] = []

    def walk(o: Any, path: str) -> None:
        if isinstance(o, str):
            for m in PLACEHOLDER_RE.findall(o):
                hits.append(f"{path}: {{{{{m}}}}}")
        elif isinstance(o, dict):
            for k, v in o.items():
                if k not in skip_keys:
                    walk(v, f"{path}.{k}")
        elif isinstance(o, list):
            for i, v in enumerate(o):
                walk(v, f"{path}[{i}]")

    walk(obj, where)
    return hits


def parse_round_spec(raw: Any, pol: policy_mod.PhasePolicy) -> tuple[dict[str, Any], list[str], list[str]]:
    errs: list[str] = []
    warns: list[str] = []
    if not isinstance(raw, dict):
        return {}, warns, ["명세 최상위는 매핑(YAML 딕셔너리)이어야 합니다"]
    for k in raw:
        if k not in KNOWN_SPEC_KEYS:
            warns.append(f"모르는 최상위 칸 '{k}'은 무시합니다")

    meta_in = raw.get("meta")
    meta = {"name": None, "description": None}
    if not isinstance(meta_in, dict):
        errs.append("필수 칸 meta가 없거나 매핑이 아닙니다")
    else:
        name, desc = meta_in.get("name"), meta_in.get("description")
        if not isinstance(name, str) or not schema.NAME_RE.match(name):
            errs.append(f"meta.name '{name}' 형식이 잘못됐습니다([a-z0-9-]+)")
        else:
            meta["name"] = name
        if not isinstance(desc, str) or not desc.strip():
            errs.append("필수 칸 meta.description이 없습니다")
        else:
            meta["description"] = desc

    profile = raw.get("profile")
    if not isinstance(profile, str) or not profile:
        errs.append("필수 칸 profile이 없습니다")
        profile = None

    default_model = raw.get("default_model")
    if default_model is not None and default_model not in MODELS:
        errs.append(f"default_model '{default_model}'을(를) 쓸 수 없습니다 — {'·'.join(MODELS)}만 됩니다")
    default_effort = raw.get("default_effort")
    if default_effort is not None and default_effort not in EFFORTS:
        errs.append(f"default_effort '{default_effort}'을(를) 쓸 수 없습니다 — {'·'.join(EFFORTS)}만 됩니다")

    decisions_ref = raw.get("decisions_ref")
    if decisions_ref is not None and not isinstance(decisions_ref, str):
        errs.append("decisions_ref는 문자열이어야 합니다")
    base_commit = raw.get("base_commit")
    if base_commit is not None and not isinstance(base_commit, str):
        errs.append("base_commit은 문자열이어야 합니다")

    extra_rules = raw.get("extra_rules") or []
    if not isinstance(extra_rules, list) or not all(isinstance(x, str) for x in extra_rules):
        errs.append("extra_rules는 문자열 목록이어야 합니다")
        extra_rules = []

    auth_in = raw.get("authorized_work_repos") or []
    authorized_work_repos: list[str] = []
    if not isinstance(auth_in, list) or not all(isinstance(x, str) and x.strip() for x in auth_in):
        errs.append("authorized_work_repos는 비어 있지 않은 문자열 목록이어야 합니다")
    elif len(set(auth_in)) != len(auth_in):
        errs.append("authorized_work_repos에 중복된 저장소 이름이 있습니다")
    else:
        authorized_work_repos = list(auth_in)

    prior: list[dict[str, str]] = []
    prior_in = raw.get("prior") or []
    if not isinstance(prior_in, list):
        errs.append("prior는 목록이어야 합니다")
    else:
        for i, p in enumerate(prior_in):
            if isinstance(p, dict) and all(isinstance(p.get(k), str) and p.get(k) for k in ("id", "verdict", "summary")):
                prior.append({"id": p["id"], "verdict": p["verdict"], "summary": p["summary"]})
            else:
                errs.append(f"prior[{i}]에는 id·verdict·summary가 필요합니다")

    facts: list[dict[str, str]] = []
    facts_in = raw.get("facts") or []
    if not isinstance(facts_in, list):
        errs.append("facts는 목록이어야 합니다")
    else:
        for i, f in enumerate(facts_in):
            if isinstance(f, dict) and isinstance(f.get("id"), str) and f.get("id") and isinstance(f.get("text"), str):
                facts.append({"id": f["id"], "text": f["text"]})
            else:
                errs.append(f"facts[{i}]에는 id·text가 필요합니다")

    units: list[dict[str, Any]] = []
    units_in = raw.get("units")
    if not isinstance(units_in, list) or not units_in:
        errs.append("필수 칸 units가 없거나 비었습니다")
    else:
        seen_u: set[str] = set()
        for i, u in enumerate(units_in):
            if not isinstance(u, dict):
                errs.append(f"units[{i}]이 매핑이 아닙니다")
                continue
            for k in u:
                if k not in KNOWN_UNIT_KEYS:
                    warns.append(f"단위 {u.get('id', i)}: 모르는 칸 '{k}' 무시")
            uid = u.get("id")
            if not isinstance(uid, str) or not schema.ID_RE.match(uid):
                errs.append(f"단위 id '{uid}' 형식이 잘못됐습니다([A-Za-z0-9-]+)")
                uid_label = f"units[{i}]"
            elif uid in seen_u:
                errs.append(f"단위 id가 중복입니다: {uid}")
                uid_label = uid
            else:
                seen_u.add(uid)
                uid_label = uid
            title = u.get("title")
            if not isinstance(title, str) or not title.strip():
                errs.append(f"단위 {uid_label}: 필수 칸 title이 없습니다")
            prompt = u.get("prompt")
            if not isinstance(prompt, str) or not prompt.strip():
                errs.append(f"단위 {uid_label}: 필수 칸 prompt가 없습니다")
            accept = u.get("accept")
            if isinstance(accept, str):
                errs.append(f"단위 {uid_label}: accept는 문자열이 아니라 목록이어야 합니다")
                accept = None
            elif not isinstance(accept, list) or not accept or not all(isinstance(a, str) and a.strip() for a in accept):
                errs.append(f"단위 {uid_label}: accept는 비어 있지 않은 문자열 목록이어야 합니다")
                accept = None
            models_in = u.get("models") or {}
            models: dict[str, str] = {}
            if isinstance(models_in, dict):
                for st, m in models_in.items():
                    if st not in STAGES or m not in MODELS:
                        errs.append(f"단위 {uid_label}: models.{st}={m!r} 값이 잘못됐습니다")
                    else:
                        models[st] = m
            efforts_in = u.get("efforts") or {}
            efforts: dict[str, str] = {}
            if isinstance(efforts_in, dict):
                for st, ef in efforts_in.items():
                    if st not in STAGES or ef not in EFFORTS:
                        errs.append(f"단위 {uid_label}: efforts.{st}={ef!r} 값이 잘못됐습니다")
                    else:
                        efforts[st] = ef
            group = u.get("group")
            if group is not None and (not isinstance(group, str) or not schema.ID_RE.match(group)):
                errs.append(f"단위 {uid_label}: group 형식이 잘못됐습니다")
            smoke = u.get("smoke")
            if group and smoke:
                errs.append(f"단위 {uid_label}: 병렬 묶음(group) 단위에는 smoke를 둘 수 없습니다")
            if smoke is not None and not isinstance(smoke, str):
                errs.append(f"단위 {uid_label}: smoke는 문자열 또는 null이어야 합니다")
            units.append({
                "id": uid,
                "title": title,
                "models": models,
                "efforts": efforts,
                "group": group,
                "accept": accept,
                "prompt": prompt,
                "smoke": smoke if smoke else None,
                "stop_on_blocked": bool(u.get("stop_on_blocked", False)),
                "stop_on_smoke_fail": bool(u.get("stop_on_smoke_fail", False)),
            })
        closed_groups: set[str] = set()
        prev_group = None
        for u2 in units:
            g2 = u2.get("group")
            if g2 != prev_group:
                if prev_group:
                    closed_groups.add(prev_group)
                if g2 and g2 in closed_groups:
                    errs.append(f"group '{g2}'의 단위들이 떨어져 있습니다 — 이어서 적으세요")
            prev_group = g2

    gates: list[dict[str, Any]] = []
    gates_in = raw.get("gates") or []
    if not isinstance(gates_in, list):
        errs.append("gates는 목록이어야 합니다")
    else:
        seen_g: set[str] = set()
        for i, g in enumerate(gates_in):
            if not isinstance(g, dict):
                errs.append(f"gates[{i}]이 매핑이 아닙니다")
                continue
            gname = g.get("name")
            if not isinstance(gname, str) or not gname or ":" in gname or "\n" in gname:
                errs.append(f"gates[{i}]: 유효하지 않은 gate 이름 {gname!r}")
            elif gname in seen_g:
                errs.append(f"gate 이름이 중복입니다: {gname}")
            else:
                seen_g.add(gname)
            gprompt = g.get("prompt")
            if not isinstance(gprompt, str) or not gprompt.strip():
                errs.append(f"gate {gname}: 필수 칸 prompt가 없습니다")
            gmodel = g.get("model")
            if gmodel is not None and gmodel not in MODELS:
                errs.append(f"gate {gname}: 지원하지 않는 모델 {gmodel!r}")
            geffort = g.get("effort")
            if geffort is not None and geffort not in EFFORTS:
                errs.append(f"gate {gname}: 지원하지 않는 effort {geffort!r}")
            gates.append({
                "name": gname,
                "model": gmodel,
                "effort": geffort,
                "prompt": gprompt,
                "with_checklist": bool(g.get("with_checklist", False)),
                "stop_on_fail": bool(g.get("stop_on_fail", False)),
            })

    opts_in = raw.get("options") or {}
    options = {
        "reverify_skip_small": pol.goldfish.reverify_skip_small_default,
        "facts_max_chars": 9000,
    }
    if isinstance(opts_in, dict):
        for k, v in opts_in.items():
            if k == "reverify_skip_small" and isinstance(v, bool):
                options[k] = v
            elif k == "facts_max_chars" and isinstance(v, int) and not isinstance(v, bool) and v > 0:
                options[k] = v
            elif k not in KNOWN_OPTION_KEYS:
                warns.append(f"모르는 옵션 '{k}' 무시")

    for f in facts:
        if len(f["text"].strip()) > 800:
            errs.append(f"facts '{f['id']}'가 800자를 넘습니다")
    initial_chars = sum(len(f"{f['id']}: {f['text'].strip()}") + 1 for f in facts)
    if facts and initial_chars > options["facts_max_chars"] // 2:
        errs.append("초기 facts 합이 facts_max_chars의 절반을 넘습니다")

    spec = {
        "meta": meta,
        "profile": profile,
        "default_model": default_model or "haiku",
        "default_effort": default_effort or "max",
        "decisions_ref": decisions_ref,
        "extra_rules": extra_rules,
        "authorized_work_repos": authorized_work_repos,
        "base_commit": base_commit,
        "prior": prior,
        "facts": facts,
        "units": units,
        "gates": gates,
        "options": options,
    }
    return spec, warns, errs


def profile_template_context(profile: dict[str, Any], spec: dict[str, Any]) -> dict[str, str | None]:
    work = next((r for r in profile["repos"] if r["role"] == "work"), None)
    ts = profile.get("test_servers") or {}
    ports = sorted(set(ts.get("ports", []) + ts.get("closed_ports", [])))
    prod_ports = profile["prod"].get("ports", [])
    res = profile["resources"]
    return {
        "work_repo": guards.effective_repo_path(work) if work else None,
        "work_branch": work.get("branch") if work else None,
        "evidence_root": profile.get("evidence_root") or "/tmp/pk-evidence",
        "test_ports": _dots(ports) if ports else None,
        "prod_ports": _dots(prod_ports) if prod_ports else None,
        "container_prefix": profile.get("container_prefix") or None,
        "lock_path": (profile["shared_lock"] or {}).get("path") or None,
        "base_commit": spec.get("base_commit") or None,
        "mem_available_min_gib": _fmt_num(res.get("mem_available_min_gib")),
        "io_full_avg10_max_pct": _fmt_num(res.get("io_full_avg10_max_pct")),
        "profile_name": profile["name"],
        "round_name": spec["meta"]["name"],
        "decisions_ref": spec.get("decisions_ref") or None,
    }


def render_common_block(
    profile: dict[str, Any],
    agent_lessons: list[dict[str, Any]],
    spec: dict[str, Any],
) -> str:
    L: list[str] = ["[공통 규칙 — 꼭 지킬 것]"]
    repos = profile["repos"]
    works = [r for r in repos if r["role"] == "work"]
    if works:
        w = works[0]
        wpath = guards.effective_repo_path(w)
        s = f"- 작업 위치: **{wpath}** ({w['name']}"
        if w.get("branch"):
            s += f", branch {w['branch']}"
        s += "). 시작할 때 git log로 HEAD를 확인한다. 편집·시험·커밋은 여기서 한다."
        if w.get("branch") and w.get("push"):
            s += f" 커밋 branch는 {w['branch']}, push는 `{w['push']}`, ahead 0."
        elif w.get("branch"):
            s += f" 커밋 branch는 {w['branch']}."
        elif w.get("push"):
            s += f" push는 `{w['push']}`, ahead 0."
        s += " 커밋은 단계마다 자주(시험 통과 직후)."
        if w.get("notes"):
            s += f" 메모: {w['notes']}"
        L.append(s)
        for r in works[1:]:
            rpath = guards.effective_repo_path(r)
            extra = f"- 추가 작업 저장소: **{rpath}** ({r['name']}"
            if r.get("branch"):
                extra += f", branch {r['branch']}"
            extra += ")"
            if r.get("push"):
                extra += f", push는 `{r['push']}`"
            if r.get("notes"):
                extra += f". 메모: {r['notes']}"
            L.append(extra + ".")

    def repo_list(rs: list[dict[str, Any]]) -> str:
        return ", ".join(
            f"{r['path']}({r['name']}" + (f" — {r['notes']}" if r.get("notes") else "") + ")"
            for r in rs
        )

    ro = [r for r in repos if r["role"] == "read_only"]
    if ro:
        L.append(f"- 읽기 전용 저장소 — 읽기·복사만 한다(수정·커밋·삭제·이동·권한 변경 금지, git은 읽기 명령만): {repo_list(ro)}")
    fb = [r for r in repos if r["role"] == "forbidden"]
    if fb:
        L.append(f"- 접근 금지 저장소 — 읽지도 쓰지도 않는다: {repo_list(fb)}")
    if profile["read_only_paths"]:
        L.append(f"- 읽기 전용 경로 — 읽기·복사만 한다(glob 가능): {', '.join(profile['read_only_paths'])}")
    if profile.get("read_only_rel"):
        L.append(f"- 저장소 내 읽기 전용 경로 — 수정 금지: {', '.join(profile['read_only_rel'])}")

    # write_scope 및 public 가시성 규칙 자동 주입(선언된 경우에만)
    ws = profile.get("write_scope") or {}
    for rname, scopes in ws.items():
        L.append(f"- 허용 쓰기 범위(write_scope — {rname}): {', '.join(scopes)} 안의 파일만 수정한다(소유 밖 경로 및 타 역할의 하위 소유 경로 직접 수정 금지).")
    pub_repos = [r["name"] for r in works if r.get("visibility") == "public"]
    if pub_repos:
        L.append(f"- 공개 저장소 보호({', '.join(pub_repos)}): 호스트 홈 경로·내부/사설 IP·워크스페이스 식별자·비밀 토큰을 파일이나 커밋에 절대 쓰지 않는다.")

    prod = profile["prod"]
    pp, pa = prod.get("ports", []), prod.get("paths", [])
    if pp and pa:
        L.append(f"- 운영: 운영 포트({_dots(pp)})와 운영 경로({', '.join(pa)})는 건드리지 않는다.")
    elif pp:
        L.append(f"- 운영: 운영 포트({_dots(pp)})는 건드리지 않는다.")
    elif pa:
        L.append(f"- 운영: 운영 경로({', '.join(pa)})는 건드리지 않는다.")
    for f in prod.get("forbid", []):
        L.append(f"- 운영 금지: {f}")

    sl = profile["shared_lock"]
    ops = sl.get("heavy_ops", [])
    if sl.get("path"):
        s = f"- 공유 잠금: {sl['path']}"
        if ops:
            s += f" — 무거운 실행({', '.join(ops)})은 이 잠금 아래에서만 한다."
        L.append(s)
    elif ops:
        L.append(f"- 무거운 실행: {', '.join(ops)}")
    for r in sl.get("rules", []):
        L.append(f"- 잠금 규칙: {r}")

    res = profile["resources"]
    mem, io = _fmt_num(res.get("mem_available_min_gib")), _fmt_num(res.get("io_full_avg10_max_pct"))
    retry, wmax = _fmt_num(res.get("wait_retry_min")), _fmt_num(res.get("wait_max_min"))
    if mem or io:
        parts = []
        if mem:
            parts.append(f"MemAvailable {mem} GiB 이상")
        if io:
            parts.append(f"IO 압박(/proc/pressure/io의 full avg10) {io}% 이하")
        s = f"- 자원: 무거운 실행은 시작 전 {', '.join(parts)}일 때만 한다"
        if retry or wmax:
            s += " — 넘으면 무거운 실행을 미루고"
            if retry:
                s += f" {retry}분마다 다시 본다"
            if wmax:
                s += f"(최대 {wmax}분, 그동안 가벼운 일)"
        L.append(s + ".")

    if profile["test_commands"]:
        L.append("- 시험 명령:")
        for c in profile["test_commands"]:
            L.append(f"  - {c['name']}: `{c['cmd']}`" + (f" — {c['notes']}" if c.get("notes") else ""))
    if profile["cli"]:
        L.append("- CLI 필수 인자:")
        for c in profile["cli"]:
            L.append(f"  - {c['name']}: {c['must']}" + (f" (이유: {c['why']})" if c.get("why") else ""))

    ts = profile.get("test_servers") or {}
    tp, tc = ts.get("ports", []), ts.get("closed_ports", [])
    if tp or tc:
        s = "- 시험 서버 포트:"
        if tp:
            s += f" {_dots(tp)}"
        if tc:
            s += f" (시작 전에 비어 있어야 하는 다른 시험 주소: {_dots(tc)} — 실행기가 띄우는 포트는 실행 중 열려 있을 수 있다. 프로필 규칙을 본다)"
        L.append(s + ".")
    L.append(f"- 무거운 실행 위치: {profile['heavy_exec']}(이 호스트에서 직접 실행한다)." if profile["heavy_exec"] == "host" else f"- 무거운 실행 위치: {profile['heavy_exec']}.")
    L.append(f"- 증거·로그 위치: {profile.get('evidence_root') or '/tmp/pk-evidence'} 아래(저장소 안에는 메모·로그 파일을 만들지 않는다).")
    for r in profile["rules"]:
        L.append(f"- {r}")

    if agent_lessons:
        L.append("")
        L.append("[교훈 — 앞 phase에서 배운 규칙]")
        for les in agent_lessons:
            L.append(f"- {les['rule']}")
    if spec.get("decisions_ref") or spec["extra_rules"]:
        L.append("")
        L.append("[이번 라운드 기준·추가 규칙]")
        if spec.get("decisions_ref"):
            L.append(f"- 기준: {spec['decisions_ref']}")
        for r in spec["extra_rules"]:
            L.append(f"- {r}")
    return "\n".join(L)


def render_gate_common_block(
    profile: dict[str, Any],
    gate_lessons: list[dict[str, Any]],
    spec: dict[str, Any],
    prompts_dir: Path,
) -> str:
    text = fill_optional_line_template(
        read_prompt(prompts_dir, "gate_common.txt"),
        profile_template_context(profile, spec),
        "gate_common.txt",
    )
    if gate_lessons:
        text += "\n\n[교훈 — gate에서 지킬 규칙]\n" + "\n".join(f"- {l['rule']}" for l in gate_lessons)
    return text


def compile_round(
    spec_path: str | Path,
    *,
    pack_path: str | Path | None = None,
    profiles_dir: str | Path | None = None,
    lessons_path: str | Path | None = None,
    prompts_dir: str | Path | None = None,
    policy_path: str | Path | None = None,
    allow_draft: bool = False,
    allow_custom_lessons: bool = False,
) -> CompiledRoundIR:
    spec_file = Path(spec_path)
    try:
        pol = policy_mod.load_policy(policy_path)
        pack = schema.load_pack(pack_path)
        if profiles_dir is not None:
            pack = schema.ProjectPack(
                **{**pack.__dict__, "profiles_dir": Path(profiles_dir).resolve()}
            )
        raw_spec = schema.load_yaml_file(spec_file, "라운드 명세")
    except (policy_mod.PolicyError, schema.SchemaError) as exc:
        raise CompileError(exc.errors if isinstance(exc, schema.SchemaError) else str(exc)) from exc

    spec, warns, errs = parse_round_spec(raw_spec, pol)
    profile: dict[str, Any] | None = None
    all_profiles: dict[str, dict[str, Any]] = {}
    if spec.get("profile"):
        try:
            profile = schema.load_profile(
                spec["profile"],
                pack.profiles_dir,
                allow_draft=allow_draft,
                strict_v1=pack.strict_v1_profiles,
            )
            all_profiles = schema.load_all_pack_profiles(pack, allow_draft=True)
        except schema.SchemaError as exc:
            errs.extend(exc.errors)

    if profile is not None and not errs:
        try:
            profile = schema.apply_authorized_work_repos(profile, spec["authorized_work_repos"], pack)
            all_profiles[profile["name"]] = profile
        except schema.SchemaError as exc:
            errs.extend(exc.errors)

    if errs:
        raise CompileError(errs)
    assert profile is not None

    try:
        lessons = schema.load_merged_lessons(pack, Path(lessons_path) if lessons_path else None)
    except schema.SchemaError as exc:
        raise CompileError(exc.errors) from exc

    agent_l, gate_l, master_l = schema.select_lessons(lessons, profile["name"])
    if not allow_custom_lessons and pack.required_lessons:
        present = {l["id"] for l in (*agent_l, *gate_l)}
        missing = [lid for lid in pack.required_lessons if lid not in present]
        if missing:
            raise CompileError(
                f"팩 '{pack.name}'의 프로필 '{profile['name']}' 컴파일에는 필수 정본 교훈이 모두 포함되어야 합니다(누락: {', '.join(missing)})"
            )

    pr_dir = Path(prompts_dir) if prompts_dir else DEFAULT_PROMPTS_DIR
    common = render_common_block(profile, agent_l, spec)
    gate_common = render_gate_common_block(profile, gate_l, spec, pr_dir)

    left = find_placeholders(
        {"common": common, "gate_common": gate_common, "units": spec["units"], "gates": spec["gates"]},
        "SPEC",
        skip_keys=("facts", "prior"),
    )
    if left:
        raise CompileError(
            ["지시문에 채워지지 않은 {{자리표}}가 남았습니다:"] + [f"  {h}" for h in left]
        )

    sess = profile.get("session") or {}
    return CompiledRoundIR(
        spec_path=spec_file.resolve(),
        spec=spec,
        pack=pack,
        policy=pol,
        profile=profile,
        all_profiles=all_profiles,
        common=common,
        gate_common=gate_common,
        agent_lessons=agent_l,
        gate_lessons=gate_l,
        master_lessons=master_l,
        target_workspace_id=sess.get("workspace_id"),
        target_agent_id=sess.get("agent_id"),
        warnings=warns,
    )


def main(argv: list[str] | None = None) -> int:
    from phase_kit.executors import get_adapter

    ap = argparse.ArgumentParser(
        prog="python -m phase_kit.compiler",
        description="라운드 명세와 프로젝트 팩을 실행자 중립 IR로 컴파일하거나 어댑터 발주 산출물을 생성한다.",
    )
    ap.add_argument("subcmd", choices=("ir", "prereview", "unit-prompt", "dispatch-plan"))
    ap.add_argument("spec", help="라운드 명세 YAML 경로")
    ap.add_argument("--pack", default=None, help="프로젝트 팩 폴더 또는 pack.yaml 경로(기본: packs/default)")
    ap.add_argument("--profiles-dir", dest="profiles_dir", default=None)
    ap.add_argument("--lessons", default=None)
    ap.add_argument("--prompts-dir", dest="prompts_dir", default=None)
    ap.add_argument("--policy", default=None)
    ap.add_argument("--adapter", default="managed-worker", help="실행자 어댑터 이름(기본: managed-worker)")
    ap.add_argument("--unit", default=None, help="대상 단위 ID(unit-prompt·dispatch-plan)")
    ap.add_argument("--receipt-path", dest="receipt_path", default=None)
    ap.add_argument("--allow-draft", dest="allow_draft", action="store_true")
    ap.add_argument("-o", "--output", default=None)
    args = ap.parse_args(argv)

    try:
        ir = compile_round(
            args.spec,
            pack_path=args.pack,
            profiles_dir=args.profiles_dir,
            lessons_path=args.lessons,
            prompts_dir=args.prompts_dir,
            policy_path=args.policy,
            allow_draft=args.allow_draft,
        )
        for w in ir.warnings:
            sys.stderr.write(f"경고: {w}\n")

        if args.subcmd == "ir":
            content = json.dumps(ir.to_summary_dict(), ensure_ascii=False, indent=2) + "\n"
        else:
            adapter = get_adapter(args.adapter)
            if args.subcmd == "prereview":
                plan = adapter.prepare_prereview(ir)
                content = plan.prompt
            elif args.subcmd == "unit-prompt":
                if not args.unit:
                    raise CompileError("unit-prompt에는 --unit <단위ID>가 필요합니다")
                plan = adapter.prepare_unit(ir, args.unit, receipt_path=args.receipt_path)
                content = plan.prompt
            else:
                if args.unit:
                    plan = adapter.prepare_unit(ir, args.unit, receipt_path=args.receipt_path)
                else:
                    plan = adapter.prepare_prereview(ir)
                content = json.dumps(plan.to_dict(), ensure_ascii=False, indent=2) + "\n"

        if args.output:
            out_p = Path(args.output)
            if out_p.resolve() == ir.spec_path:
                raise CompileError("-o 출력 경로가 입력 명세 파일과 같습니다")
            out_p.parent.mkdir(parents=True, exist_ok=True)
            out_p.write_text(content, encoding="utf-8", newline="\n")
        else:
            sys.stdout.write(content)
        return 0
    except (CompileError, ValueError, KeyError) as exc:
        if isinstance(exc, CompileError):
            for err in exc.errors:
                sys.stderr.write(f"오류: {err}\n")
        else:
            sys.stderr.write(f"오류: {exc}\n")
        return 1


if __name__ == "__main__":
    sys.exit(main())
