"""통합 Project Pack · Profile(v1/v2) · Lessons 스키마 및 소유권(repos + write_scope) 판정기.

지원 토폴로지:
1. 멀티 레포 소유권: 프로필마다 repos[].role (work | read_only | forbidden) + authorized_work_repos 일시 승격
2. 공유 레포 내 경로 소유권: write_scope.<repo_name> 접두사 목록 (더 긴 경로 longest-prefix 우선)
3. 멀티 세션 바인딩: session.{agent_id, workspace_id} 및 role(supervisor | lead | worker | master | audit)
4. 공개 저장소 보호: repos[].visibility == 'public' 선언 시 내부 경로·IP·비밀 유출 가드 활성화
5. 워커 라우팅 정책: 기본값 None(비움). 프로젝트 팩이 routing_policy를 선언한 경우에만 어댑터로 전달
"""
from __future__ import annotations

import fnmatch
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent
CORE_LESSONS_PATH = ROOT / "lessons" / "core.yaml"
DEFAULT_PACK_PATH = ROOT / "packs" / "default" / "pack.yaml"

NAME_RE = re.compile(r"^[a-z0-9-]+$")
ID_RE = re.compile(r"^[A-Za-z0-9-]+$")
RUNTIMES = ("claude", "codex", "antigravity", "agnostic")
REPO_ROLES = ("work", "read_only", "forbidden")
VISIBILITIES = ("private", "private-local", "public")
HEAVY_EXECS = ("host", "cpu-server", "gpu")
AUDIENCES = ("agent", "gate", "master")
SESSION_ROLES = ("supervisor", "lead", "worker", "master", "audit")


class SchemaError(ValueError):
    """팩·프로필·교훈 스키마 검증 오류."""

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
    return isinstance(x, (int, float)) and not isinstance(x, bool)


def _is_str_list(x: Any) -> bool:
    return isinstance(x, list) and all(isinstance(i, str) for i in x)


def load_yaml_file(path: Path, label: str) -> Any:
    if not path.is_file():
        raise SchemaError(f"{label} 파일이 없습니다: {path}")
    try:
        return yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise SchemaError(f"{label} YAML 문법 오류({path}): {exc}") from exc
    except UnicodeDecodeError as exc:
        raise SchemaError(f"{label} 파일이 UTF-8이 아닙니다({path}): {exc}") from exc


def _resolve_rel(base_dir: Path, raw: str | None, default_rel: str | None = None) -> Path | None:
    if raw is None:
        return (base_dir / default_rel).resolve() if default_rel else None
    p = Path(raw)
    return p.resolve() if p.is_absolute() else (base_dir / p).resolve()


def load_pack(pack_path_or_dir: str | Path | None = None) -> ProjectPack:
    if pack_path_or_dir is None:
        pack_file = DEFAULT_PACK_PATH
    else:
        cand = Path(pack_path_or_dir)
        pack_file = (cand / "pack.yaml") if cand.is_dir() else cand
    raw = load_yaml_file(pack_file, "프로젝트 팩")
    if not isinstance(raw, dict) or raw.get("schema_version") != 1 or isinstance(raw.get("schema_version"), bool):
        raise SchemaError(f"프로젝트 팩({pack_file})에는 schema_version: 1 매핑이 필요합니다")
    name = raw.get("name")
    if not isinstance(name, str) or not NAME_RE.match(name):
        raise SchemaError(f"프로젝트 팩 name '{name}' 형식이 잘못됐습니다([a-z0-9-]+)")
    base_dir = pack_file.resolve().parent
    profiles_dir = _resolve_rel(base_dir, raw.get("profiles_dir"), "profiles")
    assert profiles_dir is not None
    lessons_file = _resolve_rel(base_dir, raw.get("lessons_file"), None)
    lessons_mode = raw.get("lessons_mode", "overlay")
    if lessons_mode not in ("overlay", "standalone"):
        raise SchemaError(f"lessons_mode는 overlay 또는 standalone이어야 합니다(받은 값: {lessons_mode!r})")

    req_lessons = raw.get("required_lessons") or []
    if not _is_str_list(req_lessons):
        raise SchemaError("required_lessons는 문자열 목록이어야 합니다")
    disallowed = raw.get("disallowed_work_overrides") or []
    if not _is_str_list(disallowed):
        raise SchemaError("disallowed_work_overrides는 문자열 목록이어야 합니다")

    rp_raw = raw.get("routing_policy")
    rp: RoutingPolicy | None = None
    if rp_raw is not None:
        if not isinstance(rp_raw, dict):
            raise SchemaError("routing_policy는 매핑 또는 null이어야 합니다")
        rp = RoutingPolicy(
            usage_check_cmd=rp_raw.get("usage_check_cmd"),
            forbidden_patterns=tuple(rp_raw.get("forbidden_patterns") or ()),
            allowed_pools=tuple(rp_raw.get("allowed_pools") or ()),
            min_pool_share=dict(rp_raw.get("min_pool_share") or {}),
            guidance=rp_raw.get("guidance"),
        )

    sw_raw = raw.get("standing_worker")
    sw: StandingWorkerConfig | None = None
    if sw_raw is not None:
        if not isinstance(sw_raw, dict) or not isinstance(sw_raw.get("control_script"), str):
            raise SchemaError("standing_worker에는 control_script 문자열이 필요합니다")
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
    """v1 및 경량 v2 프로필을 모두 검증해 단일 정규화 dict로 만든다."""
    p = f"프로필 {expect_name}"
    if not isinstance(raw, dict):
        return None, [f"{p}: 최상위가 매핑이 아닙니다"]
    errs: list[str] = []

    unknown = sorted(set(raw) - KNOWN_PROFILE_KEYS)
    if unknown:
        errs.append(f"{p}: 모르는 칸이 있습니다: {', '.join(unknown)}")

    sv = raw.get("schema_version")
    if sv not in (1, 2) or isinstance(sv, bool):
        errs.append(f"{p}: schema_version은 1 또는 2여야 합니다(받은 값: {sv!r})")
    if raw.get("name") != expect_name:
        errs.append(f"{p}: name '{raw.get('name')}'이(가) 파일 이름 '{expect_name}'과 다릅니다")

    status = raw.get("status")
    if status not in ("active", "draft"):
        errs.append(f"{p}: status는 active 또는 draft여야 합니다(받은 값: {status!r})")
    runtime = raw.get("runtime", "agnostic" if sv == 2 else None)
    if runtime not in RUNTIMES:
        errs.append(f"{p}: runtime은 {'·'.join(RUNTIMES)} 중 하나여야 합니다(받은 값: {runtime!r})")

    desc = raw.get("description") if raw.get("description") is not None else raw.get("owns")
    if not isinstance(desc, str) or not desc.strip():
        errs.append(f"{p}: description(또는 owns) 비어 있지 않은 문자열이 필요합니다")
        desc = ""

    role = raw.get("role")
    if role is not None and role not in SESSION_ROLES:
        errs.append(f"{p}: role은 {'·'.join(SESSION_ROLES)} 중 하나여야 합니다(받은 값: {role!r})")

    session = raw.get("session") or {}
    if not isinstance(session, dict):
        errs.append(f"{p}: session은 매핑이어야 합니다")
        session = {}

    if strict_v1:
        for req_k in ("read_only_paths", "test_commands", "shared_lock", "resources", "prod", "cli", "heavy_exec", "rules"):
            if req_k not in raw:
                errs.append(f"{p}: strict_v1 모드에서 필수 칸 {req_k}가 없습니다")

    heavy_exec = raw.get("heavy_exec", "host")
    if heavy_exec not in HEAVY_EXECS:
        errs.append(f"{p}: heavy_exec는 host·cpu-server·gpu 중 하나여야 합니다")

    repos_in = raw.get("repos")
    repos: list[dict[str, Any]] = []
    work_paths: list[str] = []
    repo_names: set[str] = set()
    repo_paths: set[str] = set()
    if not isinstance(repos_in, list) or not repos_in:
        errs.append(f"{p}: repos는 1개 이상의 목록이어야 합니다")
    else:
        for i, r in enumerate(repos_in):
            if not isinstance(r, dict):
                errs.append(f"{p}: repos[{i}]이 매핑이 아닙니다")
                continue
            unk_r = sorted(set(r) - KNOWN_REPO_KEYS)
            if unk_r:
                errs.append(f"{p}: repos[{i}] 모르는 칸: {', '.join(unk_r)}")
            rname, rpath, rrole = r.get("name"), r.get("path"), r.get("role")
            if not isinstance(rname, str) or not rname.strip():
                errs.append(f"{p}: repos[{i}].name이 비었습니다")
            elif rname in repo_names:
                errs.append(f"{p}: 저장소 이름 중복: {rname}")
            else:
                repo_names.add(rname)
            if not isinstance(rpath, str) or not rpath.startswith("/"):
                errs.append(f"{p}: repos[{i}].path는 절대 경로여야 합니다({rpath!r})")
            elif rpath in repo_paths:
                errs.append(f"{p}: 저장소 경로 중복: {rpath}")
            else:
                repo_paths.add(rpath)
            if rrole not in REPO_ROLES:
                errs.append(f"{p}: repos[{i}].role은 work·read_only·forbidden 중 하나여야 합니다({rrole!r})")
            elif rrole == "work" and isinstance(rpath, str):
                work_paths.append(rpath)
            vis = r.get("visibility", "private")
            if vis not in VISIBILITIES:
                errs.append(f"{p}: repos[{i}].visibility 값이 잘못됐습니다({vis!r})")
            for opt_k in ("branch", "push", "worktree", "notes"):
                if r.get(opt_k) is not None and (not isinstance(r[opt_k], str) or not r[opt_k].strip()):
                    errs.append(f"{p}: repos[{i}].{opt_k}는 비어 있지 않은 문자열이어야 합니다")
            repos.append({
                "name": rname,
                "path": rpath,
                "role": rrole,
                "branch": r.get("branch"),
                "push": r.get("push"),
                "worktree": r.get("worktree"),
                "visibility": vis,
                "notes": r.get("notes"),
            })

    ws_in = raw.get("write_scope") or {}
    write_scope: dict[str, list[str]] = {}
    if not isinstance(ws_in, dict):
        errs.append(f"{p}: write_scope는 {{<저장소명>: [<상대경로>...]}} 매핑이어야 합니다")
    else:
        for rname, prefixes in ws_in.items():
            if not isinstance(rname, str) or not _is_str_list(prefixes) or not prefixes:
                errs.append(f"{p}: write_scope.{rname}는 비어 있지 않은 문자열 목록이어야 합니다")
                continue
            cleaned_p: list[str] = []
            for pref in prefixes:
                sp = pref.strip().lstrip("./")
                if not sp or sp.startswith("/") or ".." in sp.split("/"):
                    errs.append(f"{p}: write_scope.{rname} 경로 '{pref}'는 .. 없는 저장소 내 상대 경로여야 합니다")
                else:
                    cleaned_p.append(sp)
            write_scope[rname] = cleaned_p

    rop_in = raw.get("read_only_paths") or []
    read_only_rel = raw.get("read_only") or []
    if not _is_str_list(rop_in):
        errs.append(f"{p}: read_only_paths는 문자열 목록이어야 합니다")
        rop_in = []
    if not _is_str_list(read_only_rel):
        errs.append(f"{p}: read_only는 문자열 목록이어야 합니다")
        read_only_rel = []
    for pat in rop_in:
        if not pat.startswith("/"):
            errs.append(f"{p}: read_only_paths는 절대 경로여야 합니다({pat})")
        for wp in work_paths:
            if fnmatch.fnmatch(wp, pat) or wp.startswith(pat.rstrip("/") + "/"):
                errs.append(f"{p}: 작업 저장소({wp})가 읽기 전용 경로({pat}) 안에 있습니다")

    tc_in = raw.get("test_commands") or []
    test_commands: list[dict[str, Any]] = []
    if not isinstance(tc_in, list):
        errs.append(f"{p}: test_commands는 목록이어야 합니다")
    else:
        seen_tc: set[str] = set()
        for i, tc in enumerate(tc_in):
            if not isinstance(tc, dict) or not isinstance(tc.get("name"), str) or not isinstance(tc.get("cmd"), str):
                errs.append(f"{p}: test_commands[{i}]에는 name·cmd 문자열이 필요합니다")
                continue
            if tc["name"] in seen_tc:
                errs.append(f"{p}: test_commands 이름 중복: {tc['name']}")
            seen_tc.add(tc["name"])
            test_commands.append({"name": tc["name"], "cmd": tc["cmd"], "notes": tc.get("notes")})

    sl_in = raw.get("shared_lock")
    shared_lock = {"path": None, "heavy_ops": [], "rules": []}
    if sl_in is not None:
        if not isinstance(sl_in, dict):
            errs.append(f"{p}: shared_lock은 매핑이어야 합니다")
        else:
            lp = sl_in.get("path")
            if lp is not None and (not isinstance(lp, str) or not lp.startswith("/")):
                errs.append(f"{p}: shared_lock.path는 절대 경로 또는 null이어야 합니다")
            hops = sl_in.get("heavy_ops") or []
            srules = sl_in.get("rules") or []
            if not _is_str_list(hops) or not _is_str_list(srules):
                errs.append(f"{p}: shared_lock.heavy_ops와 rules는 문자열 목록이어야 합니다")
            if lp is None and hops:
                errs.append(f"{p}: heavy_ops가 있는데 shared_lock.path가 null입니다")
            shared_lock = {"path": lp, "heavy_ops": list(hops), "rules": list(srules)}

    res_in = raw.get("resources")
    resources = {"mem_available_min_gib": None, "io_full_avg10_max_pct": None, "wait_retry_min": None, "wait_max_min": None}
    if res_in is not None:
        if not isinstance(res_in, dict):
            errs.append(f"{p}: resources는 매핑이어야 합니다")
        else:
            for k, v in res_in.items():
                if k not in resources:
                    errs.append(f"{p}: resources 모르는 칸: {k}")
                elif v is not None and (not _is_num(v) or v < 0):
                    errs.append(f"{p}: resources.{k}는 0 이상 숫자 또는 null이어야 합니다")
                else:
                    resources[k] = v

    prod_in = raw.get("prod")
    prod = {"ports": [], "paths": [], "forbid": []}
    if prod_in is not None:
        if not isinstance(prod_in, dict):
            errs.append(f"{p}: prod는 매핑이어야 합니다")
        else:
            pports = prod_in.get("ports") or []
            ppaths = prod_in.get("paths") or []
            pforbid = prod_in.get("forbid") or []
            if not (isinstance(pports, list) and all(_is_int(x) and 1 <= x <= 65535 for x in pports)):
                errs.append(f"{p}: prod.ports는 1~65535 정수 목록이어야 합니다")
            if not _is_str_list(ppaths) or not _is_str_list(pforbid):
                errs.append(f"{p}: prod.paths·forbid는 문자열 목록이어야 합니다")
            prod = {"ports": list(pports), "paths": list(ppaths), "forbid": list(pforbid)}

    ts_in = raw.get("test_servers")
    test_servers = None
    if ts_in is not None:
        if not isinstance(ts_in, dict):
            errs.append(f"{p}: test_servers는 매핑이어야 합니다")
        else:
            tp = ts_in.get("ports") or []
            tc_p = ts_in.get("closed_ports") or []
            if not (isinstance(tp, list) and all(_is_int(x) and 1 <= x <= 65535 for x in tp)):
                errs.append(f"{p}: test_servers.ports는 정수 목록이어야 합니다")
            if not (isinstance(tc_p, list) and all(_is_int(x) and 1 <= x <= 65535 for x in tc_p)):
                errs.append(f"{p}: test_servers.closed_ports는 정수 목록이어야 합니다")
            if set(tp) & set(tc_p):
                errs.append(f"{p}: test_servers.ports와 closed_ports가 겹칩니다")
            if (set(tp) | set(tc_p)) & set(prod["ports"]):
                errs.append(f"{p}: test_servers 포트가 운영 포트(prod.ports)와 겹칩니다")
            test_servers = {"ports": list(tp), "closed_ports": list(tc_p)}

    cli_in = raw.get("cli") or []
    cli_list: list[dict[str, Any]] = []
    if not isinstance(cli_in, list):
        errs.append(f"{p}: cli는 목록이어야 합니다")
    else:
        for i, c in enumerate(cli_in):
            if not isinstance(c, dict) or not isinstance(c.get("name"), str) or not isinstance(c.get("must"), str):
                errs.append(f"{p}: cli[{i}]에 name·must가 필요합니다")
            else:
                cli_list.append({"name": c["name"], "must": c["must"], "why": c.get("why")})

    ev_root = raw.get("evidence_root") or "/tmp/pk-evidence"
    if not isinstance(ev_root, str) or not ev_root.startswith("/"):
        errs.append(f"{p}: evidence_root는 절대 경로여야 합니다")
    else:
        for wp in work_paths:
            if ev_root == wp or ev_root.startswith(wp.rstrip("/") + "/"):
                errs.append(f"{p}: evidence_root({ev_root})가 작업 저장소({wp}) 안에 있습니다")

    rules_in = raw.get("rules") or []
    if not _is_str_list(rules_in):
        errs.append(f"{p}: rules는 문자열 목록이어야 합니다")
        rules_in = []

    assumes_in = raw.get("assumes") or []
    if not _is_str_list(assumes_in):
        errs.append(f"{p}: assumes는 문자열 목록이어야 합니다")
        assumes_in = []

    if status == "active":
        if not work_paths:
            errs.append(f"{p}: status가 active이면 role: work 저장소가 1개 이상 있어야 합니다")
        if strict_v1 and not test_commands:
            errs.append(f"{p}: strict_v1 active 프로필에는 test_commands가 1개 이상 있어야 합니다")
        if strict_v1 and not rules_in:
            errs.append(f"{p}: strict_v1 active 프로필에는 rules가 1개 이상 있어야 합니다")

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
        "resources": resources,
        "prod": prod,
        "test_servers": test_servers,
        "cli": cli_list,
        "heavy_exec": heavy_exec,
        "evidence_root": ev_root,
        "container_prefix": raw.get("container_prefix"),
        "budgets": raw.get("budgets") or {},
        "rules": list(rules_in),
    }, []


def load_profile(
    name: str,
    profiles_dir: Path,
    *,
    allow_draft: bool = False,
    strict_v1: bool = False,
) -> dict[str, Any]:
    if not isinstance(name, str) or not NAME_RE.match(name):
        raise SchemaError(f"프로필 이름 '{name}' 형식이 잘못됐습니다([a-z0-9-]+)")
    path = profiles_dir / f"{name}.yaml"
    raw = load_yaml_file(path, f"프로필 {name}")
    prof, errs = normalize_and_validate_profile(raw, name, strict_v1=strict_v1)
    if errs or prof is None:
        raise SchemaError(errs)
    if prof["status"] == "draft" and not allow_draft:
        raise SchemaError(f"프로필 {name}은 초안(status: draft)입니다 — --allow-draft로만 사용할 수 있습니다")
    return prof


def load_all_pack_profiles(pack: ProjectPack, *, allow_draft: bool = True) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    if not pack.profiles_dir.is_dir():
        return out
    for p in sorted(pack.profiles_dir.glob("*.yaml")):
        prof = load_profile(p.stem, pack.profiles_dir, allow_draft=allow_draft, strict_v1=pack.strict_v1_profiles)
        out[prof["name"]] = prof
    return out


def _matches_scope_prefix(rel_path: str, prefix: str) -> tuple[bool, int]:
    norm_path = rel_path.strip().lstrip("./")
    norm_pref = prefix.strip().lstrip("./")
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
    """프로필이 repo_name 내 rel_path를 수정할 권한이 있는지 판정한다 (더 긴 하위 경로 longest-prefix 우선)."""
    norm_rel = rel_path.strip().lstrip("./")
    for ro_pref in profile.get("read_only_rel") or ():
        matched, _ = _matches_scope_prefix(norm_rel, ro_pref)
        if matched:
            return False, f"프로필 '{profile['name']}'의 읽기 전용 경로('{ro_pref}')입니다: {norm_rel}"

    repo_entry = next((r for r in profile["repos"] if r["name"] == repo_name), None)
    if repo_entry is None:
        return False, f"프로필 '{profile['name']}'에 선언되지 않은 저장소입니다: {repo_name}"
    if repo_entry["role"] != "work":
        return False, f"저장소 '{repo_name}'은 프로필 '{profile['name']}'에서 role={repo_entry['role']}이므로 수정할 수 없습니다"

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
                f"파일 '{repo_name}:{norm_rel}'이 프로필 '{profile['name']}'의 허용 write_scope({own_scopes}) 밖입니다",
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
                if ok and (own_best_len < 0 or olen > own_best_len):
                    return (
                        False,
                        f"파일 '{repo_name}:{norm_rel}'은 다른 역할('{other_name}')이 더 구체적인 write_scope('{opref}')로 소유합니다",
                    )

    return True, "ok"


def parse_lessons_file(path: Path) -> list[dict[str, Any]]:
    data = load_yaml_file(path, "교훈")
    p = f"교훈 파일 {path.name}"
    if not isinstance(data, dict) or data.get("schema_version") != 1 or not isinstance(data.get("lessons"), list):
        raise SchemaError(f"{p}: schema_version: 1과 lessons 목록이 필요합니다")
    errs: list[str] = []
    seen: set[str] = set()
    for i, l in enumerate(data["lessons"]):
        if not isinstance(l, dict):
            errs.append(f"{p}: lessons[{i}]이 매핑이 아닙니다")
            continue
        lid = l.get("id")
        if not isinstance(lid, str) or not ID_RE.match(lid):
            errs.append(f"{p}: lessons[{i}].id '{lid}' 형식이 잘못됐습니다([A-Za-z0-9-]+)")
            continue
        if lid in seen:
            errs.append(f"{p}: 교훈 id 중복: {lid}")
        seen.add(lid)
        rule = l.get("rule")
        if not isinstance(rule, str) or not rule.strip() or "\n" in rule or "\t" in rule:
            errs.append(f"{p}: {lid}.rule은 줄바꿈·탭 없는 단일 행 문자열이어야 합니다")
        aud = l.get("audience")
        if not (isinstance(aud, list) and aud and all(a in AUDIENCES for a in aud)):
            errs.append(f"{p}: {lid}.audience는 agent·gate·master 중 1개 이상이어야 합니다")
        ap = l.get("applies_to")
        if not (_is_str_list(ap) and ap):
            errs.append(f"{p}: {lid}.applies_to는 프로필 목록 또는 [all]이어야 합니다")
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
    core = parse_lessons_file(CORE_LESSONS_PATH)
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
    if not overrides:
        return profile
    by_name = {r["name"]: r for r in profile["repos"]}
    allowed_set: set[str] = set()
    for name in overrides:
        repo = by_name.get(name)
        if repo is None:
            raise SchemaError(f"authorized_work_repos: 프로필 '{profile['name']}'에 '{name}' 저장소가 없습니다")
        if repo["role"] == "forbidden":
            raise SchemaError(f"authorized_work_repos: 접근 금지(forbidden) 저장소 '{name}'은 작업 저장소로 승격할 수 없습니다")
        for pat in pack.disallowed_work_overrides:
            if fnmatch.fnmatch(name, pat) or name == pat:
                raise SchemaError(f"authorized_work_repos: 타 세션 소유 저장소 '{name}'은 작업 저장소로 승격할 수 없습니다")
        allowed_set.add(name)

    new_repos: list[dict[str, Any]] = []
    for r in profile["repos"]:
        if r["name"] in allowed_set and r["role"] == "read_only":
            branch = r.get("branch") or "main"
            new_repos.append({
                **r,
                "role": "work",
                "branch": branch,
                "push": r.get("push") or f"git push origin {branch}",
            })
        else:
            new_repos.append(dict(r))
    return {**profile, "repos": new_repos}
