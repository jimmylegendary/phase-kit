"""Empirical post-execution audit and integrity guards (verifying live git state, worktrees, receipts, ownership, and public hygiene rather than worker claims).

6-Point Empirical Audit:
1. receipt_contract        — Receipt path resides outside all repositories and satisfies required fields + req_map (1)..(N)
2. readonly_repo_integrity — read_only and forbidden repositories retain identical HEAD and porcelain status
3. repo_dirty_guard        — Work repositories contain zero uncommitted edits or untracked scratch files
4. write_scope_guard       — Modified files fall inside the profile's write_scope without invading a sibling role's longer sub-prefix
5. public_visibility_guard — visibility: public repositories contain zero host home paths, private/internal IPs, or secret tokens
6. commit_existence_guard  — Every commit SHA claimed in the receipt exists in an owned work repository
"""
from __future__ import annotations

import json
import os
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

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
PRIVATE_IP_RE = re.compile(
    r"\b(?:10\.\d{1,3}\.\d{1,3}\.\d{1,3}|192\.168\.\d{1,3}\.\d{1,3}|172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3}|100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d{1,3}\.\d{1,3})\b"
)
HOST_HOME_RE = re.compile(r"/home/[A-Za-z0-9_.-]+")


@dataclass(frozen=True)
class RepoState:
    name: str
    path: str
    role: str
    visibility: str
    exists: bool
    is_git: bool
    head: str | None
    porcelain: tuple[str, ...]


@dataclass(frozen=True)
class GuardViolation:
    code: str
    message: str
    where: str = ""


@dataclass
class AuditReport:
    unit_id: str
    passed: bool
    violations: list[GuardViolation] = field(default_factory=list)
    receipt: dict[str, Any] | None = None
    verified_commits: list[str] = field(default_factory=list)
    changed_files_by_repo: dict[str, list[str]] = field(default_factory=dict)


def _git(repo_path: str, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", repo_path, "--no-optional-locks", *args],
        capture_output=True,
        text=True,
        timeout=30,
    )


def effective_repo_path(repo_entry: dict[str, Any]) -> str:
    wt = repo_entry.get("worktree")
    if wt and Path(wt).exists():
        return wt
    return repo_entry["path"]


def take_repo_snapshots(profile: dict[str, Any]) -> dict[str, RepoState]:
    snaps: dict[str, RepoState] = {}
    for r in profile["repos"]:
        rpath = effective_repo_path(r)
        p = Path(rpath)
        exists = p.exists()
        is_git = exists and ((p / ".git").exists() or _git(rpath, "rev-parse", "--git-dir").returncode == 0)
        head = None
        porcelain: tuple[str, ...] = ()
        if is_git:
            cp_h = _git(rpath, "rev-parse", "HEAD")
            if cp_h.returncode == 0:
                head = cp_h.stdout.strip()
            cp_s = _git(rpath, "status", "--porcelain")
            if cp_s.returncode == 0:
                porcelain = tuple(line for line in cp_s.stdout.splitlines() if line.strip())
        snaps[r["name"]] = RepoState(
            name=r["name"],
            path=rpath,
            role=r["role"],
            visibility=r.get("visibility", "private"),
            exists=exists,
            is_git=is_git,
            head=head,
            porcelain=porcelain,
        )
    return snaps


def validate_receipt_path_outside_repos(receipt_path: str | Path, profile: dict[str, Any]) -> Path:
    text = os.fspath(receipt_path)
    if not text or "\x00" in text or not os.path.isabs(text) or ".." in text.split("/"):
        raise ValueError(f"Receipt path must be a normalized absolute path without '..': {receipt_path}")
    if not text.endswith(".json"):
        raise ValueError(f"Receipt path must end with .json: {receipt_path}")
    for r in profile["repos"]:
        for candidate in (r["path"], r.get("worktree")):
            if not candidate:
                continue
            c = candidate.rstrip("/")
            if text == c or text.startswith(c + "/"):
                raise ValueError(
                    f"Receipt path ({text}) resides inside repository ({candidate}) — store receipts outside all repositories to avoid repo_dirty"
                )
    return Path(text)


def _changed_files_between(repo_path: str, old_head: str | None, new_head: str | None) -> list[str]:
    files: set[str] = set()
    if old_head and new_head and old_head != new_head:
        cp = _git(repo_path, "diff", "--name-only", old_head, new_head)
        if cp.returncode == 0:
            files.update(x.strip() for x in cp.stdout.splitlines() if x.strip())
    cp_wt = _git(repo_path, "status", "--porcelain")
    if cp_wt.returncode == 0:
        for line in cp_wt.stdout.splitlines():
            if len(line) > 3:
                entry = line[3:].strip()
                if " -> " in entry:
                    entry = entry.split(" -> ", 1)[1].strip()
                files.add(entry)
    return sorted(files)


def audit_unit_execution(
    *,
    round_name: str,
    profile: dict[str, Any],
    unit: dict[str, Any],
    receipt_path: str | Path,
    before_snapshots: dict[str, RepoState],
    pack: schema.ProjectPack,
    all_profiles: dict[str, dict[str, Any]] | None = None,
) -> AuditReport:
    violations: list[GuardViolation] = []
    uid = unit["id"]

    # 1. Validate external receipt path and schema contract
    rcpt_data: dict[str, Any] | None = None
    try:
        rp = validate_receipt_path_outside_repos(receipt_path, profile)
        if not rp.is_file():
            violations.append(GuardViolation("RECEIPT_MISSING", f"Receipt file not found: {rp}", str(rp)))
        else:
            raw = json.loads(rp.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                violations.append(GuardViolation("RECEIPT_INVALID", "Receipt top-level value is not a JSON object", str(rp)))
            else:
                rcpt_data = raw
    except ValueError as exc:
        violations.append(GuardViolation("RECEIPT_PATH_UNSAFE", str(exc), str(receipt_path)))
    except json.JSONDecodeError as exc:
        violations.append(GuardViolation("RECEIPT_INVALID_JSON", f"Failed to parse receipt JSON: {exc}", str(receipt_path)))

    if rcpt_data is not None:
        missing = [k for k in REQUIRED_RECEIPT_FIELDS if k not in rcpt_data]
        if missing:
            violations.append(GuardViolation("RECEIPT_MISSING_FIELDS", f"Receipt missing required fields: {', '.join(missing)}"))
        if rcpt_data.get("round") != round_name:
            violations.append(GuardViolation("RECEIPT_MISMATCH", f"Receipt round mismatch: {rcpt_data.get('round')!r} != {round_name!r}"))
        if rcpt_data.get("profile") != profile["name"]:
            violations.append(GuardViolation("RECEIPT_MISMATCH", f"Receipt profile mismatch: {rcpt_data.get('profile')!r} != {profile['name']!r}"))
        if rcpt_data.get("unit_id") != uid:
            violations.append(GuardViolation("RECEIPT_MISMATCH", f"Receipt unit_id mismatch: {rcpt_data.get('unit_id')!r} != {uid!r}"))
        if rcpt_data.get("verdict") not in ("done", "partial", "blocked"):
            violations.append(GuardViolation("RECEIPT_BAD_VERDICT", f"Invalid receipt verdict: {rcpt_data.get('verdict')!r}"))
        req_map = rcpt_data.get("req_map")
        expected_items = {f"({i})" for i in range(1, len(unit["accept"]) + 1)}
        if not isinstance(req_map, (list, dict)):
            violations.append(GuardViolation("RECEIPT_BAD_REQ_MAP", "req_map must be a list or mapping"))
        else:
            seen_done_or_recorded: set[str] = set()
            entries: list[tuple[str, Any]] = (
                [(str(r.get("item", "")), r) for r in req_map if isinstance(r, dict)]
                if isinstance(req_map, list)
                else [(str(k), v) for k, v in req_map.items()]
            )
            for key_hint, entry in entries:
                if not isinstance(entry, dict):
                    continue
                m = re.search(r"\((\d+)\)", key_hint) or re.search(r"\((\d+)\)", str(entry.get("item", "")))
                norm_key = f"({m.group(1)})" if m else key_hint.strip()
                if entry.get("status") == "done" and str(entry.get("evidence") or "").strip():
                    seen_done_or_recorded.add(norm_key)
                elif rcpt_data.get("verdict") != "done" and entry.get("status") in ("partial", "blocked", "not_started"):
                    seen_done_or_recorded.add(norm_key)
            missing_reqs = sorted(expected_items - seen_done_or_recorded)
            if missing_reqs and rcpt_data.get("verdict") == "done":
                violations.append(
                    GuardViolation("RECEIPT_INCOMPLETE_REQ_MAP", f"verdict=done but missing done evidence for acceptance items: {', '.join(missing_reqs)}")
                )

    # 2 & 3. Compare post-execution repository snapshots (read_only immutability & repo_dirty check)
    after_snapshots = take_repo_snapshots(profile)
    changed_by_repo: dict[str, list[str]] = {}
    work_git_repos: list[RepoState] = []

    for rname, before in before_snapshots.items():
        after = after_snapshots[rname]
        if before.role in ("read_only", "forbidden") and before.is_git:
            if after.head != before.head or after.porcelain != before.porcelain:
                violations.append(
                    GuardViolation(
                        "READONLY_REPO_MUTATED",
                        f"Non-writable repository ({rname}, role={before.role}) was modified "
                        f"(HEAD {before.head} -> {after.head}, dirty {before.porcelain} -> {after.porcelain})",
                        before.path,
                    )
                )
        elif before.role == "work" and before.is_git:
            work_git_repos.append(after)
            if after.porcelain:
                violations.append(
                    GuardViolation(
                        "REPO_DIRTY",
                        f"Work repository ({rname}) has uncommitted or untracked files: {list(after.porcelain)}",
                        after.path,
                    )
                )
            changed = _changed_files_between(after.path, before.head, after.head)
            changed_by_repo[rname] = changed

            # 4. Enforce longest-prefix write_scope ownership boundaries
            for rel_f in changed:
                ok, reason = schema.check_write_scope_access(profile, rname, rel_f, all_profiles)
                if not ok:
                    violations.append(GuardViolation("WRITE_SCOPE_VIOLATION", reason, f"{rname}:{rel_f}"))

            # 5. Enforce public repository leak guards
            if after.visibility == "public" and changed:
                leak_cfg = pack.public_leak_guard
                for rel_f in changed:
                    fp = Path(after.path) / rel_f
                    if not fp.is_file():
                        continue
                    try:
                        text = fp.read_text(encoding="utf-8", errors="ignore")
                    except OSError:
                        continue
                    if leak_cfg.forbid_host_home and HOST_HOME_RE.search(text):
                        violations.append(
                            GuardViolation("PUBLIC_REPO_LEAK", f"Host home path leaked in public repository ({rname})", f"{rname}:{rel_f}")
                        )
                    if leak_cfg.forbid_private_ips and PRIVATE_IP_RE.search(text):
                        violations.append(
                            GuardViolation("PUBLIC_REPO_LEAK", f"Private/internal IP leaked in public repository ({rname})", f"{rname}:{rel_f}")
                        )
                    for pat in SECRET_PATTERNS:
                        if pat.search(text):
                            violations.append(
                                GuardViolation("PUBLIC_REPO_LEAK", f"Secret token pattern leaked in public repository ({rname})", f"{rname}:{rel_f}")
                            )
                    for sub in leak_cfg.extra_forbidden_substrings:
                        if sub and sub in text:
                            violations.append(
                                GuardViolation("PUBLIC_REPO_LEAK", f"Forbidden substring ('{sub}') leaked in public repository ({rname})", f"{rname}:{rel_f}")
                            )

    # 6. Verify every commit SHA claimed in the receipt exists in git history
    verified_commits: list[str] = []
    if rcpt_data is not None and isinstance(rcpt_data.get("commits"), list):
        for sha in rcpt_data["commits"]:
            if not isinstance(sha, str) or not sha.strip():
                continue
            found_in_any = False
            for wrepo in work_git_repos:
                cp = _git(wrepo.path, "cat-file", "-t", f"{sha.strip()}^{{commit}}")
                if cp.returncode == 0 and cp.stdout.strip() == "commit":
                    found_in_any = True
                    verified_commits.append(sha.strip())
                    break
            if not found_in_any and work_git_repos:
                violations.append(
                    GuardViolation("FAKE_COMMIT_CLAIM", f"Claimed commit '{sha}' in receipt does not exist in any work repository", str(sha))
                )

    return AuditReport(
        unit_id=uid,
        passed=len(violations) == 0,
        violations=violations,
        receipt=rcpt_data,
        verified_commits=verified_commits,
        changed_files_by_repo=changed_by_repo,
    )
