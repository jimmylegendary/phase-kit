"""Phase plan YAML validator, schedule estimator, Markdown table renderer, line-preserving status updater, and approval lock CLI."""
from __future__ import annotations

import copy
import os
import re
import shutil
import sys
import tempfile
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml

from phase_kit import limits
from phase_kit import policy as policy_mod
from phase_kit import timeutil as tu

SCHEMA_VERSION = 1
WHERE_VALUES = ("host", "cpu-server", "gpu")
TABLE_BEGIN = "<!-- plan-table:begin -->"
TABLE_END = "<!-- plan-table:end -->"

TOP_KEYS = {"schema_version", "bundle", "t0", "approved_total_h", "approval_wait_h", "current_runs", "tasks"}
TASK_KEYS = {"id", "title", "model", "hours", "depends_on", "where", "real_runs", "units",
             "started", "finished", "approval_wait_h", "status"}
TASK_REQUIRED = ("id", "title", "model", "hours", "where", "status")


class PlanError(Exception):
    def __init__(self, errors: list[str]):
        super().__init__("; ".join(errors))
        self.errors = errors


@dataclass
class RealRun:
    what: str
    count: float
    minutes: float


@dataclass
class Task:
    id: str
    title: str
    model: str
    hours: float
    where: str
    status: str
    depends_on: list[str] | None = None
    real_runs: list[RealRun] = field(default_factory=list)
    units: list[str] = field(default_factory=list)
    started: datetime | None = None
    finished: datetime | None = None
    approval_wait_h: float = 0.0
    index: int = 0


@dataclass
class Plan:
    path: Path | None
    bundle: str
    t0: datetime
    tasks: list[Task]
    approved_total_h: float | None = None
    approval_wait_h: float = 0.0
    current_runs: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def task(self, task_id: str) -> Task | None:
        return next((t for t in self.tasks if t.id == task_id), None)


@dataclass
class TaskSchedule:
    task: Task
    deps: list[str]
    planned_start: datetime
    planned_finish: datetime
    limit_start: datetime
    warn_at_h: float
    stop_at_h: float
    warn_time: datetime
    stop_time: datetime


def _is_num(value) -> bool:
    return tu.is_finite_num(value)


def read_yaml_file(path) -> object:
    p = Path(path)
    try:
        text = p.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise PlanError([f"Plan file not found: {p}"]) from None
    except OSError as exc:
        raise PlanError([f"Could not read plan file: {p} ({exc.strerror or exc})"]) from None
    try:
        return yaml.safe_load(text)
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        where = f" (line {mark.line + 1})" if mark is not None else ""
        problem = getattr(exc, "problem", None) or str(exc).splitlines()[0]
        raise PlanError([f"YAML syntax error{where}: {problem}"]) from None


def _opt_time(value, field_name: str, errors: list[str]) -> datetime | None:
    if value is None:
        return None
    try:
        return tu.parse_iso(value, field_name)
    except tu.TimeError as exc:
        errors.append(str(exc))
        return None


def parse_plan(data, path: Path | None = None) -> tuple[Plan | None, list[str], list[str]]:
    errors: list[str] = []
    warnings: list[str] = []
    if not isinstance(data, dict):
        return None, ["Plan file top-level value must be a key-value mapping"], warnings

    for key in data:
        if key not in TOP_KEYS:
            warnings.append(f"Ignoring unknown top-level key '{key}'")

    if "schema_version" not in data:
        errors.append("Missing required key 'schema_version' (expected 1)")
    elif data["schema_version"] != SCHEMA_VERSION or isinstance(data["schema_version"], bool):
        errors.append(f"Unsupported schema_version {data['schema_version']!r} — only version {SCHEMA_VERSION} is supported")

    bundle = data.get("bundle")
    if not isinstance(bundle, str) or not bundle.strip():
        errors.append("Missing required key 'bundle' (non-empty string)")

    t0 = None
    if "t0" not in data or data["t0"] is None:
        errors.append("Missing required key 't0' (approval timestamp in ISO 8601 with timezone)")
    else:
        t0 = _opt_time(data["t0"], "t0", errors)

    approved = data.get("approved_total_h")
    if approved is not None and (not _is_num(approved) or float(approved) <= 0):
        errors.append(f"approved_total_h must be a finite number greater than 0 (got {approved!r})")
        approved = None

    wait = data.get("approval_wait_h")
    if wait is None:
        wait = 0.0
    elif not _is_num(wait) or float(wait) < 0:
        errors.append(f"approval_wait_h must be a non-negative finite number (got {wait!r})")
        wait = 0.0

    runs = data.get("current_runs")
    if runs is None:
        runs = []
    elif not isinstance(runs, list) or not all(isinstance(r, str) and r.strip() for r in runs):
        errors.append("current_runs must be a list of non-empty run ID or run directory strings")
        runs = []

    raw_tasks = data.get("tasks")
    tasks: list[Task] = []
    if not isinstance(raw_tasks, list) or not raw_tasks:
        errors.append("'tasks' must be a non-empty list of task entries")
        raw_tasks = []

    seen: dict[str, int] = {}
    for i, raw in enumerate(raw_tasks):
        tag = f"tasks[{i}]"
        if not isinstance(raw, dict):
            errors.append(f"{tag}: task entry must be a key-value mapping")
            continue
        tid = raw.get("id")
        if isinstance(tid, str) and tid.strip():
            tag = f"task {tid}"
        for key in raw:
            if key not in TASK_KEYS:
                warnings.append(f"{tag}: ignoring unknown key '{key}'")
        missing = [k for k in TASK_REQUIRED if raw.get(k) is None]
        for k in missing:
            errors.append(f"{tag}: missing required key '{k}'")
        if "id" not in missing:
            if not isinstance(tid, str) or not tid.strip():
                errors.append(f"{tag}: id must be a non-empty string (got {tid!r})")
                tid = None
            elif tid in seen:
                errors.append(f"Duplicate task id '{tid}' (tasks[{seen[tid]}] and tasks[{i}])")
            else:
                seen[tid] = i
        for k in ("title", "model", "status"):
            if k not in missing and (not isinstance(raw[k], str) or not raw[k].strip()):
                errors.append(f"{tag}: {k} must be a non-empty string (got {raw[k]!r})")
        hours = raw.get("hours")
        if "hours" not in missing and (not _is_num(hours) or float(hours) <= 0):
            errors.append(f"{tag}: hours must be a finite number greater than 0 (got {hours!r})")
            hours = None
        where = raw.get("where")
        if "where" not in missing and where not in WHERE_VALUES:
            errors.append(f"{tag}: where must be one of {' | '.join(WHERE_VALUES)} (got {where!r})")
            where = None
        deps = raw.get("depends_on")
        if deps is not None and (not isinstance(deps, list) or not all(isinstance(d, str) for d in deps)):
            errors.append(f"{tag}: depends_on must be a list of task ID strings (got {deps!r})")
            deps = None
        units = raw.get("units")
        if units is None:
            units = []
        elif not isinstance(units, list) or not all(isinstance(u, str) and u.strip() for u in units):
            errors.append(f"{tag}: units must be a list of non-empty unit ID / gate name strings (got {units!r})")
            units = []
        real_runs: list[RealRun] = []
        raw_runs = raw.get("real_runs")
        if raw_runs is not None:
            if not isinstance(raw_runs, list):
                errors.append(f"{tag}: real_runs must be a list of {{what, count, minutes}} mappings")
            else:
                for j, rr in enumerate(raw_runs):
                    if (isinstance(rr, dict) and isinstance(rr.get("what"), str) and rr["what"].strip()
                            and _is_num(rr.get("count")) and float(rr["count"]) > 0
                            and _is_num(rr.get("minutes")) and float(rr["minutes"]) > 0):
                        real_runs.append(RealRun(rr["what"], float(rr["count"]), float(rr["minutes"])))
                    else:
                        errors.append(f"{tag}: real_runs[{j}] requires non-empty 'what' string, finite count > 0, and finite minutes > 0")
        started = _opt_time(raw.get("started"), f"{tag}.started", errors)
        finished = _opt_time(raw.get("finished"), f"{tag}.finished", errors)
        if started and finished and finished < started:
            errors.append(f"{tag}: finished ({tu.fmt_human(finished)}) is earlier than started ({tu.fmt_human(started)})")
        t_wait = raw.get("approval_wait_h")
        if t_wait is None:
            t_wait = 0.0
        elif not _is_num(t_wait) or float(t_wait) < 0:
            errors.append(f"{tag}: approval_wait_h must be a non-negative finite number (got {t_wait!r})")
            t_wait = 0.0
        if started and finished and float(t_wait) > tu.hours_between(started, finished) + 1e-9:
            errors.append(f"{tag}: approval_wait_h ({t_wait}h) exceeds task duration between started and finished")
        if isinstance(tid, str) and isinstance(hours, (int, float)) and where is not None and not missing:
            tasks.append(Task(
                id=tid, title=raw["title"], model=raw["model"], hours=float(hours), where=where,
                status=raw["status"], depends_on=list(deps) if deps is not None else None,
                real_runs=real_runs, units=list(units), started=started, finished=finished,
                approval_wait_h=float(t_wait), index=i,
            ))

    ids = {t.id for t in tasks}
    graph: dict[str, list[str]] = {}
    for pos, t in enumerate(tasks):
        deps = ([tasks[pos - 1].id] if pos > 0 else []) if t.depends_on is None else t.depends_on
        resolved = []
        for d in deps:
            if d == t.id:
                errors.append(f"task {t.id}: depends on itself")
            elif d not in ids:
                if len(tasks) == len(raw_tasks):
                    errors.append(f"task {t.id}: unknown dependency '{d}' — depends_on must reference declared task IDs")
            else:
                resolved.append(d)
        graph[t.id] = resolved
    cycle = _find_cycle(graph)
    if cycle:
        errors.append("Dependency cycle detected: " + " -> ".join(cycle))

    for t in tasks:
        total_min = sum(r.count * r.minutes for r in t.real_runs)
        if t.real_runs and total_min > t.hours * 60 + 1e-9:
            detail = " + ".join(f"{r.what} {tu.fmt_num(r.count)}x{tu.fmt_num(r.minutes)}m" for r in t.real_runs)
            warnings.append(
                f"task {t.id}: sum of real_runs ({tu.fmt_num(total_min)}m: {detail}) exceeds planned duration "
                f"{tu.fmt_num(t.hours * 60)}m ({tu.fmt_hours(t.hours)}) — include heavy test runtimes in task hours")

    owner: dict[str, str] = {}
    for t in tasks:
        for u in t.units:
            if u in owner and owner[u] != t.id:
                warnings.append(f"unit '{u}' is mapped to both task {owner[u]} and {t.id} — status attribution will overlap")
            owner.setdefault(u, t.id)

    if errors:
        return None, errors, warnings
    assert t0 is not None
    plan = Plan(path=path, bundle=bundle, t0=t0, tasks=tasks,
                approved_total_h=float(approved) if approved is not None else None,
                approval_wait_h=float(wait), current_runs=list(runs), warnings=warnings)
    return plan, errors, warnings


def _find_cycle(graph: dict[str, list[str]]) -> list[str] | None:
    WHITE, GRAY, BLACK = 0, 1, 2
    color = {n: WHITE for n in graph}
    stack: list[str] = []

    def visit(node: str) -> list[str] | None:
        color[node] = GRAY
        stack.append(node)
        for nxt in graph.get(node, []):
            if color.get(nxt) == GRAY:
                return stack[stack.index(nxt):] + [nxt]
            if color.get(nxt) == WHITE:
                found = visit(nxt)
                if found:
                    return found
        stack.pop()
        color[node] = BLACK
        return None

    for n in graph:
        if color[n] == WHITE:
            found = visit(n)
            if found:
                return found
    return None


def load_plan(path) -> Plan:
    data = read_yaml_file(path)
    plan, errors, _warnings = parse_plan(data, Path(path))
    if plan is None:
        raise PlanError(errors)
    plan.warnings = _warnings
    return plan


def dependencies(plan: Plan) -> dict[str, list[str]]:
    deps: dict[str, list[str]] = {}
    for pos, t in enumerate(plan.tasks):
        deps[t.id] = ([plan.tasks[pos - 1].id] if pos > 0 else []) if t.depends_on is None else list(t.depends_on)
    return deps


def compute_schedule(plan: Plan, pol: policy_mod.PhasePolicy | None = None) -> list[TaskSchedule]:
    deps = dependencies(plan)
    by_id = {t.id: t for t in plan.tasks}
    finish: dict[str, datetime] = {}
    start: dict[str, datetime] = {}

    def resolve(tid: str) -> datetime:
        if tid in finish:
            return finish[tid]
        ds = [resolve(d) for d in deps[tid]]
        start[tid] = max(ds) if ds else plan.t0
        finish[tid] = tu.add_hours(start[tid], by_id[tid].hours)
        return finish[tid]

    out = []
    for t in plan.tasks:
        resolve(t.id)
    for t in plan.tasks:
        limit_start = t.started if t.started is not None else start[t.id]
        warn_h, stop_h = limits.warn_at(t.hours, pol), limits.stop_at(t.hours, pol)
        # Include task approval_wait_h so displayed wall-clock warn/stop timestamps match judge_task verdicts.
        out.append(TaskSchedule(
            task=t, deps=deps[t.id], planned_start=start[t.id], planned_finish=finish[t.id],
            limit_start=limit_start, warn_at_h=warn_h, stop_at_h=stop_h,
            warn_time=tu.add_hours(limit_start, warn_h + t.approval_wait_h),
            stop_time=tu.add_hours(limit_start, stop_h + t.approval_wait_h),
        ))
    return out


def makespan_h(plan: Plan) -> float:
    sched = compute_schedule(plan)
    return round(max(tu.hours_between(plan.t0, s.planned_finish) for s in sched), 6)


def total_h(plan: Plan) -> float:
    return plan.approved_total_h if plan.approved_total_h is not None else makespan_h(plan)


def bundle_limit(plan: Plan, now: datetime, pol: policy_mod.PhasePolicy | None = None) -> limits.BundleLimit:
    return limits.judge_bundle(plan.t0, total_h(plan), now, plan.approval_wait_h, pol)


def _cell(text: str) -> str:
    return str(text).replace("\r", " ").replace("\n", " ").replace("|", "\\|").strip()


def render_limit_line(plan: Plan, pol: policy_mod.PhasePolicy | None = None, *, tz: tu.timezone | ZoneInfo | None = None) -> str:
    active_pol = pol or policy_mod.load_policy()
    grace = tu.fmt_hours(active_pol.time_limits.bundle_grace_h)
    total = total_h(plan)
    mk = makespan_h(plan)
    approved = plan.approved_total_h is not None
    wait = plan.approval_wait_h
    deadline = limits.bundle_deadline(plan.t0, total, wait, active_pol)
    total_txt = tu.fmt_hours(total) + (" (locked)" if approved else "")
    wait_part = f" + {tu.fmt_hours(wait)}" if wait else ""
    line = f"Bundle Deadline: T0 + {total_txt} + {grace}{wait_part} = {tu.fmt_human(deadline, tz=tz)} (excluding {tu.fmt_hours(wait)} approval wait)"
    if approved and abs(mk - total) > 1e-9:
        line += f" — current makespan {tu.fmt_hours(mk)} (locked approved total never increases on re-plan)"
    return line


def render_table(plan: Plan, pol: policy_mod.PhasePolicy | None = None, *, tz: tu.timezone | ZoneInfo | None = None) -> str:
    sched = compute_schedule(plan, pol)
    rows = [
        "| ID | Task | Model | Est. | Planned Finish | Tier-1 Warn | Tier-2 Stop | Status |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for s in sched:
        t = s.task
        offset = tu.hours_between(plan.t0, s.planned_finish)
        wait_suffix = f"+{tu.fmt_hours(t.approval_wait_h)}w" if t.approval_wait_h else ""
        cells = [
            t.id, t.title, t.model, tu.fmt_hours(t.hours),
            f"T0+{tu.fmt_hours(offset)} ({tu.fmt_human(s.planned_finish, tz=tz)})",
            f"+{tu.fmt_hours(s.warn_at_h)}{wait_suffix} ({tu.fmt_human(s.warn_time, tz=tz)})",
            f"+{tu.fmt_hours(s.stop_at_h)}{wait_suffix} ({tu.fmt_human(s.stop_time, tz=tz)})",
            t.status,
        ]
        rows.append("| " + " | ".join(_cell(c) for c in cells) + " |")
    rows.append("")
    rows.append(render_limit_line(plan, pol, tz=tz))
    return "\n".join(rows)


def render_now_notes(plan: Plan, now: datetime, pol: policy_mod.PhasePolicy | None = None, *, tz: tu.timezone | ZoneInfo | None = None) -> list[str]:
    lines = []
    lim = bundle_limit(plan, now, pol)
    remaining = tu.hours_between(now, lim.deadline)
    lines.append(
        f"As of {tu.fmt_human(now, tz=tz)}: bundle effective elapsed {tu.fmt_hours(lim.elapsed_h)} / approved total {tu.fmt_hours(lim.total_h)} "
        f"— {lim.judgement}, {tu.fmt_hours(remaining)} remaining before bundle deadline ({tu.fmt_human(lim.deadline, tz=tz)})")
    for s in compute_schedule(plan, pol):
        t = s.task
        if t.started is None or t.started > now:
            continue
        end = t.finished if (t.finished is not None and t.finished <= now) else now
        elapsed = tu.hours_between(t.started, end)
        verdict = limits.judge_task(t.hours, elapsed, t.approval_wait_h, pol)
        state = "finished" if end is t.finished else "in-progress"
        lines.append(
            f"- {t.id}: started {tu.fmt_human(t.started, tz=tz)}, {state} elapsed {tu.fmt_hours(elapsed - t.approval_wait_h)} "
            f"— {verdict} (tier-1 {tu.fmt_hours(s.warn_at_h)}, tier-2 {tu.fmt_hours(s.stop_at_h)})")
    return lines


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    path = path.resolve()
    directory = path.parent
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=directory)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        if path.exists():
            shutil.copymode(path, tmp)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise


def write_table(plan_path, md_path, pol: policy_mod.PhasePolicy | None = None, *, tz: tu.timezone | ZoneInfo | None = None) -> str:
    plan = load_plan(plan_path)
    table = render_table(plan, pol, tz=tz)
    md = Path(md_path)
    try:
        data = md.read_bytes()
    except OSError as exc:
        raise PlanError([f"Could not read Markdown file: {md} ({exc.strerror or exc})"]) from None
    begin, end = TABLE_BEGIN.encode(), TABLE_END.encode()
    if data.count(begin) != 1 or data.count(end) != 1:
        raise PlanError([
            f"Markdown file must contain exactly one {TABLE_BEGIN} / {TABLE_END} marker pair "
            f"(found begin={data.count(begin)}, end={data.count(end)}) — file left unchanged"])
    bi, ei = data.index(begin), data.index(end)
    if ei < bi:
        raise PlanError(["End marker appears before begin marker in Markdown file — file left unchanged"])
    after_begin = bi + len(begin)
    nl = b"\r\n" if data[after_begin:after_begin + 2] == b"\r\n" else b"\n"
    body = nl.join(table.encode("utf-8").split(b"\n"))
    new = data[:after_begin] + nl + body + nl + data[ei:]
    if new != data:
        _atomic_write_bytes(md, new)
    return table


class LineEditError(Exception):
    pass


_ITEM_RE = re.compile(r"^( *)-( +)(.*)$")


def _quote(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


def _split_value(rest: str) -> tuple[str, str]:
    s = rest
    if s.startswith("'") or s.startswith('"'):
        q = s[0]
        i = 1
        while i < len(s):
            if q == "'" and s[i] == "'":
                if i + 1 < len(s) and s[i + 1] == "'":
                    i += 2
                    continue
                break
            if q == '"':
                if s[i] == "\\":
                    i += 2
                    continue
                if s[i] == '"':
                    break
            i += 1
        else:
            raise LineEditError("Multi-line quoted value cannot be updated via line-preserving edit")
        token, tail = s[:i + 1], s[i + 1:]
    else:
        m = re.search(r"\s+#", s)
        token, tail = (s[:m.start()], s[m.start():]) if m else (s, "")
        if token.startswith(("|", ">", "&", "*", "[", "{")):
            raise LineEditError("Block or flow-style YAML value cannot be updated via line-preserving edit")
    if tail.strip() and not tail.lstrip().startswith("#"):
        raise LineEditError("Unexpected trailing tokens after value in line-preserving edit")
    return token.rstrip(), tail


def _split_lines(text: str) -> list[str]:
    parts = text.split("\n")
    lines = [part + "\n" for part in parts[:-1]]
    if parts[-1]:
        lines.append(parts[-1])
    return lines


def _eol_of(lines: list[str]) -> str:
    for line in lines:
        if line.endswith("\r\n"):
            return "\r\n"
        if line.endswith("\n"):
            return "\n"
    return "\n"


def _strip_eol(line: str) -> tuple[str, str]:
    for eol in ("\r\n", "\n", "\r"):
        if line.endswith(eol):
            return line[:-len(eol)], eol
    return line, ""


def _is_blank_or_comment(body: str) -> bool:
    s = body.strip()
    return not s or s.startswith("#")


def _task_blocks(lines: list[str]) -> list[tuple[int, int, int]]:
    tasks_idx = None
    for i, line in enumerate(lines):
        body, _ = _strip_eol(line)
        if re.match(r"^tasks\s*:\s*(#.*)?$", body):
            tasks_idx = i
            break
    if tasks_idx is None:
        raise LineEditError("Could not locate 'tasks:' section line")
    starts: list[tuple[int, int]] = []
    item_indent: int | None = None
    section_end = len(lines)
    for i in range(tasks_idx + 1, len(lines)):
        body, _ = _strip_eol(lines[i])
        if _is_blank_or_comment(body):
            continue
        indent = len(body) - len(body.lstrip(" "))
        m = _ITEM_RE.match(body)
        if item_indent is None:
            if not m:
                section_end = i
                break
            item_indent = indent
        if m and indent == item_indent:
            starts.append((i, len(m.group(1)) + 1 + len(m.group(2))))
        elif indent > item_indent:
            continue
        else:
            section_end = i
            break
    blocks = []
    for n, (i, key_col) in enumerate(starts):
        end = starts[n + 1][0] if n + 1 < len(starts) else section_end
        blocks.append((i, end, key_col))
    return blocks


def _key_lines(lines: list[str], start: int, end: int, key_col: int) -> dict[str, int]:
    found: dict[str, int] = {}
    for i in range(start, end):
        body, _ = _strip_eol(lines[i])
        if i == start:
            text = body[key_col:]
            indent_ok = True
        else:
            indent_ok = (len(body) - len(body.lstrip(" "))) == key_col
            text = body[key_col:] if indent_ok else ""
        if not indent_ok or _is_blank_or_comment(text):
            continue
        m = re.match(r"^([A-Za-z_][\w-]*)\s*:(\s|$)", text)
        if m and m.group(1) not in found:
            found[m.group(1)] = i
    return found


def _task_id_of(lines: list[str], key_lines: dict[str, int], key_col: int) -> str | None:
    if "id" not in key_lines:
        return None
    body, _ = _strip_eol(lines[key_lines["id"]])
    rest = body[key_col:].split(":", 1)[1].strip()
    token, _tail = _split_value(rest)
    try:
        value = yaml.safe_load(token)
    except yaml.YAMLError:
        return None
    return value if isinstance(value, str) else (str(value) if value is not None else None)


def _value_span_check(lines: list[str], idx: int, end: int, key_col: int) -> None:
    for j in range(idx + 1, end):
        body, _ = _strip_eol(lines[j])
        if _is_blank_or_comment(body):
            continue
        indent = len(body) - len(body.lstrip(" "))
        if indent > key_col:
            raise LineEditError("Multi-line value cannot be updated via line-preserving edit")
        break


def _set_key_in_block(lines: list[str], start: int, end: int, key_col: int, key: str, value_text: str) -> list[str]:
    keys = _key_lines(lines, start, end, key_col)
    eol = _eol_of(lines)
    out = list(lines)
    if key in keys:
        idx = keys[key]
        body, line_eol = _strip_eol(lines[idx])
        prefix = body[:key_col]
        text = body[key_col:]
        m = re.match(r"^([A-Za-z_][\w-]*)(\s*:)(\s*)(.*)$", text)
        assert m is not None
        label, colon, gap, rest = m.group(1), m.group(2), m.group(3), m.group(4)
        _value_span_check(lines, idx, end, key_col)
        if rest.strip() and not rest.lstrip().startswith("#"):
            _token, tail = _split_value(rest)
        else:
            tail = (" " + rest.strip()) if rest.strip() else ""
        sep = gap if gap else " "
        out[idx] = f"{prefix}{label}{colon}{sep}{value_text}{tail}{line_eol or eol}"
        return out
    last = start
    for i in range(start, end):
        body, _ = _strip_eol(lines[i])
        if not _is_blank_or_comment(body):
            last = i
    new_line = " " * key_col + f"{key}: {value_text}" + eol
    if not out[last].endswith(("\n", "\r")):
        out[last] = out[last] + eol
    out.insert(last + 1, new_line)
    return out


def set_status(plan_path, task_id: str, status: str, started: str | None = None, finished: str | None = None) -> list[str]:
    path = Path(plan_path)
    data = read_yaml_file(path)
    if not isinstance(data, dict) or not isinstance(data.get("tasks"), list):
        raise PlanError(["Plan file does not contain a 'tasks' list"])
    raw_ids = [t.get("id") if isinstance(t, dict) else None for t in data["tasks"]]
    if task_id not in raw_ids:
        known = ", ".join(str(i) for i in raw_ids if i)
        raise PlanError([f"Task id '{task_id}' not found in plan (known IDs: {known})"])
    if "\n" in status or "\r" in status or not status.strip():
        raise PlanError(["Status string must be non-empty and cannot contain newline characters"])
    new_values: dict[str, str] = {"status": status}
    for key, raw in (("started", started), ("finished", finished)):
        if raw is not None:
            try:
                new_values[key] = tu.fmt_iso(tu.parse_iso(raw, f"--{key}"), preserve_offset=True)
            except tu.TimeError as exc:
                raise PlanError([str(exc)]) from None

    text = path.read_bytes().decode("utf-8")
    lines = _split_lines(text)
    try:
        blocks = _task_blocks(lines)
        target = None
        for start, end, key_col in blocks:
            if _task_id_of(lines, _key_lines(lines, start, end, key_col), key_col) == task_id:
                target = (start, end, key_col)
                break
        if target is None:
            raise LineEditError(f"Could not locate YAML block for task '{task_id}'")
        start, end, key_col = target
        for key, value in new_values.items():
            blocks = _task_blocks(lines)
            for b_start, b_end, b_col in blocks:
                if b_start == start:
                    end, key_col = b_end, b_col
                    break
            lines = _set_key_in_block(lines, start, end, key_col, key, _quote(value))
    except LineEditError as exc:
        raise PlanError([f"{exc} — file left unchanged"]) from None

    new_text = "".join(lines)
    try:
        after = yaml.safe_load(new_text)
    except yaml.YAMLError:
        raise PlanError(["Edited output failed YAML syntax check — file left unchanged"]) from None
    expected = copy.deepcopy(data)
    for t in expected["tasks"]:
        if isinstance(t, dict) and t.get("id") == task_id:
            t.update(new_values)
    if after != expected:
        raise PlanError(["Edited output mutated unintended fields — file left unchanged"])

    # Run full plan validation before writing so invalid edits (e.g., finished < started) are rejected cleanly.
    validated_plan, val_errors, _ = parse_plan(after, path)
    if validated_plan is None or val_errors:
        raise PlanError(val_errors or ["Updated plan failed schema validation — file left unchanged"])

    if new_text != text:
        _atomic_write_bytes(path, new_text.encode("utf-8"))
    return list(new_values)


def approve(plan_path) -> tuple[bool, float, float | None]:
    path = Path(plan_path)
    raw_before = read_yaml_file(path)
    plan = load_plan(path)
    mk = makespan_h(plan)
    if plan.approved_total_h is not None:
        return False, plan.approved_total_h, mk
    value = round(mk, 4)
    value_text = tu.fmt_num(value) if abs(value - round(value, 3)) < 1e-12 else f"{value:g}"
    text = path.read_bytes().decode("utf-8")
    lines = _split_lines(text)
    eol = _eol_of(lines)
    existing = None
    t0_idx = None
    for i, line in enumerate(lines):
        body, _ = _strip_eol(line)
        if re.match(r"^approved_total_h\s*:", body):
            existing = i
            break
        if t0_idx is None and re.match(r"^t0\s*:", body):
            t0_idx = i
    try:
        if existing is not None:
            body, line_eol = _strip_eol(lines[existing])
            m = re.match(r"^(approved_total_h\s*:)(\s*)(.*)$", body)
            if m is None:
                raise LineEditError("Malformed approved_total_h line")
            label_colon, gap, rest = m.group(1), m.group(2), m.group(3)
            _value_span_check(lines, existing, len(lines), 0)
            if rest.strip() and not rest.lstrip().startswith("#"):
                _token, tail = _split_value(rest)
            else:
                tail = (" " + rest.strip()) if rest.strip() else ""
            sep = gap if gap else " "
            lines[existing] = f"{label_colon}{sep}{value_text}{tail}{line_eol or eol}"
        else:
            insert_at = (t0_idx + 1) if t0_idx is not None else 1
            if insert_at - 1 >= 0 and insert_at - 1 < len(lines) and not lines[insert_at - 1].endswith(("\n", "\r")):
                lines[insert_at - 1] = lines[insert_at - 1] + eol
            lines.insert(min(insert_at, len(lines)), f"approved_total_h: {value_text}{eol}")
        new_text = "".join(lines)
        after = yaml.safe_load(new_text)
    except (LineEditError, yaml.YAMLError) as exc:
        raise PlanError([f"Failed to record approved_total_h safely ({exc}) — file left unchanged"]) from None

    expected = copy.deepcopy(raw_before)
    assert isinstance(expected, dict)
    expected["approved_total_h"] = float(value_text)
    if not isinstance(after, dict) or abs(float(after.get("approved_total_h", -1)) - value) > 1e-9:
        raise PlanError(["Failed to verify written approved_total_h value — file left unchanged"])
    after_cmp = dict(after)
    after_cmp["approved_total_h"] = float(after_cmp["approved_total_h"])
    if after_cmp != expected:
        raise PlanError(["Approval edit mutated unintended YAML fields — file left unchanged"])
    _atomic_write_bytes(path, new_text.encode("utf-8"))
    return True, value, mk


def _build_parser():
    parser = tu.make_parser(
        "python -m phase_kit.plan",
        "Validate phase plan YAML files, render Markdown schedule tables, update task statuses, and lock approved_total_h.",
        error_exit=1,
    )
    parser.add_argument("--policy", default=None, help="Path to phase policy YAML")
    parser.add_argument("--timezone", default=None, help="Display timezone (default: UTC or PK_TIMEZONE)")
    sub = parser.add_subparsers(dest="cmd", required=True, metavar="<command>")
    p_check = sub.add_parser("check", help="Validate plan syntax, task DAG, and duration estimates")
    p_check.add_argument("plan", help="Path to plan YAML")
    p_table = sub.add_parser("table", help="Render plan schedule and two-tier limits as a Markdown table")
    p_table.add_argument("plan", help="Path to plan YAML")
    p_table.add_argument("--now", default=None, help="Reference timestamp (ISO 8601)")
    p_write = sub.add_parser("write", help="Update table between plan-table markers inside PLAN.md")
    p_write.add_argument("plan", help="Path to plan YAML")
    p_write.add_argument("md", help="Path to target Markdown file")
    p_set = sub.add_parser("set-status", help="Update task status/started/finished preserving YAML comments")
    p_set.add_argument("plan", help="Path to plan YAML")
    p_set.add_argument("task_id", help="Target task ID")
    p_set.add_argument("status", help="New status string")
    p_set.add_argument("--started", default=None, help="Start timestamp (ISO 8601)")
    p_set.add_argument("--finished", default=None, help="Finish timestamp (ISO 8601)")
    p_app = sub.add_parser("approve", help="Lock approved_total_h to the current makespan")
    p_app.add_argument("plan", help="Path to plan YAML")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    try:
        pol = policy_mod.load_policy(args.policy)
        tz = tu.parse_timezone(args.timezone) if args.timezone else None
        if args.cmd == "check":
            plan = load_plan(args.plan)
            for w in plan.warnings:
                print(f"warning: {w}", file=sys.stderr)
            print(f"Check passed: {plan.bundle} ({len(plan.tasks)} tasks, total estimate {tu.fmt_hours(total_h(plan))})")
            return 0
        if args.cmd == "table":
            plan = load_plan(args.plan)
            for w in plan.warnings:
                print(f"warning: {w}", file=sys.stderr)
            out = render_table(plan, pol, tz=tz)
            if args.now:
                now = tu.parse_iso(args.now, "--now")
                out += "\n\n" + "\n".join(render_now_notes(plan, now, pol, tz=tz))
            print(out)
            return 0
        if args.cmd == "write":
            write_table(args.plan, args.md, pol, tz=tz)
            print(f"Updated Markdown table: {args.md}")
            return 0
        if args.cmd == "set-status":
            changed = set_status(args.plan, args.task_id, args.status, args.started, args.finished)
            print(f"Updated task {args.task_id} ({', '.join(changed)})")
            return 0
        if args.cmd == "approve":
            changed, val, _mk = approve(args.plan)
            msg = "Locked approval" if changed else "Already locked"
            print(f"{msg}: approved_total_h = {tu.fmt_hours(val)}")
            return 0
        return 1
    except (PlanError, tu.TimeError, policy_mod.PolicyError) as exc:
        if isinstance(exc, PlanError):
            for err in exc.errors:
                print(f"error: {err}", file=sys.stderr)
        else:
            print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
