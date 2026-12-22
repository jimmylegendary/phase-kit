"""Empirical post-execution audit and integrity guards.

Separates worker-reported claims from independently observed git state and acceptance decisions.

6-Point Empirical Audit:
1. receipt_contract        — Canonical symlink-safe external receipt path, fresh write (no stale reuse), strict field types, and unique req_map (1)..(N)
2. readonly_repo_integrity — read_only and forbidden repositories retain identical HEAD, porcelain status, and dirty-file SHA-256 content fingerprints
3. repo_dirty_guard        — Work repositories are reachable git checkouts with zero uncommitted edits or untracked files (--untracked-files=all -z)
4. write_scope_guard       — Every path touched across every commit in before.head..after.head (including both sides of renames and initial commits) complies with write_scope and read_only_paths
5. public_visibility_guard — visibility: public repositories contain zero Linux/macOS host home paths, private/CGNAT IPs, or secret tokens across commit blobs, commit messages, and symlinks
6. commit_existence_guard  — Every claimed commit SHA is a valid hex OID created strictly after before.head and reachable from after.head in an owned work repository
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from phase_kit import policy as policy_mod
from phase_kit import schema

REQUIRED_RECEIPT_FIELDS = (
    "round", "profile", "unit_id", "verdict", "files", "commits",
    "req_map", "commands", "evidence", "blockers", "summary", "guide_delta",
)

SECRET_PATTERNS = (
    re.compile("gh" + "[opsu]_" + "[A-Za-z0-9]{20,}"),
    re.compile("sk" + "-" + "[A-Za-z0-9]{20,}"),
    re.compile("AK" + "IA" + "[0-9A-Z]{16}"),
    re.compile("BEGIN " + "[A-Z ]*" + "PRIVATE " + "KEY"),
)
CGNAT_IP_RE = re.compile(r"\b100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d{1,3}\.\d{1,3}\b")
PRIVATE_IP_RE = re.compile(
    r"\b(?:10\.\d{1,3}\.\d{1,3}\.\d{1,3}|192\.168\.\d{1,3}\.\d{1,3}|172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3}|100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d{1,3}\.\d{1,3})\b"
)
HOST_HOME_RE = re.compile(r"/(?:home|Users)/[A-Za-z0-9_.-]+")
HEX_SHA_RE = re.compile(r"^[0-9a-fA-F]{7,40}$")
SKIP_XFAIL_EVIDENCE_RE = re.compile(r"\b([1-9]\d*)\s+(?:skipped|xfailed|xpassed)\b", re.IGNORECASE)


def normalize_req_map(raw_rm: Any) -> tuple[list[dict[str, Any]] | None, list[str]]:
    """Normalize either list-form or keyed-dict-form req_map into a canonical list and report duplicate/structural errors."""
    if not isinstance(raw_rm, (list, dict)):
        return None, ["req_map must be a list or mapping"]
    errors: list[str] = []
    out: list[dict[str, Any]] = []
    seen_keys: set[str] = set()
    raw_entries: list[tuple[str, Any]] = (
        [(str(item.get("item", "")), item) for item in raw_rm if isinstance(item, dict)]
        if isinstance(raw_rm, list)
        else [(str(k), v) for k, v in raw_rm.items()]
    )
    if isinstance(raw_rm, list) and any(not isinstance(item, dict) for item in raw_rm):
        errors.append("Every entry in req_map list must be an object")
    if isinstance(raw_rm, dict) and any(not isinstance(v, dict) for v in raw_rm.values()):
        errors.append("Every value in req_map mapping must be an object")

    for key_hint, entry in raw_entries:
        if not isinstance(entry, dict):
            continue
        m = re.search(r"\((\d+)\)", key_hint) or re.search(r"\((\d+)\)", str(entry.get("item", "")))
        norm_item = f"({m.group(1)})" if m else (key_hint.strip() or str(entry.get("item", "")).strip())
        if not norm_item:
            errors.append("req_map entry is missing an acceptance item identifier")
            continue
        if norm_item in seen_keys:
            errors.append(f"Duplicate acceptance item '{norm_item}' in req_map")
            continue
        seen_keys.add(norm_item)
        out.append({**entry, "item": norm_item})
    return out, errors


def scan_text_for_public_leaks(
    text: str,
    leak_cfg: schema.PublicLeakGuardConfig,
    *,
    allowed_dummy_homes: set[str] | None = None,
) -> list[str]:
    """Scan text against shared public hygiene rules (Linux/macOS home paths, private/CGNAT IPs, secrets, custom tokens)."""
    reasons: list[str] = []
    if leak_cfg.forbid_host_home:
        for m in HOST_HOME_RE.finditer(text):
            if allowed_dummy_homes and m.group(0) in allowed_dummy_homes:
                continue
            reasons.append(f"Host home path leaked ('{m.group(0)}')")
            break
    if leak_cfg.forbid_private_ips and PRIVATE_IP_RE.search(text):
        reasons.append("Private/internal IP leaked")
    for pat in SECRET_PATTERNS:
        if pat.search(text):
            reasons.append("Secret token pattern leaked")
            break
    for sub in leak_cfg.extra_forbidden_substrings:
        if sub and sub in text:
            reasons.append(f"Forbidden substring ('{sub}') leaked")
    return reasons


@dataclass(frozen=True)
class RepoState:
    name: str
    path: str
    real_path: str
    role: str
    visibility: str
    state: str  # "clean" | "dirty" | "unborn" | "missing" | "not_git" | "git_error"
    exists: bool
    is_git: bool
    head: str | None
    porcelain: tuple[str, ...]
    dirty_fingerprints: tuple[tuple[str, str], ...] = ()
    error_detail: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "path": self.path,
            "real_path": self.real_path,
            "role": self.role,
            "visibility": self.visibility,
            "state": self.state,
            "exists": self.exists,
            "is_git": self.is_git,
            "head": self.head,
            "porcelain": list(self.porcelain),
            "dirty_fingerprints": [list(x) for x in self.dirty_fingerprints],
            "error_detail": self.error_detail,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> RepoState:
        return cls(
            name=str(raw["name"]),
            path=str(raw["path"]),
            real_path=str(raw.get("real_path") or raw["path"]),
            role=str(raw["role"]),
            visibility=str(raw.get("visibility", "private")),
            state=str(raw.get("state", "clean")),
            exists=bool(raw["exists"]),
            is_git=bool(raw["is_git"]),
            head=raw.get("head"),
            porcelain=tuple(raw.get("porcelain") or ()),
            dirty_fingerprints=tuple((str(a), str(b)) for a, b in (raw.get("dirty_fingerprints") or ())),
            error_detail=str(raw.get("error_detail") or ""),
        )


@dataclass(frozen=True)
class UnitBaseline:
    round_name: str
    profile_name: str
    unit_id: str
    attempt_id: str
    started_at_ns: int
    receipt_path: str
    preexisting_receipt_sha256: str | None
    repos: dict[str, RepoState]

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": "phase-kit-unit-baseline/v1",
            "round_name": self.round_name,
            "profile_name": self.profile_name,
            "unit_id": self.unit_id,
            "attempt_id": self.attempt_id,
            "started_at_ns": self.started_at_ns,
            "receipt_path": self.receipt_path,
            "preexisting_receipt_sha256": self.preexisting_receipt_sha256,
            "repos": {k: v.to_dict() for k, v in self.repos.items()},
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> UnitBaseline:
        if not isinstance(raw, dict) or raw.get("schema") != "phase-kit-unit-baseline/v1":
            raise ValueError("Invalid unit baseline JSON (expected schema phase-kit-unit-baseline/v1)")
        return cls(
            round_name=str(raw["round_name"]),
            profile_name=str(raw["profile_name"]),
            unit_id=str(raw["unit_id"]),
            attempt_id=str(raw["attempt_id"]),
            started_at_ns=int(raw["started_at_ns"]),
            receipt_path=str(raw["receipt_path"]),
            preexisting_receipt_sha256=raw.get("preexisting_receipt_sha256"),
            repos={k: RepoState.from_dict(v) for k, v in (raw.get("repos") or {}).items()},
        )


@dataclass(frozen=True)
class GuardViolation:
    code: str
    message: str
    where: str = ""

    def to_dict(self) -> dict[str, str]:
        return {"code": self.code, "message": self.message, "where": self.where}


@dataclass
class AuditReport:
    unit_id: str
    passed: bool
    violations: list[GuardViolation] = field(default_factory=list)
    receipt: dict[str, Any] | None = None
    verified_commits: list[str] = field(default_factory=list)
    changed_files_by_repo: dict[str, list[str]] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": "phase-kit-audit-report/v1",
            "unit_id": self.unit_id,
            "passed": self.passed,
            "violations": [v.to_dict() for v in self.violations],
            "verified_commits": self.verified_commits,
            "changed_files_by_repo": self.changed_files_by_repo,
        }


def _git_text(repo_path: str, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", repo_path, "--no-optional-locks", *args],
        capture_output=True,
        text=True,
        timeout=30,
    )


def _git_bytes(repo_path: str, *args: str) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        ["git", "-C", repo_path, "--no-optional-locks", *args],
        capture_output=True,
        timeout=30,
    )


def effective_repo_path(repo_entry: dict[str, Any]) -> str:
    """Return configured worktree path when declared (never silently falling back to base path if missing)."""
    wt = repo_entry.get("worktree")
    if wt:
        return wt
    return repo_entry["path"]


def _parse_porcelain_z(raw: bytes) -> tuple[list[tuple[str, str]], list[str]]:
    """Parse `git status --porcelain=v1 -z --untracked-files=all` into ([(xy, path), ...], all_paths)."""
    entries: list[tuple[str, str]] = []
    paths: list[str] = []
    tokens = raw.split(b"\x00")
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if not tok:
            i += 1
            continue
        if len(tok) < 4:
            i += 1
            continue
        xy = tok[:2].decode("ascii", errors="replace")
        p1 = tok[3:].decode("utf-8", errors="surrogateescape")
        entries.append((xy, p1))
        paths.append(p1)
        if ("R" in xy or "C" in xy) and (i + 1) < len(tokens) and tokens[i + 1]:
            p2 = tokens[i + 1].decode("utf-8", errors="surrogateescape")
            entries.append((xy + "<-", p2))
            paths.append(p2)
            i += 2
            continue
        i += 1
    return entries, paths


def _fingerprint_file(repo_root: str, rel_path: str) -> str:
    fp = Path(repo_root) / rel_path
    if fp.is_symlink():
        return "symlink:" + hashlib.sha256(os.readlink(fp).encode("utf-8", errors="surrogateescape")).hexdigest()
    if not fp.exists():
        return "deleted"
    if fp.is_dir():
        return "dir"
    try:
        return "sha256:" + hashlib.sha256(fp.read_bytes()).hexdigest()
    except OSError as exc:
        return f"io_error:{exc.errno}"


def take_repo_snapshots(profile: dict[str, Any]) -> dict[str, RepoState]:
    snaps: dict[str, RepoState] = {}
    for r in profile["repos"]:
        rpath = effective_repo_path(r)
        p = Path(rpath)
        real_p = os.path.realpath(rpath)
        if not p.exists():
            snaps[r["name"]] = RepoState(
                name=r["name"], path=rpath, real_path=real_p, role=r["role"],
                visibility=r.get("visibility", "private"), state="missing",
                exists=False, is_git=False, head=None, porcelain=(),
                error_detail=f"Repository path does not exist: {rpath}",
            )
            continue
        cp_gd = _git_text(rpath, "rev-parse", "--is-inside-work-tree")
        if cp_gd.returncode != 0 or cp_gd.stdout.strip() != "true":
            snaps[r["name"]] = RepoState(
                name=r["name"], path=rpath, real_path=real_p, role=r["role"],
                visibility=r.get("visibility", "private"), state="not_git",
                exists=True, is_git=False, head=None, porcelain=(),
                error_detail=(cp_gd.stderr or "Not a git working tree").strip(),
            )
            continue
        cp_h = _git_text(rpath, "rev-parse", "--verify", "-q", "HEAD")
        head = cp_h.stdout.strip() if cp_h.returncode == 0 and cp_h.stdout.strip() else None
        cp_s = _git_bytes(rpath, "status", "--porcelain=v1", "-z", "--untracked-files=all")
        if cp_s.returncode != 0:
            snaps[r["name"]] = RepoState(
                name=r["name"], path=rpath, real_path=real_p, role=r["role"],
                visibility=r.get("visibility", "private"), state="git_error",
                exists=True, is_git=True, head=head, porcelain=(),
                error_detail=cp_s.stderr.decode("utf-8", errors="replace").strip() or "git status failed",
            )
            continue
        parsed_entries, dirty_paths = _parse_porcelain_z(cp_s.stdout)
        porcelain = tuple(f"{xy} {rel}" for xy, rel in parsed_entries)
        fps = tuple(sorted((rel, _fingerprint_file(rpath, rel)) for rel in set(dirty_paths)))
        if head is None and not porcelain:
            state = "unborn"
        elif porcelain:
            state = "dirty"
        else:
            state = "clean"
        snaps[r["name"]] = RepoState(
            name=r["name"],
            path=rpath,
            real_path=real_p,
            role=r["role"],
            visibility=r.get("visibility", "private"),
            state=state,
            exists=True,
            is_git=True,
            head=head,
            porcelain=porcelain,
            dirty_fingerprints=fps,
        )
    return snaps


def _file_sha256_if_exists(path: Path) -> str | None:
    if not path.exists() or path.is_dir():
        return None
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return "unreadable"


def capture_unit_baseline(
    *,
    round_name: str,
    profile: dict[str, Any],
    unit_id: str,
    receipt_path: str | Path,
    attempt_id: str | None = None,
    all_profiles: dict[str, dict[str, Any]] | None = None,
) -> UnitBaseline:
    rp = validate_receipt_path_outside_repos(receipt_path, profile, all_profiles=all_profiles)
    now_ns = time.time_ns()
    aid = attempt_id or f"{round_name}-{unit_id}-{now_ns}"
    return UnitBaseline(
        round_name=round_name,
        profile_name=profile["name"],
        unit_id=unit_id,
        attempt_id=aid,
        started_at_ns=now_ns,
        receipt_path=str(rp),
        preexisting_receipt_sha256=_file_sha256_if_exists(rp),
        repos=take_repo_snapshots(profile),
    )


def validate_receipt_path_outside_repos(
    receipt_path: str | Path,
    profile: dict[str, Any],
    *,
    all_profiles: dict[str, dict[str, Any]] | None = None,
) -> Path:
    text = os.fspath(receipt_path)
    if not text or "\x00" in text or not os.path.isabs(text) or ".." in Path(text).parts:
        raise ValueError(f"Receipt path must be a normalized absolute path without '..': {receipt_path}")
    if not text.endswith(".json"):
        raise ValueError(f"Receipt path must end with .json: {receipt_path}")
    p = Path(text)
    if p.is_symlink():
        raise ValueError(f"Receipt path cannot be a symbolic link: {receipt_path}")

    real_target = Path(os.path.realpath(text))
    lex_target = Path(os.path.normpath(text))

    profiles_to_check = list((all_profiles or {}).values()) or [profile]
    if profile not in profiles_to_check:
        profiles_to_check.append(profile)

    for prof in profiles_to_check:
        for r in prof["repos"]:
            for candidate in (r["path"], r.get("worktree")):
                if not candidate:
                    continue
                lex_repo = Path(os.path.normpath(candidate))
                real_repo = Path(os.path.realpath(candidate))
                if (
                    lex_target == lex_repo
                    or lex_target.is_relative_to(lex_repo)
                    or real_target == real_repo
                    or real_target.is_relative_to(real_repo)
                ):
                    raise ValueError(
                        f"Receipt path ({text}) resides inside repository ({candidate}) — store receipts outside all repositories to avoid repo_dirty"
                    )
    return p


def _collect_commit_range_and_paths(
    repo_path: str,
    old_head: str | None,
    new_head: str | None,
) -> tuple[list[str], list[str], str | None]:
    """Return (new_commit_oids, all_touched_paths_union, error_msg).

    Inspects EVERY commit in old_head..new_head with `--no-renames -z` so:
    - intermediate out-of-scope edits reverted in a later commit are caught
    - both source and destination paths of renames/moves are caught
    - initial commits on unborn branches (old_head=None) are inspected from root
    - non-ASCII and whitespace filenames are decoded losslessly without git C-quoting
    """
    commits: list[str] = []
    files: set[str] = set()

    if old_head and new_head and old_head != new_head:
        cp_anc = _git_text(repo_path, "merge-base", "--is-ancestor", old_head, new_head)
        if cp_anc.returncode != 0:
            return [], [], f"Non-fast-forward HEAD change ({old_head} is not an ancestor of {new_head})"
        cp_rev = _git_text(repo_path, "rev-list", f"{old_head}..{new_head}")
        if cp_rev.returncode != 0:
            return [], [], f"git rev-list failed: {cp_rev.stderr.strip()}"
        commits = [line.strip() for line in cp_rev.stdout.splitlines() if line.strip()]
    elif old_head is None and new_head is not None:
        cp_rev = _git_text(repo_path, "rev-list", new_head)
        if cp_rev.returncode != 0:
            return [], [], f"git rev-list on initial commit failed: {cp_rev.stderr.strip()}"
        commits = [line.strip() for line in cp_rev.stdout.splitlines() if line.strip()]
    elif old_head is not None and new_head is None:
        return [], [], f"Repository HEAD disappeared ({old_head} -> None)"

    for c_oid in commits:
        cp_dt = _git_bytes(repo_path, "diff-tree", "--root", "-r", "-m", "--no-commit-id", "--name-only", "--no-renames", "-z", c_oid)
        if cp_dt.returncode != 0:
            return commits, sorted(files), f"git diff-tree failed on {c_oid}: {cp_dt.stderr.decode('utf-8', 'replace').strip()}"
        for raw_p in cp_dt.stdout.split(b"\x00"):
            if raw_p:
                files.add(raw_p.decode("utf-8", errors="surrogateescape"))

    cp_wt = _git_bytes(repo_path, "status", "--porcelain=v1", "-z", "--untracked-files=all")
    if cp_wt.returncode != 0:
        return commits, sorted(files), f"git status failed: {cp_wt.stderr.decode('utf-8', 'replace').strip()}"
    _, wt_paths = _parse_porcelain_z(cp_wt.stdout)
    files.update(wt_paths)

    return commits, sorted(files), None


def _scan_public_repo_changes(
    repo_state: RepoState,
    new_commits: list[str],
    changed_files: list[str],
    leak_cfg: schema.PublicLeakGuardConfig,
    violations: list[GuardViolation],
) -> None:
    rname = repo_state.name
    rpath = repo_state.path

    # 1) Scan every new commit message and every committed blob in new_commits
    for c_oid in new_commits:
        cp_msg = _git_text(rpath, "show", "-s", "--format=%B", c_oid)
        if cp_msg.returncode != 0:
            violations.append(GuardViolation("AUDIT_INDETERMINATE", f"Could not inspect commit message {c_oid} in {rname}", rname))
        else:
            for reason in scan_text_for_public_leaks(cp_msg.stdout, leak_cfg):
                violations.append(GuardViolation("PUBLIC_REPO_LEAK", f"{reason} in commit message ({rname}@{c_oid[:8]})", f"{rname}@{c_oid[:8]}"))

        cp_dt = _git_bytes(rpath, "diff-tree", "--root", "-r", "-m", "--no-commit-id", "--name-only", "--diff-filter=AM", "-z", c_oid)
        if cp_dt.returncode == 0:
            for raw_p in cp_dt.stdout.split(b"\x00"):
                if not raw_p:
                    continue
                rel_f = raw_p.decode("utf-8", errors="surrogateescape")
                cp_blob = _git_bytes(rpath, "show", f"{c_oid}:{rel_f}")
                if cp_blob.returncode != 0:
                    violations.append(GuardViolation("AUDIT_INDETERMINATE", f"Could not read blob {c_oid}:{rel_f}", f"{rname}:{rel_f}"))
                    continue
                blob_text = cp_blob.stdout.decode("utf-8", errors="ignore")
                for reason in scan_text_for_public_leaks(blob_text, leak_cfg):
                    violations.append(GuardViolation("PUBLIC_REPO_LEAK", f"{reason} in public repository ({rname})", f"{rname}:{rel_f}"))

    # 2) Scan current working-tree files / symlinks (do not follow symlinks outside the repo)
    for rel_f in changed_files:
        fp = Path(rpath) / rel_f
        if fp.is_symlink():
            target_str = os.readlink(fp)
            for reason in scan_text_for_public_leaks(target_str, leak_cfg):
                violations.append(GuardViolation("PUBLIC_REPO_LEAK", f"{reason} in symlink target ({rname})", f"{rname}:{rel_f}"))
            continue
        if not fp.exists() or fp.is_dir():
            continue
        try:
            text = fp.read_bytes().decode("utf-8", errors="ignore")
        except OSError as exc:
            violations.append(GuardViolation("AUDIT_INDETERMINATE", f"Could not read public file {rel_f}: {exc}", f"{rname}:{rel_f}"))
            continue
        for reason in scan_text_for_public_leaks(text, leak_cfg):
            if not any(v.code == "PUBLIC_REPO_LEAK" and v.where == f"{rname}:{rel_f}" and reason in v.message for v in violations):
                violations.append(GuardViolation("PUBLIC_REPO_LEAK", f"{reason} in public repository ({rname})", f"{rname}:{rel_f}"))


def audit_unit_execution(
    *,
    round_name: str,
    profile: dict[str, Any],
    unit: dict[str, Any],
    receipt_path: str | Path,
    before_snapshots: dict[str, RepoState],
    pack: schema.ProjectPack,
    all_profiles: dict[str, dict[str, Any]] | None = None,
    policy: policy_mod.PhasePolicy | None = None,
    preexisting_receipt_sha256: str | None = None,
    expected_attempt_id: str | None = None,
) -> AuditReport:
    violations: list[GuardViolation] = []
    uid = unit["id"]

    # 1. Validate external receipt path and parse JSON safely (separating path errors from JSONDecodeError)
    rcpt_data: dict[str, Any] | None = None
    rp: Path | None = None
    try:
        rp = validate_receipt_path_outside_repos(receipt_path, profile, all_profiles=all_profiles)
    except ValueError as exc:
        violations.append(GuardViolation("RECEIPT_PATH_UNSAFE", str(exc), str(receipt_path)))

    if rp is not None:
        if not rp.is_file():
            violations.append(GuardViolation("RECEIPT_MISSING", f"Receipt file not found: {rp}", str(rp)))
        else:
            current_sha = _file_sha256_if_exists(rp)
            if preexisting_receipt_sha256 is not None and current_sha == preexisting_receipt_sha256:
                violations.append(
                    GuardViolation(
                        "RECEIPT_STALE_REUSED",
                        "Receipt file existed before execution and was not updated by this attempt",
                        str(rp),
                    )
                )
            try:
                raw = json.loads(rp.read_text(encoding="utf-8"))
                if not isinstance(raw, dict):
                    violations.append(GuardViolation("RECEIPT_INVALID", "Receipt top-level value is not a JSON object", str(rp)))
                else:
                    rcpt_data = raw
            except json.JSONDecodeError as exc:
                violations.append(GuardViolation("RECEIPT_INVALID_JSON", f"Failed to parse receipt JSON: {exc}", str(rp)))
            except OSError as exc:
                violations.append(GuardViolation("RECEIPT_UNREADABLE", f"Failed to read receipt file: {exc}", str(rp)))

    if rcpt_data is not None:
        missing = [k for k in REQUIRED_RECEIPT_FIELDS if k not in rcpt_data]
        if missing:
            violations.append(GuardViolation("RECEIPT_MISSING_FIELDS", f"Receipt missing required fields: {', '.join(missing)}"))
        if expected_attempt_id is not None and "attempt_id" in rcpt_data and rcpt_data.get("attempt_id") != expected_attempt_id:
            violations.append(
                GuardViolation("RECEIPT_STALE_REUSED", f"Receipt attempt_id mismatch: {rcpt_data.get('attempt_id')!r} != {expected_attempt_id!r}")
            )
        if rcpt_data.get("round") != round_name:
            violations.append(GuardViolation("RECEIPT_MISMATCH", f"Receipt round mismatch: {rcpt_data.get('round')!r} != {round_name!r}"))
        if rcpt_data.get("profile") != profile["name"]:
            violations.append(GuardViolation("RECEIPT_MISMATCH", f"Receipt profile mismatch: {rcpt_data.get('profile')!r} != {profile['name']!r}"))
        if rcpt_data.get("unit_id") != uid:
            violations.append(GuardViolation("RECEIPT_MISMATCH", f"Receipt unit_id mismatch: {rcpt_data.get('unit_id')!r} != {uid!r}"))
        if rcpt_data.get("verdict") not in ("done", "partial", "blocked"):
            violations.append(GuardViolation("RECEIPT_BAD_VERDICT", f"Invalid receipt verdict: {rcpt_data.get('verdict')!r}"))

        for list_str_field in ("files", "commits", "blockers"):
            val = rcpt_data.get(list_str_field)
            if not isinstance(val, list) or not all(isinstance(x, str) for x in val):
                violations.append(GuardViolation("RECEIPT_BAD_FIELD_TYPE", f"Receipt '{list_str_field}' must be a list of strings"))
        if not isinstance(rcpt_data.get("commands"), list):
            violations.append(GuardViolation("RECEIPT_BAD_FIELD_TYPE", "Receipt 'commands' must be a list"))
        for str_field in ("summary", "guide_delta"):
            if not isinstance(rcpt_data.get(str_field), str):
                violations.append(GuardViolation("RECEIPT_BAD_FIELD_TYPE", f"Receipt '{str_field}' must be a string"))

        norm_rm, rm_errs = normalize_req_map(rcpt_data.get("req_map"))
        if rm_errs or norm_rm is None:
            for e in rm_errs:
                violations.append(GuardViolation("RECEIPT_BAD_REQ_MAP", e))
        else:
            expected_items = {f"({i})" for i in range(1, len(unit["accept"]) + 1)}
            seen_done_or_recorded: set[str] = set()
            for entry in norm_rm:
                norm_key = entry["item"]
                if entry.get("status") == "done" and str(entry.get("evidence") or "").strip():
                    seen_done_or_recorded.add(norm_key)
                elif rcpt_data.get("verdict") != "done" and entry.get("status") in ("partial", "blocked", "not_started"):
                    seen_done_or_recorded.add(norm_key)
            missing_reqs = sorted(expected_items - seen_done_or_recorded)
            if missing_reqs and rcpt_data.get("verdict") == "done":
                violations.append(
                    GuardViolation("RECEIPT_INCOMPLETE_REQ_MAP", f"verdict=done but missing done evidence for acceptance items: {', '.join(missing_reqs)}")
                )

        if policy is not None and policy.forbid_skip_and_xfail:
            ev_blob = json.dumps({"evidence": rcpt_data.get("evidence"), "commands": rcpt_data.get("commands")}, ensure_ascii=False)
            if SKIP_XFAIL_EVIDENCE_RE.search(ev_blob):
                violations.append(
                    GuardViolation("POLICY_SKIP_XFAIL_FORBIDDEN", "Policy forbids skipped/xfailed test outcomes in unit evidence")
                )

    # 2 & 3. Compare post-execution repository snapshots
    after_snapshots = take_repo_snapshots(profile)
    changed_by_repo: dict[str, list[str]] = {}
    new_commits_by_repo: dict[str, set[str]] = {}
    work_git_repos: dict[str, RepoState] = {}

    for rname, before in before_snapshots.items():
        after = after_snapshots.get(rname)
        if after is None:
            violations.append(GuardViolation("AUDIT_INDETERMINATE", f"Missing post-run snapshot for repository '{rname}'", before.path))
            continue

        if before.real_path != after.real_path:
            violations.append(
                GuardViolation("AUDIT_INDETERMINATE", f"Repository '{rname}' canonical path changed mid-run ({before.real_path} -> {after.real_path})", before.path)
            )
            continue

        if before.role in ("read_only", "forbidden"):
            if before.role == "read_only" and (not before.is_git or before.state in ("missing", "not_git", "git_error") or after.state in ("missing", "not_git", "git_error")):
                violations.append(
                    GuardViolation(
                        "AUDIT_INDETERMINATE",
                        f"Read-only repository '{rname}' could not be audited cleanly (before={before.state}, after={after.state}: {before.error_detail or after.error_detail})",
                        before.path,
                    )
                )
            elif before.exists or after.exists:
                if (
                    after.exists != before.exists
                    or after.is_git != before.is_git
                    or after.state != before.state
                    or after.head != before.head
                    or after.porcelain != before.porcelain
                    or after.dirty_fingerprints != before.dirty_fingerprints
                ):
                    violations.append(
                        GuardViolation(
                            "READONLY_REPO_MUTATED",
                            f"Non-writable repository ({rname}, role={before.role}) was modified "
                            f"(HEAD {before.head} -> {after.head}, dirty_files {len(before.dirty_fingerprints)} -> {len(after.dirty_fingerprints)})",
                            before.path,
                        )
                    )
        elif before.role == "work":
            if not before.is_git or not after.is_git or before.state in ("missing", "not_git", "git_error") or after.state in ("missing", "not_git", "git_error"):
                violations.append(
                    GuardViolation(
                        "AUDIT_INDETERMINATE",
                        f"Work repository '{rname}' is not a valid git working tree (before={before.state}, after={after.state}: {before.error_detail or after.error_detail})",
                        after.path,
                    )
                )
                continue

            work_git_repos[rname] = after
            if after.porcelain:
                violations.append(
                    GuardViolation(
                        "REPO_DIRTY",
                        f"Work repository ({rname}) has uncommitted or untracked files: {list(after.porcelain)}",
                        after.path,
                    )
                )

            new_commits, changed, git_err = _collect_commit_range_and_paths(after.path, before.head, after.head)
            new_commits_by_repo[rname] = set(new_commits)
            changed_by_repo[rname] = changed
            if git_err:
                code = "NON_FAST_FORWARD" if "Non-fast-forward" in git_err else "AUDIT_INDETERMINATE"
                violations.append(GuardViolation(code, f"Work repository '{rname}': {git_err}", after.path))

            # 4. Enforce longest-prefix write_scope and read_only_paths boundaries across all commits & renames
            for rel_f in changed:
                ok, reason = schema.check_write_scope_access(profile, rname, rel_f, all_profiles)
                if not ok:
                    violations.append(GuardViolation("WRITE_SCOPE_VIOLATION", reason, f"{rname}:{rel_f}"))

            # 5. Enforce public repository leak guards across commit messages, blobs, and worktree symlinks/files
            if after.visibility == "public" and (changed or new_commits):
                _scan_public_repo_changes(after, new_commits, changed, pack.public_leak_guard, violations)

    # 6. Verify every commit claimed in the receipt is a valid hex SHA created strictly during this attempt
    verified_commits: list[str] = []
    if rcpt_data is not None and isinstance(rcpt_data.get("commits"), list):
        claimed_list = rcpt_data["commits"]
        total_new_commits = sum(len(s) for s in new_commits_by_repo.values())
        if total_new_commits > 0 and len(claimed_list) == 0 and rcpt_data.get("verdict") == "done":
            violations.append(
                GuardViolation("RECEIPT_UNREPORTED_COMMITS", f"Work repositories advanced by {total_new_commits} commit(s) but receipt claimed 0 commits")
            )
        for raw_claim in claimed_list:
            if not isinstance(raw_claim, str) or not raw_claim.strip():
                violations.append(GuardViolation("FAKE_COMMIT_CLAIM", f"Empty or non-string commit entry in receipt: {raw_claim!r}"))
                continue
            claim = raw_claim.strip()
            target_repo_name: str | None = None
            sha_part = claim
            if ":" in claim:
                target_repo_name, sha_part = claim.split(":", 1)
            if not HEX_SHA_RE.match(sha_part):
                violations.append(
                    GuardViolation("FAKE_COMMIT_CLAIM", f"Claimed commit '{claim}' is not a valid hexadecimal commit SHA", claim)
                )
                continue
            if not work_git_repos:
                violations.append(
                    GuardViolation("FAKE_COMMIT_CLAIM", f"Claimed commit '{claim}' cannot be verified because no valid work git repositories exist", claim)
                )
                continue

            candidate_repos = (
                [work_git_repos[target_repo_name]]
                if target_repo_name is not None and target_repo_name in work_git_repos
                else ([] if target_repo_name is not None else list(work_git_repos.values()))
            )
            if target_repo_name is not None and not candidate_repos:
                violations.append(
                    GuardViolation("FAKE_COMMIT_CLAIM", f"Claimed commit '{claim}' references non-writable or unknown repo '{target_repo_name}'", claim)
                )
                continue

            matched_oid: str | None = None
            existed_outside_range = False
            for wrepo in candidate_repos:
                cp = _git_text(wrepo.path, "rev-parse", "--verify", "--quiet", f"{sha_part}^{{commit}}")
                if cp.returncode == 0 and cp.stdout.strip():
                    full_oid = cp.stdout.strip()
                    if full_oid in new_commits_by_repo.get(wrepo.name, set()):
                        matched_oid = full_oid
                        break
                    existed_outside_range = True
            if matched_oid is not None:
                verified_commits.append(matched_oid)
            elif existed_outside_range:
                violations.append(
                    GuardViolation(
                        "FAKE_COMMIT_CLAIM",
                        f"Claimed commit '{claim}' predates this unit execution or is not reachable in before.head..after.head",
                        claim,
                    )
                )
            else:
                violations.append(
                    GuardViolation("FAKE_COMMIT_CLAIM", f"Claimed commit '{claim}' does not exist in any owned work repository", claim)
                )

    return AuditReport(
        unit_id=uid,
        passed=len(violations) == 0,
        violations=violations,
        receipt=rcpt_data,
        verified_commits=verified_commits,
        changed_files_by_repo=changed_by_repo,
    )
