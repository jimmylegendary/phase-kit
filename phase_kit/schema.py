"""Unified Project Pack, Profile (v1/v2), and Lessons schema validator plus ownership (repos + write_scope) resolver.

Supported topologies:
1. Multi-repository ownership: per-profile repos[].role (work | read_only | forbidden) + temporary authorized_work_repos promotion
2. Shared-repository sub-path ownership: write_scope.<repo_name> prefix list resolved by longest-prefix precedence
3. Multi-session workspace binding: session.{agent_id, workspace_id} and role (supervisor | lead | worker | master | audit)
4. Public repository hygiene: repos[].visibility == 'public' activates host-home, private-IP, and secret-token leak guards
5. Worker routing policy: defaults to None (unrestricted); forwarded to executor adapters only when opted in by pack.yaml
"""
from __future__ import annotations

import fnmatch
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from phase_kit import resources
from phase_kit import timeutil as tu

NAME_RE = re.compile(r"^[a-z0-9-]+$")
ID_RE = re.compile(r"^[A-Za-z0-9-]+$")
RUNTIMES = ("claude", "codex", "antigravity", "agnostic")
REPO_ROLES = ("work", "read_only", "forbidden")
VISIBILITIES = ("private", "private-local", "public")
HEAVY_EXECS = ("host", "cpu-server", "gpu")
AUDIENCES = ("agent", "gate", "master")
SESSION_ROLES = ("supervisor", "lead", "worker", "master", "audit")


class SchemaError(ValueError):
    """Raised when a pack, profile, or lessons YAML fails schema validation."""

    def __init__(self, errors: str | list[str]):
        if isinstance(errors, str):
            errors = [errors]
        self.errors = list(errors)
        super().__init__("\n".join(self.errors))


@dataclass(frozen=True)
class RoutingPolicy:
    usage_check_cmd: str | None = None
    forbidden_patterns: tuple[str, ...] = ()
    allowed_pools: tuple[str, ...] = ()
    min_pool_share: dict[str, float] = field(default_factory=dict)
    guidance: str | None = None


@dataclass(frozen=True)
class StandingWorkerConfig:
    control_script: str
    approved_workers: tuple[str, ...]
    approved_models: tuple[str, ...]
    schema_prefix: str = "phase-kit-standing"


@dataclass(frozen=True)
class PublicLeakGuardConfig:
    forbid_host_home: bool = True
    forbid_private_ips: bool = True
    extra_forbidden_substrings: tuple[str, ...] = ()


@dataclass(frozen=True)
class ProjectPack:
    name: str
    description: str
    pack_dir: Path
    profiles_dir: Path
    lessons_file: Path | None
    lessons_mode: str  # "overlay" | "standalone"
    required_lessons: tuple[str, ...]
    disallowed_work_overrides: tuple[str, ...]
    routing_policy: RoutingPolicy | None
    standing_worker: StandingWorkerConfig | None
    public_leak_guard: PublicLeakGuardConfig
    strict_v1_profiles: bool = False


def _is_int(x: Any) -> bool:
    return isinstance(x, int) and not isinstance(x, bool)


def _is_num(x: Any) -> bool:
    return tu.is_finite_num(x)


def _is_str_list(x: Any) -> bool:
    return isinstance(x, list) and all(isinstance(i, str) for i in x)


def _is_same_or_subpath(child: str, parent: str) -> bool:
    """Check whether child is equal to or inside parent under both lexical and canonical realpath forms."""
    for c_raw, p_raw in (
        (Path(os.path.normpath(child)), Path(os.path.normpath(parent))),
        (Path(os.path.realpath(child)), Path(os.path.realpath(parent))),
    ):
        if c_raw == p_raw or c_raw.is_relative_to(p_raw):
            return True
    return False


def normalize_rel_scope_prefix(raw_pref: str) -> str | None:
    """Validate and normalize a repo-relative scope prefix without corrupting dotfile names like '.github/'."""
    if not isinstance(raw_pref, str) or not raw_pref:
        return None
    if any(ch in raw_pref for ch in ("\x00", "\n", "\r", "\t", "\\")):
        return None
    if raw_pref != raw_pref.strip() and not raw_pref.strip():
        return None
    if raw_pref.startswith("/"):
        return None
    pref = raw_pref[2:] if raw_pref.startswith("./") else raw_pref
    if not pref or pref.startswith("/"):
        return None
    is_dir = pref.endswith("/")
    core = pref.rstrip("/")
    if not core:
        return None
    parts = core.split("/")
    if any(seg in ("", ".", "..") for seg in parts):
        return None
    return "/".join(parts) + ("/" if is_dir else "")


def load_yaml_file(path: Path, label: str) -> Any:
    if not path.is_file():
        raise SchemaError(f"{label} file not found: {path}")
    try:
        return yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise SchemaError(f"Invalid YAML syntax in {label} ({path}): {exc}") from exc
    except UnicodeDecodeError as exc:
        raise SchemaError(f"{label} file is not valid UTF-8 ({path}): {exc}") from exc


def _resolve_rel(base_dir: Path, raw: str | None, default_rel: str | None = None) -> Path | None:
    if raw is None:
        return (base_dir / default_rel).resolve() if default_rel else None
    p = Path(raw)
    return p.resolve() if p.is_absolute() else (base_dir / p).resolve()


def load_pack(pack_path_or_dir: str | Path | None = None) -> ProjectPack:
    if pack_path_or_dir is None:
        pack_file = resources.builtin_path("packs/default/pack.yaml")
    else:
        cand = Path(pack_path_or_dir)
        pack_file = (cand / "pack.yaml") if cand.is_dir() else cand
    raw = load_yaml_file(pack_file, "Project pack")
    if not isinstance(raw, dict) or raw.get("schema_version") != 1 or isinstance(raw.get("schema_version"), bool):
        raise SchemaError(f"Project pack ({pack_file}) must be a mapping with schema_version: 1")
    name = raw.get("name")
    if not isinstance(name, str) or not NAME_RE.match(name):
        raise SchemaError(f"Invalid project pack name '{name}' (expected [a-z0-9-]+)")
    base_dir = pack_file.resolve().parent
    profiles_dir = _resolve_rel(base_dir, raw.get("profiles_dir"), "profiles")
    assert profiles_dir is not None
    lessons_file = _resolve_rel(base_dir, raw.get("lessons_file"), None)
    lessons_mode = raw.get("lessons_mode", "overlay")
    if lessons_mode not in ("overlay", "standalone"):
        raise SchemaError(f"lessons_mode must be 'overlay' or 'standalone' (got {lessons_mode!r})")

    req_lessons = raw.get("required_lessons") or []
    if not _is_str_list(req_lessons):
        raise SchemaError("required_lessons must be a list of strings")
    disallowed = raw.get("disallowed_work_overrides") or []
    if not _is_str_list(disallowed):
        raise SchemaError("disallowed_work_overrides must be a list of strings")

    rp_raw = raw.get("routing_policy")
    rp: RoutingPolicy | None = None
    if rp_raw is not None:
        if not isinstance(rp_raw, dict):
            raise SchemaError("routing_policy must be a mapping or null")
        min_share_raw = rp_raw.get("min_pool_share") or {}
        if not isinstance(min_share_raw, dict) or not all(
            isinstance(k, str) and _is_num(v) and 0.0 <= float(v) <= 1.0 for k, v in min_share_raw.items()
        ):
            raise SchemaError("routing_policy.min_pool_share must map pool names to finite shares in [0.0, 1.0]")
        rp = RoutingPolicy(
            usage_check_cmd=rp_raw.get("usage_check_cmd"),
            forbidden_patterns=tuple(rp_raw.get("forbidden_patterns") or ()),
            allowed_pools=tuple(rp_raw.get("allowed_pools") or ()),
            min_pool_share={k: float(v) for k, v in min_share_raw.items()},
            guidance=rp_raw.get("guidance"),
        )

    sw_raw = raw.get("standing_worker")
    sw: StandingWorkerConfig | None = None
    if sw_raw is not None:
        if not isinstance(sw_raw, dict) or not isinstance(sw_raw.get("control_script"), str):
            raise SchemaError("standing_worker requires a 'control_script' string")
        sw = StandingWorkerConfig(
            control_script=sw_raw["control_script"],
            approved_workers=tuple(sw_raw.get("approved_workers") or ()),
            approved_models=tuple(sw_raw.get("approved_models") or ()),
            schema_prefix=str(sw_raw.get("schema_prefix") or "phase-kit-standing"),
        )

    pl_raw = raw.get("public_leak_guard") or {}
    pl = PublicLeakGuardConfig(
        forbid_host_home=bool(pl_raw.get("forbid_host_home", True)),
        forbid_private_ips=bool(pl_raw.get("forbid_private_ips", True)),
        extra_forbidden_substrings=tuple(pl_raw.get("extra_forbidden_substrings") or ()),
    )

    return ProjectPack(
        name=name,
        description=str(raw.get("description") or ""),
        pack_dir=base_dir,
        profiles_dir=profiles_dir,
        lessons_file=lessons_file,
        lessons_mode=lessons_mode,
        required_lessons=tuple(req_lessons),
        disallowed_work_overrides=tuple(disallowed),
        routing_policy=rp,
        standing_worker=sw,
        public_leak_guard=pl,
        strict_v1_profiles=bool(raw.get("strict_v1_profiles", False)),
    )


KNOWN_PROFILE_KEYS = {
    "schema_version", "name", "status", "runtime", "description", "owns", "role", "session",
    "repos", "write_scope", "read_only", "read_only_paths", "assumes",
    "test_commands", "shared_lock", "resources", "prod", "test_servers", "cli",
    "heavy_exec", "evidence_root", "container_prefix", "budgets", "rules",
}
KNOWN_REPO_KEYS = {"name", "path", "role", "branch", "push", "worktree", "visibility", "notes"}


def normalize_and_validate_profile(
    raw: Any,
    expect_name: str,
    *,
    strict_v1: bool = False,
) -> tuple[dict[str, Any] | None, list[str]]:
    """Validate both v1 and lightweight v2 profiles into a single normalized dictionary."""
    p = f"Profile '{expect_name}'"
    if not isinstance(raw, dict):
        return None, [f"{p}: top-level value must be a mapping"]
    errs: list[str] = []

    unknown = sorted(set(raw) - KNOWN_PROFILE_KEYS)
    if unknown:
        errs.append(f"{p}: unknown key(s): {', '.join(unknown)}")

    sv = raw.get("schema_version")
    if sv not in (1, 2) or isinstance(sv, bool):
        errs.append(f"{p}: schema_version must be 1 or 2 (got {sv!r})")
    if raw.get("name") != expect_name:
        errs.append(f"{p}: name '{raw.get('name')}' does not match filename '{expect_name}'")

    status = raw.get("status")
    if status not in ("active", "draft"):
        errs.append(f"{p}: status must be 'active' or 'draft' (got {status!r})")
    runtime = raw.get("runtime", "agnostic" if sv == 2 else None)
    if runtime not in RUNTIMES:
        errs.append(f"{p}: runtime must be one of {', '.join(RUNTIMES)} (got {runtime!r})")

    desc = raw.get("description") if raw.get("description") is not None else raw.get("owns")
    if not isinstance(desc, str) or not desc.strip():
        errs.append(f"{p}: description (or owns) must be a non-empty string")
        desc = ""

    role = raw.get("role")
    if role is not None and role not in SESSION_ROLES:
        errs.append(f"{p}: role must be one of {', '.join(SESSION_ROLES)} (got {role!r})")

    session = raw.get("session") or {}
    if not isinstance(session, dict):
        errs.append(f"{p}: session must be a mapping")
        session = {}

    if strict_v1:
        for req_k in ("read_only_paths", "test_commands", "shared_lock", "resources", "prod", "cli", "heavy_exec", "rules"):
            if req_k not in raw:
                errs.append(f"{p}: missing required key '{req_k}' in strict_v1 mode")

    heavy_exec = raw.get("heavy_exec", "host")
    if heavy_exec not in HEAVY_EXECS:
        errs.append(f"{p}: heavy_exec must be one of host, cpu-server, gpu")

    repos_in = raw.get("repos")
    repos: list[dict[str, Any]] = []
    work_paths: list[str] = []
    all_repo_locations: list[str] = []
    repo_names: set[str] = set()
    repo_roles_by_name: dict[str, str] = {}
    repo_paths: set[str] = set()
    if not isinstance(repos_in, list) or not repos_in:
        errs.append(f"{p}: repos must be a non-empty list")
    else:
        for i, r in enumerate(repos_in):
            if not isinstance(r, dict):
                errs.append(f"{p}: repos[{i}] must be a mapping")
                continue
            unk_r = sorted(set(r) - KNOWN_REPO_KEYS)
            if unk_r:
                errs.append(f"{p}: repos[{i}] unknown key(s): {', '.join(unk_r)}")
            rname, rpath, rrole = r.get("name"), r.get("path"), r.get("role")
            if not isinstance(rname, str) or not rname.strip():
                errs.append(f"{p}: repos[{i}].name must be non-empty")
            elif rname in repo_names:
                errs.append(f"{p}: duplicate repository name: {rname}")
            else:
                repo_names.add(rname)
            if not isinstance(rpath, str) or not rpath.startswith("/") or ".." in Path(rpath).parts:
                errs.append(f"{p}: repos[{i}].path must be a normalized absolute path without '..' ({rpath!r})")
            elif rpath in repo_paths:
                errs.append(f"{p}: duplicate repository path: {rpath}")
            else:
                repo_paths.add(rpath)
                all_repo_locations.append(rpath)
            if rrole not in REPO_ROLES:
                errs.append(f"{p}: repos[{i}].role must be one of work, read_only, forbidden ({rrole!r})")
            else:
                if isinstance(rname, str) and rname.strip():
                    repo_roles_by_name[rname] = rrole
                if rrole == "work" and isinstance(rpath, str) and rpath.startswith("/"):
                    work_paths.append(rpath)
            vis = r.get("visibility", "private")
            if vis not in VISIBILITIES:
                errs.append(f"{p}: invalid repos[{i}].visibility ({vis!r})")
            wt = r.get("worktree")
            if wt is not None:
                if not isinstance(wt, str) or not wt.startswith("/") or ".." in Path(wt).parts:
                    errs.append(f"{p}: repos[{i}].worktree must be an absolute path without '..'")
                else:
                    all_repo_locations.append(wt)
                    if rrole == "work":
                        work_paths.append(wt)
            for opt_k in ("branch", "push", "notes"):
                if r.get(opt_k) is not None and (not isinstance(r[opt_k], str) or not r[opt_k].strip()):
                    errs.append(f"{p}: repos[{i}].{opt_k} must be a non-empty string")
            repos.append({
                "name": rname,
                "path": rpath,
                "role": rrole,
                "branch": r.get("branch"),
                "push": r.get("push"),
                "worktree": wt,
                "visibility": vis,
                "notes": r.get("notes"),
            })

    ws_in = raw.get("write_scope") or {}
    write_scope: dict[str, list[str]] = {}
    if not isinstance(ws_in, dict):
        errs.append(f"{p}: write_scope must be a mapping {{<repo_name>: [<relative_prefix>...]}}")
    else:
        for rname, prefixes in ws_in.items():
            if not isinstance(rname, str) or rname not in repo_names:
                errs.append(f"{p}: write_scope references undeclared repository '{rname}' (declared: {sorted(repo_names)})")
                continue
            if repo_roles_by_name.get(rname) == "forbidden":
                errs.append(f"{p}: write_scope cannot be declared on forbidden repository '{rname}'")
                continue
            if not _is_str_list(prefixes) or not prefixes:
                errs.append(f"{p}: write_scope.{rname} must be a non-empty list of strings")
                continue
            cleaned_p: list[str] = []
            for pref in prefixes:
                norm_pref = normalize_rel_scope_prefix(pref)
                if norm_pref is None:
                    errs.append(f"{p}: write_scope.{rname} path {pref!r} must be a clean repo-relative path without leading '/' or '..'")
                elif norm_pref not in cleaned_p:
                    cleaned_p.append(norm_pref)
            write_scope[rname] = cleaned_p

    rop_in = raw.get("read_only_paths") or []
    read_only_rel_in = raw.get("read_only") or []
    read_only_rel: list[str] = []
    if not _is_str_list(rop_in):
        errs.append(f"{p}: read_only_paths must be a list of strings")
        rop_in = []
    if not _is_str_list(read_only_rel_in):
        errs.append(f"{p}: read_only must be a list of strings")
        read_only_rel_in = []
    else:
        for ro_item in read_only_rel_in:
            norm_ro = normalize_rel_scope_prefix(ro_item)
            if norm_ro is None:
                errs.append(f"{p}: read_only path {ro_item!r} must be a repo-relative path without leading '/' or '..'")
            else:
                read_only_rel.append(norm_ro)
    for pat in rop_in:
        if not pat.startswith("/"):
            errs.append(f"{p}: read_only_paths entries must be absolute paths ({pat})")
        for wp in work_paths:
            if fnmatch.fnmatch(wp, pat) or (not any(ch in pat for ch in "*?[") and _is_same_or_subpath(wp, pat)):
                errs.append(f"{p}: work repository ({wp}) is inside read_only_path ({pat})")

    tc_in = raw.get("test_commands") or []
    test_commands: list[dict[str, Any]] = []
    if not isinstance(tc_in, list):
        errs.append(f"{p}: test_commands must be a list")
    else:
        seen_tc: set[str] = set()
        for i, tc in enumerate(tc_in):
            if not isinstance(tc, dict) or not isinstance(tc.get("name"), str) or not isinstance(tc.get("cmd"), str):
                errs.append(f"{p}: test_commands[{i}] requires 'name' and 'cmd' strings")
                continue
            if tc["name"] in seen_tc:
                errs.append(f"{p}: duplicate test_commands name: {tc['name']}")
            seen_tc.add(tc["name"])
            test_commands.append({"name": tc["name"], "cmd": tc["cmd"], "notes": tc.get("notes")})

    sl_in = raw.get("shared_lock")
    shared_lock = {"path": None, "heavy_ops": [], "rules": []}
    if sl_in is not None:
        if not isinstance(sl_in, dict):
            errs.append(f"{p}: shared_lock must be a mapping")
        else:
            lp = sl_in.get("path")
            if lp is not None and (not isinstance(lp, str) or not lp.startswith("/")):
                errs.append(f"{p}: shared_lock.path must be an absolute path or null")
            hops = sl_in.get("heavy_ops") or []
            srules = sl_in.get("rules") or []
            if not _is_str_list(hops) or not _is_str_list(srules):
                errs.append(f"{p}: shared_lock.heavy_ops and rules must be lists of strings")
            if lp is None and hops:
                errs.append(f"{p}: shared_lock.path cannot be null when heavy_ops is non-empty")
            shared_lock = {"path": lp, "heavy_ops": list(hops), "rules": list(srules)}

    res_in = raw.get("resources")
    resources_cfg = {"mem_available_min_gib": None, "io_full_avg10_max_pct": None, "wait_retry_min": None, "wait_max_min": None}
    if res_in is not None:
        if not isinstance(res_in, dict):
            errs.append(f"{p}: resources must be a mapping")
        else:
            for k, v in res_in.items():
                if k not in resources_cfg:
                    errs.append(f"{p}: unknown resources key: {k}")
                elif v is not None and (not _is_num(v) or float(v) < 0):
                    errs.append(f"{p}: resources.{k} must be a non-negative finite number or null")
                else:
                    resources_cfg[k] = v

    prod_in = raw.get("prod")
    prod = {"ports": [], "paths": [], "forbid": []}
    if prod_in is not None:
        if not isinstance(prod_in, dict):
            errs.append(f"{p}: prod must be a mapping")
        else:
            pports = prod_in.get("ports") or []
            ppaths = prod_in.get("paths") or []
            pforbid = prod_in.get("forbid") or []
            if not (isinstance(pports, list) and all(_is_int(x) and 1 <= x <= 65535 for x in pports)):
                errs.append(f"{p}: prod.ports must be a list of integers in 1..65535")
            if not _is_str_list(ppaths) or not _is_str_list(pforbid):
                errs.append(f"{p}: prod.paths and prod.forbid must be lists of strings")
            prod = {"ports": list(pports), "paths": list(ppaths), "forbid": list(pforbid)}

    ts_in = raw.get("test_servers")
    test_servers = None
    if ts_in is not None:
        if not isinstance(ts_in, dict):
            errs.append(f"{p}: test_servers must be a mapping")
        else:
            tp = ts_in.get("ports") or []
            tc_p = ts_in.get("closed_ports") or []
            if not (isinstance(tp, list) and all(_is_int(x) and 1 <= x <= 65535 for x in tp)):
                errs.append(f"{p}: test_servers.ports must be a list of valid port integers")
            if not (isinstance(tc_p, list) and all(_is_int(x) and 1 <= x <= 65535 for x in tc_p)):
                errs.append(f"{p}: test_servers.closed_ports must be a list of valid port integers")
            if set(tp) & set(tc_p):
                errs.append(f"{p}: test_servers.ports and closed_ports overlap")
            if (set(tp) | set(tc_p)) & set(prod["ports"]):
                errs.append(f"{p}: test_servers ports overlap production ports (prod.ports)")
            test_servers = {"ports": list(tp), "closed_ports": list(tc_p)}

    cli_in = raw.get("cli") or []
    cli_list: list[dict[str, Any]] = []
    if not isinstance(cli_in, list):
        errs.append(f"{p}: cli must be a list")
    else:
        for i, c in enumerate(cli_in):
            if not isinstance(c, dict) or not isinstance(c.get("name"), str) or not isinstance(c.get("must"), str):
                errs.append(f"{p}: cli[{i}] requires 'name' and 'must' strings")
            else:
                cli_list.append({"name": c["name"], "must": c["must"], "why": c.get("why")})

    ev_root = raw.get("evidence_root") or "/tmp/pk-evidence"
    if not isinstance(ev_root, str) or not ev_root.startswith("/") or ".." in Path(ev_root).parts:
        errs.append(f"{p}: evidence_root must be a normalized absolute path without '..'")
    else:
        for rp_loc in all_repo_locations:
            if _is_same_or_subpath(ev_root, rp_loc):
                errs.append(f"{p}: evidence_root ({ev_root}) cannot reside inside repository/worktree ({rp_loc})")

    rules_in = raw.get("rules") or []
    if not _is_str_list(rules_in):
        errs.append(f"{p}: rules must be a list of strings")
        rules_in = []

    assumes_in = raw.get("assumes") or []
    if not _is_str_list(assumes_in):
        errs.append(f"{p}: assumes must be a list of strings")
        assumes_in = []

    if status == "active":
        if not work_paths:
            errs.append(f"{p}: active profiles must have at least one repository with role: work")
        if strict_v1 and not test_commands:
            errs.append(f"{p}: strict_v1 active profiles require at least one test_commands entry")
        if strict_v1 and not rules_in:
            errs.append(f"{p}: strict_v1 active profiles require at least one rules entry")

    if errs:
        return None, errs

    return {
        "schema_version": sv,
        "name": expect_name,
        "status": status,
        "runtime": runtime,
        "description": desc,
        "role": role,
        "session": session,
        "repos": repos,
        "write_scope": write_scope,
        "read_only_rel": list(read_only_rel),
        "read_only_paths": list(rop_in),
        "assumes": list(assumes_in),
        "test_commands": test_commands,
        "shared_lock": shared_lock,
        "resources": resources_cfg,
        "prod": prod,
        "test_servers": test_servers,
        "cli": cli_list,
        "heavy_exec": heavy_exec,
        "evidence_root": ev_root,
        "container_prefix": raw.get("container_prefix"),
        "budgets": raw.get("budgets") or {},
        "rules": list(rules_in),
    }, []


def validate_pack_profiles_consistency(profiles: dict[str, dict[str, Any]]) -> None:
    """Detect ambiguous equal-specificity write_scope collisions and cross-profile evidence_root leaks."""
    errs: list[str] = []
    all_repo_locs: list[tuple[str, str]] = []
    scope_owners: dict[tuple[str, str], str] = {}
    for pname, prof in sorted(profiles.items()):
        for r in prof["repos"]:
            all_repo_locs.append((pname, r["path"]))
            if r.get("worktree"):
                all_repo_locs.append((pname, r["worktree"]))
        for rname, prefixes in (prof.get("write_scope") or {}).items():
            for pref in prefixes:
                canon_key = (rname, pref.rstrip("/"))
                prev = scope_owners.get(canon_key)
                if prev is not None and prev != pname:
                    errs.append(
                        f"Ambiguous duplicate write_scope '{pref}' on repository '{rname}' shared by profiles '{prev}' and '{pname}'"
                    )
                else:
                    scope_owners[canon_key] = pname
    for pname, prof in sorted(profiles.items()):
        ev = prof["evidence_root"]
        for owner_name, rloc in all_repo_locs:
            if _is_same_or_subpath(ev, rloc):
                errs.append(
                    f"Profile '{pname}' evidence_root ({ev}) resides inside repository/worktree ({rloc}) declared by '{owner_name}'"
                )
    if errs:
        raise SchemaError(errs)


def load_profile(
    name: str,
    profiles_dir: Path,
    *,
    allow_draft: bool = False,
    strict_v1: bool = False,
) -> dict[str, Any]:
    if not isinstance(name, str) or not NAME_RE.match(name):
        raise SchemaError(f"Invalid profile name '{name}' (expected [a-z0-9-]+)")
    path = profiles_dir / f"{name}.yaml"
    raw = load_yaml_file(path, f"Profile '{name}'")
    prof, errs = normalize_and_validate_profile(raw, name, strict_v1=strict_v1)
    if errs or prof is None:
        raise SchemaError(errs)
    if prof["status"] == "draft" and not allow_draft:
        raise SchemaError(f"Profile '{name}' has status: draft — pass --allow-draft to compile it")
    return prof


def load_all_pack_profiles(pack: ProjectPack, *, allow_draft: bool = True) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    if not pack.profiles_dir.is_dir():
        return out
    for p in sorted(pack.profiles_dir.glob("*.yaml")):
        prof = load_profile(p.stem, pack.profiles_dir, allow_draft=allow_draft, strict_v1=pack.strict_v1_profiles)
        out[prof["name"]] = prof
    validate_pack_profiles_consistency(out)
    return out


def _matches_scope_prefix(rel_path: str, prefix: str) -> tuple[bool, int]:
    norm_path = rel_path[2:] if rel_path.startswith("./") else rel_path
    norm_pref = prefix[2:] if prefix.startswith("./") else prefix
    if norm_pref.endswith("/"):
        base = norm_pref.rstrip("/")
        if norm_path == base or norm_path.startswith(base + "/"):
            return True, len(base)
        return False, 0
    if norm_path == norm_pref or norm_path.startswith(norm_pref + "/"):
        return True, len(norm_pref)
    return False, 0


def check_write_scope_access(
    profile: dict[str, Any],
    repo_name: str,
    rel_path: str,
    all_profiles: dict[str, dict[str, Any]] | None = None,
) -> tuple[bool, str]:
    """Determine whether `profile` is permitted to modify `rel_path` inside `repo_name` using longest-prefix precedence."""
    if not rel_path or rel_path.startswith("/") or ".." in rel_path.split("/"):
        return False, f"Invalid repo-relative file path '{rel_path}'"
    norm_rel = rel_path[2:] if rel_path.startswith("./") else rel_path

    repo_entry = next((r for r in profile["repos"] if r["name"] == repo_name), None)
    if repo_entry is None:
        return False, f"Repository '{repo_name}' is not declared in profile '{profile['name']}'"
    if repo_entry["role"] != "work":
        return False, f"Repository '{repo_name}' has role={repo_entry['role']} in profile '{profile['name']}' and cannot be modified"

    for ro_pref in profile.get("read_only_rel") or ():
        matched, _ = _matches_scope_prefix(norm_rel, ro_pref)
        if matched:
            return False, f"Path '{norm_rel}' matches read-only path '{ro_pref}' in profile '{profile['name']}'"

    base_repo_dir = repo_entry.get("worktree") or repo_entry["path"]
    abs_file_lex = os.path.normpath(os.path.join(base_repo_dir, norm_rel))
    abs_file_real = os.path.realpath(abs_file_lex)
    for ro_abs in profile.get("read_only_paths") or ():
        if fnmatch.fnmatch(abs_file_lex, ro_abs) or fnmatch.fnmatch(abs_file_real, ro_abs):
            return False, f"File '{abs_file_lex}' matches read_only_paths pattern '{ro_abs}'"
        if not any(ch in ro_abs for ch in "*?[") and _is_same_or_subpath(abs_file_lex, ro_abs):
            return False, f"File '{abs_file_lex}' is inside read_only_paths directory '{ro_abs}'"

    own_scopes = (profile.get("write_scope") or {}).get(repo_name)
    own_best_len = -1
    if own_scopes is not None:
        for pref in own_scopes:
            ok, plen = _matches_scope_prefix(norm_rel, pref)
            if ok and plen > own_best_len:
                own_best_len = plen
        if own_best_len < 0:
            return (
                False,
                f"File '{repo_name}:{norm_rel}' is outside profile '{profile['name']}' allowed write_scope ({own_scopes})",
            )

    if all_profiles:
        for other_name, other_prof in all_profiles.items():
            if other_name == profile["name"]:
                continue
            other_scopes = (other_prof.get("write_scope") or {}).get(repo_name)
            if not other_scopes:
                continue
            for opref in other_scopes:
                ok, olen = _matches_scope_prefix(norm_rel, opref)
                if ok and (own_best_len < 0 or olen >= own_best_len):
                    return (
                        False,
                        f"File '{repo_name}:{norm_rel}' is owned by sibling profile '{other_name}' via write_scope '{opref}'",
                    )

    return True, "ok"


def parse_lessons_file(path: Path) -> list[dict[str, Any]]:
    data = load_yaml_file(path, "Lessons")
    p = f"Lessons file '{path.name}'"
    if not isinstance(data, dict) or data.get("schema_version") != 1 or not isinstance(data.get("lessons"), list):
        raise SchemaError(f"{p}: requires schema_version: 1 and a 'lessons' list")
    errs: list[str] = []
    seen: set[str] = set()
    for i, l in enumerate(data["lessons"]):
        if not isinstance(l, dict):
            errs.append(f"{p}: lessons[{i}] must be a mapping")
            continue
        lid = l.get("id")
        if not isinstance(lid, str) or not ID_RE.match(lid):
            errs.append(f"{p}: invalid lessons[{i}].id '{lid}' (expected [A-Za-z0-9-]+)")
            continue
        if lid in seen:
            errs.append(f"{p}: duplicate lesson id: {lid}")
        seen.add(lid)
        rule = l.get("rule")
        if not isinstance(rule, str) or not rule.strip() or "\n" in rule or "\t" in rule:
            errs.append(f"{p}: {lid}.rule must be a single-line string without newlines or tabs")
        aud = l.get("audience")
        if not (isinstance(aud, list) and aud and all(a in AUDIENCES for a in aud)):
            errs.append(f"{p}: {lid}.audience must be a non-empty subset of agent, gate, master")
        ap = l.get("applies_to")
        if not (_is_str_list(ap) and ap):
            errs.append(f"{p}: {lid}.applies_to must be a list of profile names or [all]")
    if errs:
        raise SchemaError(errs)
    return list(data["lessons"])


def load_merged_lessons(pack: ProjectPack, custom_lessons_path: Path | None = None) -> list[dict[str, Any]]:
    if custom_lessons_path is not None:
        return parse_lessons_file(custom_lessons_path)
    if pack.lessons_mode == "standalone":
        if pack.lessons_file is None:
            return []
        return parse_lessons_file(pack.lessons_file)
    core = parse_lessons_file(resources.builtin_path("lessons/core.yaml"))
    if pack.lessons_file is None or not pack.lessons_file.is_file():
        return core
    overlay = parse_lessons_file(pack.lessons_file)
    by_id = {l["id"]: l for l in core}
    order = [l["id"] for l in core]
    for l in overlay:
        if l["id"] not in by_id:
            order.append(l["id"])
        by_id[l["id"]] = l
    return [by_id[lid] for lid in order]


def select_lessons(
    lessons: list[dict[str, Any]],
    profile_name: str,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    ok = [l for l in lessons if "all" in l["applies_to"] or profile_name in l["applies_to"]]
    agent = [l for l in ok if "agent" in l["audience"]]
    gate = [l for l in ok if "gate" in l["audience"] and "agent" not in l["audience"]]
    master = [l for l in ok if "master" in l["audience"]]
    return agent, gate, master


def apply_authorized_work_repos(
    profile: dict[str, Any],
    overrides: list[str],
    pack: ProjectPack,
) -> dict[str, Any]:
    """Promote explicitly authorized read_only repos to role=work without fabricating remote push commands."""
    if not overrides:
        return profile
    by_name = {r["name"]: r for r in profile["repos"]}
    allowed_set: set[str] = set()
    for name in overrides:
        repo = by_name.get(name)
        if repo is None:
            raise SchemaError(f"authorized_work_repos: repository '{name}' is not declared in profile '{profile['name']}'")
        if repo["role"] == "forbidden":
            raise SchemaError(f"authorized_work_repos: forbidden repository '{name}' cannot be promoted to role=work")
        for pat in pack.disallowed_work_overrides:
            if fnmatch.fnmatch(name, pat) or name == pat:
                raise SchemaError(f"authorized_work_repos: sibling-session-owned repository '{name}' cannot be promoted to role=work")
        allowed_set.add(name)

    new_repos: list[dict[str, Any]] = []
    for r in profile["repos"]:
        if r["name"] in allowed_set and r["role"] == "read_only":
            new_repos.append({
                **r,
                "role": "work",
            })
        else:
            new_repos.append(dict(r))
    return {**profile, "repos": new_repos}
