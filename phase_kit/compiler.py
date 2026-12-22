"""Executor-neutral round compiler (Round Spec + PolicyPack + ProjectPack -> CompiledRoundIR + ReceiptContract).

This layer contains zero coupling to any specific agent runtime or external harness CLI.
All execution and dispatch payloads are produced by phase_kit.executors adapters consuming CompiledRoundIR.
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
from phase_kit import resources
from phase_kit import schema

PLACEHOLDER_RE = re.compile(r"\{\{([a-z][a-z0-9_]*)\}\}")
MODEL_ID_RE = re.compile(r"^[A-Za-z0-9._:/-]+$")
EFFORTS = ("low", "medium", "high", "xhigh", "max", "ultra")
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
KNOWN_OPTION_KEYS = {"reverify_skip_small", "facts_max_chars", "allow_gateless"}


class CompileError(ValueError):
    """Raised when compiling a round specification fails validation."""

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
        return guards.validate_receipt_path_outside_repos(
            f"{ev_root}/{rname}/{unit_id}-receipt.json",
            self.profile,
            all_profiles=self.all_profiles,
        )

    def default_baseline_path(self, unit_id: str) -> Path:
        ev_root = (self.profile.get("evidence_root") or "/tmp/pk-evidence").rstrip("/")
        rname = self.spec["meta"]["name"]
        return guards.validate_receipt_path_outside_repos(
            f"{ev_root}/{rname}/{unit_id}-baseline.json",
            self.profile,
            all_profiles=self.all_profiles,
        )

    def to_summary_dict(self) -> dict[str, Any]:
        return {
            "schema": "phase-kit-compiled-ir/v1",
            "round_name": self.spec["meta"]["name"],
            "description": self.spec["meta"]["description"],
            "pack": self.pack.name,
            "policy": f"{self.policy.name}@{self.policy.version}",
            "prereview_required": self.policy.goldfish.prereview_required,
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


def _csv(items: list[Any]) -> str:
    return ", ".join(str(i) for i in items)


def _fmt_num(x: Any) -> str | None:
    if x is None:
        return None
    if isinstance(x, float) and x.is_integer():
        return str(int(x))
    return str(x)


def default_prompts_dir() -> Path:
    return resources.builtin_path("prompts")


def read_prompt(prompts_dir: Path, name: str) -> str:
    p = prompts_dir / name
    if not p.is_file():
        raise CompileError(f"Prompt template file not found: {p}")
    return p.read_text(encoding="utf-8").strip()


def fill_optional_line_template(text: str, values: dict[str, str | None], name: str) -> str:
    found = set(PLACEHOLDER_RE.findall(text))
    unknown = sorted(found - set(values))
    if unknown:
        raise CompileError(f"{name}: unresolved template placeholder(s): " + ", ".join("{{" + u + "}}" for u in unknown))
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


def _valid_model_id(val: Any) -> bool:
    return isinstance(val, str) and bool(MODEL_ID_RE.match(val))


def parse_round_spec(raw: Any, pol: policy_mod.PhasePolicy) -> tuple[dict[str, Any], list[str], list[str]]:
    errs: list[str] = []
    warns: list[str] = []
    if not isinstance(raw, dict):
        return {}, warns, ["Round spec top-level value must be a YAML mapping"]
    for k in raw:
        if k not in KNOWN_SPEC_KEYS:
            warns.append(f"Ignoring unknown top-level key '{k}'")

    meta_in = raw.get("meta")
    meta = {"name": None, "description": None}
    if not isinstance(meta_in, dict):
        errs.append("Required key 'meta' is missing or not a mapping")
    else:
        name, desc = meta_in.get("name"), meta_in.get("description")
        if not isinstance(name, str) or not schema.NAME_RE.match(name):
            errs.append(f"Invalid meta.name '{name}' (expected [a-z0-9-]+)")
        else:
            meta["name"] = name
        if not isinstance(desc, str) or not desc.strip():
            errs.append("Required key 'meta.description' is missing or empty")
        else:
            meta["description"] = desc

    profile = raw.get("profile")
    if not isinstance(profile, str) or not profile:
        errs.append("Required key 'profile' is missing")
        profile = None

    default_model = raw.get("default_model")
    if default_model is not None and not _valid_model_id(default_model):
        errs.append(f"Invalid default_model '{default_model}' — expected provider-neutral model identifier [A-Za-z0-9._:/-]+")
    default_effort = raw.get("default_effort")
    if default_effort is not None and default_effort not in EFFORTS:
        errs.append(f"Unsupported default_effort '{default_effort}' — must be one of {', '.join(EFFORTS)}")

    decisions_ref = raw.get("decisions_ref")
    if decisions_ref is not None and not isinstance(decisions_ref, str):
        errs.append("decisions_ref must be a string")
    base_commit = raw.get("base_commit")
    if base_commit is not None and not isinstance(base_commit, str):
        errs.append("base_commit must be a string")

    extra_rules = raw.get("extra_rules") or []
    if not isinstance(extra_rules, list) or not all(isinstance(x, str) for x in extra_rules):
        errs.append("extra_rules must be a list of strings")
        extra_rules = []

    auth_in = raw.get("authorized_work_repos") or []
    authorized_work_repos: list[str] = []
    if not isinstance(auth_in, list) or not all(isinstance(x, str) and x.strip() for x in auth_in):
        errs.append("authorized_work_repos must be a list of non-empty strings")
    elif len(set(auth_in)) != len(auth_in):
        errs.append("authorized_work_repos contains duplicate repository names")
    else:
        authorized_work_repos = list(auth_in)

    prior: list[dict[str, str]] = []
    prior_in = raw.get("prior") or []
    if not isinstance(prior_in, list):
        errs.append("prior must be a list")
    else:
        for i, p in enumerate(prior_in):
            if isinstance(p, dict) and all(isinstance(p.get(k), str) and p.get(k) for k in ("id", "verdict", "summary")):
                prior.append({"id": p["id"], "verdict": p["verdict"], "summary": p["summary"]})
            else:
                errs.append(f"prior[{i}] requires non-empty 'id', 'verdict', and 'summary' strings")

    facts: list[dict[str, str]] = []
    facts_in = raw.get("facts") or []
    if not isinstance(facts_in, list):
        errs.append("facts must be a list")
    else:
        for i, f in enumerate(facts_in):
            if isinstance(f, dict) and isinstance(f.get("id"), str) and f.get("id") and isinstance(f.get("text"), str):
                facts.append({"id": f["id"], "text": f["text"]})
            else:
                errs.append(f"facts[{i}] requires 'id' and 'text' strings")

    units: list[dict[str, Any]] = []
    units_in = raw.get("units")
    if not isinstance(units_in, list) or not units_in:
        errs.append("Required key 'units' is missing or empty")
    else:
        seen_u: set[str] = set()
        for i, u in enumerate(units_in):
            if not isinstance(u, dict):
                errs.append(f"units[{i}] must be a mapping")
                continue
            for k in u:
                if k not in KNOWN_UNIT_KEYS:
                    warns.append(f"Unit {u.get('id', i)}: ignoring unknown key '{k}'")
            uid = u.get("id")
            if not isinstance(uid, str) or not schema.ID_RE.match(uid):
                errs.append(f"Invalid unit id '{uid}' (expected [A-Za-z0-9-]+)")
                uid_label = f"units[{i}]"
            elif uid in seen_u:
                errs.append(f"Duplicate unit id: {uid}")
                uid_label = uid
            else:
                seen_u.add(uid)
                uid_label = uid
            title = u.get("title")
            if not isinstance(title, str) or not title.strip():
                errs.append(f"Unit {uid_label}: missing required 'title'")
            prompt = u.get("prompt")
            if not isinstance(prompt, str) or not prompt.strip():
                errs.append(f"Unit {uid_label}: missing required 'prompt'")
            accept = u.get("accept")
            if isinstance(accept, str):
                errs.append(f"Unit {uid_label}: 'accept' must be a list of strings, not a single string")
                accept = None
            elif not isinstance(accept, list) or not accept or not all(isinstance(a, str) and a.strip() for a in accept):
                errs.append(f"Unit {uid_label}: 'accept' must be a non-empty list of strings")
                accept = None
            models_in = u.get("models") or {}
            models: dict[str, str] = {}
            if isinstance(models_in, dict):
                for st, m in models_in.items():
                    if st not in STAGES or not _valid_model_id(m):
                        errs.append(f"Unit {uid_label}: invalid models.{st}={m!r}")
                    else:
                        models[st] = m
            efforts_in = u.get("efforts") or {}
            efforts: dict[str, str] = {}
            if isinstance(efforts_in, dict):
                for st, ef in efforts_in.items():
                    if st not in STAGES or ef not in EFFORTS:
                        errs.append(f"Unit {uid_label}: invalid efforts.{st}={ef!r}")
                    else:
                        efforts[st] = ef
            group = u.get("group")
            if group is not None and (not isinstance(group, str) or not schema.ID_RE.match(group)):
                errs.append(f"Unit {uid_label}: invalid group identifier")
            smoke = u.get("smoke")
            if group and smoke:
                errs.append(f"Unit {uid_label}: parallel group units cannot define per-unit smoke commands")
            if smoke is not None and not isinstance(smoke, str):
                errs.append(f"Unit {uid_label}: smoke must be a string or null")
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
                    errs.append(f"Units in group '{g2}' are non-contiguous — group members must be listed consecutively")
            prev_group = g2

    gates: list[dict[str, Any]] = []
    gates_in = raw.get("gates") or []
    if not isinstance(gates_in, list):
        errs.append("gates must be a list")
    else:
        seen_g: set[str] = set()
        for i, g in enumerate(gates_in):
            if not isinstance(g, dict):
                errs.append(f"gates[{i}] must be a mapping")
                continue
            for gk in g:
                if gk not in KNOWN_GATE_KEYS:
                    warns.append(f"Gate {g.get('name', i)}: ignoring unknown key '{gk}'")
            gname = g.get("name")
            if not isinstance(gname, str) or not gname or ":" in gname or "\n" in gname:
                errs.append(f"gates[{i}]: invalid gate name {gname!r}")
            elif gname in seen_g:
                errs.append(f"Duplicate gate name: {gname}")
            else:
                seen_g.add(gname)
            gprompt = g.get("prompt")
            if not isinstance(gprompt, str) or not gprompt.strip():
                errs.append(f"Gate {gname}: missing required 'prompt'")
            gmodel = g.get("model")
            if gmodel is not None and not _valid_model_id(gmodel):
                errs.append(f"Gate {gname}: invalid model identifier {gmodel!r}")
            geffort = g.get("effort")
            if geffort is not None and geffort not in EFFORTS:
                errs.append(f"Gate {gname}: unsupported effort {geffort!r}")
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
        "reverify_small_max_diff_lines": pol.goldfish.reverify_small_max_diff_lines,
        "reverify_small_max_diff_files": pol.goldfish.reverify_small_max_diff_files,
        "stop_on_reverify_blocking": pol.goldfish.stop_on_reverify_blocking,
        "facts_max_chars": 9000,
        "allow_gateless": False,
    }
    if isinstance(opts_in, dict):
        for k, v in opts_in.items():
            if k in ("reverify_skip_small", "allow_gateless") and isinstance(v, bool):
                options[k] = v
            elif k == "facts_max_chars" and isinstance(v, int) and not isinstance(v, bool) and v > 0:
                options[k] = v
            elif k not in KNOWN_OPTION_KEYS:
                warns.append(f"Ignoring unknown option '{k}'")

    if pol.require_regression_gate and not gates and not options["allow_gateless"]:
        errs.append(
            f"Policy '{pol.name}' requires at least one end-of-round regression gate in 'gates' "
            "(or set options.allow_gateless: true when compiling an exploratory round)"
        )

    for f in facts:
        if len(f["text"].strip()) > 800:
            errs.append(f"Fact '{f['id']}' exceeds 800 characters")
    initial_chars = sum(len(f"{f['id']}: {f['text'].strip()}") + 1 for f in facts)
    if facts and initial_chars > options["facts_max_chars"] // 2:
        errs.append("Initial facts total exceeds half of facts_max_chars")

    spec = {
        "meta": meta,
        "profile": profile,
        "default_model": default_model or "default",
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
        "test_ports": _csv(ports) if ports else None,
        "prod_ports": _csv(prod_ports) if prod_ports else None,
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
    L: list[str] = ["[Common Rules — Mandatory]"]
    repos = profile["repos"]
    works = [r for r in repos if r["role"] == "work"]
    if works:
        w = works[0]
        wpath = guards.effective_repo_path(w)
        s = f"- Primary work repository: **{wpath}** ({w['name']}"
        if w.get("branch"):
            s += f", branch {w['branch']}"
        s += "). Check HEAD via `git log` before starting. Perform all edits, tests, and commits here."
        if w.get("branch") and w.get("push"):
            s += f" Target branch: {w['branch']}, push via `{w['push']}`, ahead 0."
        elif w.get("branch"):
            s += f" Target branch: {w['branch']}."
        elif w.get("push"):
            s += f" Push via `{w['push']}`, ahead 0."
        s += " Commit incrementally immediately after passing tests."
        if w.get("notes"):
            s += f" Note: {w['notes']}"
        L.append(s)
        for r in works[1:]:
            rpath = guards.effective_repo_path(r)
            extra = f"- Additional work repository: **{rpath}** ({r['name']}"
            if r.get("branch"):
                extra += f", branch {r['branch']}"
            extra += ")"
            if r.get("push"):
                extra += f", push via `{r['push']}`"
            if r.get("notes"):
                extra += f". Note: {r['notes']}"
            L.append(extra + ".")

    def repo_list(rs: list[dict[str, Any]]) -> str:
        return ", ".join(
            f"{r['path']} ({r['name']}" + (f" — {r['notes']}" if r.get("notes") else "") + ")"
            for r in rs
        )

    ro = [r for r in repos if r["role"] == "read_only"]
    if ro:
        L.append(f"- Read-only repositories — read/copy only (no edits, commits, deletes, moves, or permission changes; read-only git commands only): {repo_list(ro)}")
    fb = [r for r in repos if r["role"] == "forbidden"]
    if fb:
        L.append(f"- Forbidden repositories — neither read nor write: {repo_list(fb)}")
    if profile["read_only_paths"]:
        L.append(f"- Read-only host paths — read/copy only (globs allowed): {', '.join(profile['read_only_paths'])}")
    if profile.get("read_only_rel"):
        L.append(f"- Read-only repo-relative paths — do not modify: {', '.join(profile['read_only_rel'])}")

    ws = profile.get("write_scope") or {}
    for rname, scopes in ws.items():
        L.append(f"- Allowed write_scope ({rname}): modify files strictly within {', '.join(scopes)} (never edit out-of-scope paths or sub-paths owned by sibling profiles).")
    pub_repos = [r["name"] for r in works if r.get("visibility") == "public"]
    if pub_repos:
        L.append(f"- Public repository hygiene ({', '.join(pub_repos)}): never write host home paths, private/internal IPs, workspace identifiers, or secret tokens in files or commit messages.")

    prod = profile["prod"]
    pp, pa = prod.get("ports", []), prod.get("paths", [])
    if pp and pa:
        L.append(f"- Production safety: never touch production ports ({_csv(pp)}) or production paths ({', '.join(pa)}).")
    elif pp:
        L.append(f"- Production safety: never touch production ports ({_csv(pp)}).")
    elif pa:
        L.append(f"- Production safety: never touch production paths ({', '.join(pa)}).")
    for f in prod.get("forbid", []):
        L.append(f"- Production prohibition: {f}")

    sl = profile["shared_lock"]
    ops = sl.get("heavy_ops", [])
    if sl.get("path"):
        s = f"- Shared lock: {sl['path']}"
        if ops:
            s += f" — run heavy operations ({', '.join(ops)}) strictly under this lock."
        L.append(s)
    elif ops:
        L.append(f"- Heavy operations: {', '.join(ops)}")
    for r in sl.get("rules", []):
        L.append(f"- Lock rule: {r}")

    res = profile["resources"]
    mem, io = _fmt_num(res.get("mem_available_min_gib")), _fmt_num(res.get("io_full_avg10_max_pct"))
    retry, wmax = _fmt_num(res.get("wait_retry_min")), _fmt_num(res.get("wait_max_min"))
    if mem or io:
        parts = []
        if mem:
            parts.append(f"MemAvailable >= {mem} GiB")
        if io:
            parts.append(f"IO pressure (/proc/pressure/io full avg10) <= {io}%")
        s = f"- Resource floor: start heavy runs only when {' and '.join(parts)}"
        if retry or wmax:
            s += " — otherwise defer heavy execution"
            if retry:
                s += f" and re-check every {retry}m"
            if wmax:
                s += f" (up to {wmax}m while doing lightweight work)"
        L.append(s + ".")

    if profile["test_commands"]:
        L.append("- Test commands:")
        for c in profile["test_commands"]:
            L.append(f"  - {c['name']}: `{c['cmd']}`" + (f" — {c['notes']}" if c.get("notes") else ""))
    if profile["cli"]:
        L.append("- Required CLI flags:")
        for c in profile["cli"]:
            L.append(f"  - {c['name']}: {c['must']}" + (f" (reason: {c['why']})" if c.get("why") else ""))

    ts = profile.get("test_servers") or {}
    tp, tc = ts.get("ports", []), ts.get("closed_ports", [])
    if tp or tc:
        s = "- Test server ports:"
        if tp:
            s += f" {_csv(tp)}"
        if tc:
            s += f" (ports that must be free before launch: {_csv(tc)} — ports spawned by the active test runner may be open during execution; follow profile rules)"
        L.append(s + ".")
    L.append(f"- Heavy execution target: {profile['heavy_exec']} (run directly on this host)." if profile["heavy_exec"] == "host" else f"- Heavy execution target: {profile['heavy_exec']}.")
    L.append(f"- Evidence & log root: under {profile.get('evidence_root') or '/tmp/pk-evidence'} (never create scratch notes or logs inside any repository).")
    for r in profile["rules"]:
        L.append(f"- {r}")

    if agent_lessons:
        L.append("")
        L.append("[Lessons — Rules Learned from Prior Phases]")
        for les in agent_lessons:
            L.append(f"- {les['rule']}")
    if spec.get("decisions_ref") or spec["extra_rules"]:
        L.append("")
        L.append("[Round Baseline & Additional Rules]")
        if spec.get("decisions_ref"):
            L.append(f"- Decisions reference: {spec['decisions_ref']}")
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
        text += "\n\n[Lessons — Gate Rules]\n" + "\n".join(f"- {l['rule']}" for l in gate_lessons)
    return text


def render_full_prereview_text(ir: CompiledRoundIR, *, header_tag: str) -> str:
    """Build a complete, self-contained goldfish pre-review prompt containing all unit acceptance criteria, prompts, smoke commands, and gates."""
    spec = ir.spec
    profile = ir.profile
    gf = ir.policy.goldfish
    cats_bar = "|".join(gf.prereview_category_ids)
    works = [f"{guards.effective_repo_path(r)} ({r['name']})" for r in profile["repos"] if r["role"] == "work"]
    work_str = ", ".join(works) if works else "(no work repositories)"

    lines: list[str] = [
        f'You are the "Goldfish Pre-Reviewer" ({header_tag}). You have zero implementation conversation context. Your mission is to read the full round instructions about to be dispatched to downstream workers and catch anything that will block execution, cause misinterpretation, or waste significant time.',
        "Modify zero files (read, grep, and lightweight inspection commands only — no test runs, container launches, builds, or file writes). Return plain text only so the lead session can archive it as `goldfish-review.txt`. Finish within 15 minutes.",
        "",
        f"[Target Round] {spec['meta']['name']} — {spec['meta']['description']}",
        f"- Profile: {profile['name']} (runtime: {profile['runtime']}, status: {profile['status']})",
        f"- Policy: {ir.policy.name}@{ir.policy.version} (prereview_required={gf.prereview_required}, max_findings={gf.prereview_max_findings})",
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
        f'`#<n> [{cats_bar}] <location (unit ID + acceptance # or gate name)> — <one-line issue> / Evidence (<file:line>) / Proposal (<1-2 drop-in replacement sentences>)`. At most {gf.prereview_max_findings} findings ordered by severity, followed by 5-8 lines of "Premise Check" (`premise -> valid/invalid + evidence`).',
    ])
    return "\n".join(lines).rstrip() + "\n"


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
        raw_spec = schema.load_yaml_file(spec_file, "Round spec")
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
                f"Compiling profile '{profile['name']}' in pack '{pack.name}' requires canonical lesson(s): {', '.join(missing)}"
            )

    pr_dir = Path(prompts_dir) if prompts_dir else default_prompts_dir()
    common = render_common_block(profile, agent_l, spec)
    gate_common = render_gate_common_block(profile, gate_l, spec, pr_dir)

    left = find_placeholders(
        {"common": common, "gate_common": gate_common, "units": spec["units"], "gates": spec["gates"]},
        "SPEC",
        skip_keys=("facts", "prior"),
    )
    if left:
        raise CompileError(
            ["Unresolved {{placeholder}} tokens remain in compiled instructions:"] + [f"  {h}" for h in left]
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
        description="Compile a round spec and project pack into executor-neutral IR or adapter dispatch artifacts.",
    )
    ap.add_argument("subcmd", choices=("ir", "prereview", "unit-prompt", "round-artifact", "dispatch-plan"))
    ap.add_argument("spec", help="Path to round spec YAML")
    ap.add_argument("--pack", default=None, help="Project pack directory or pack.yaml path (default: packs/default)")
    ap.add_argument("--profiles-dir", dest="profiles_dir", default=None)
    ap.add_argument("--lessons", default=None)
    ap.add_argument("--prompts-dir", dest="prompts_dir", default=None)
    ap.add_argument("--policy", default=None)
    ap.add_argument("--adapter", default="managed-worker", help="Executor adapter name (default: managed-worker)")
    ap.add_argument("--unit", default=None, help="Target unit ID (required for unit-prompt; optional for dispatch-plan)")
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
            sys.stderr.write(f"warning: {w}\n")

        if args.subcmd == "ir":
            content = json.dumps(ir.to_summary_dict(), ensure_ascii=False, indent=2) + "\n"
        else:
            adapter = get_adapter(args.adapter)
            if args.subcmd == "prereview":
                plan = adapter.prepare_prereview(ir)
                content = plan.prompt
            elif args.subcmd == "unit-prompt":
                if not args.unit:
                    raise CompileError("unit-prompt requires --unit <unit_id>")
                plan = adapter.prepare_unit(ir, args.unit, receipt_path=args.receipt_path)
                content = plan.prompt
            elif args.subcmd == "round-artifact":
                plan = adapter.prepare_round(ir)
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
                raise CompileError("-o output path cannot overwrite the input spec file")
            out_p.parent.mkdir(parents=True, exist_ok=True)
            out_p.write_text(content, encoding="utf-8", newline="\n")
        else:
            sys.stdout.write(content)
        return 0
    except (CompileError, ValueError, KeyError) as exc:
        if isinstance(exc, CompileError):
            for err in exc.errors:
                sys.stderr.write(f"error: {err}\n")
        else:
            sys.stderr.write(f"error: {exc}\n")
        return 1


if __name__ == "__main__":
    sys.exit(main())
