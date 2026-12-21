"""워크플로·실행 기록 판독 및 task/묶음 시간 한도·재검증 차단 판정 도구."""
from __future__ import annotations

import glob
import json
import os
import re
import sys
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from phase_kit import limits
from phase_kit import plan as plan_mod
from phase_kit import policy as policy_mod
from phase_kit import timeutil as tu

STALE_MIN_DEFAULT = 30.0
EXIT_OK, EXIT_WARN, EXIT_STOP, EXIT_INPUT = 0, 1, 2, 3
_EXIT = {limits.OK: EXIT_OK, limits.WARN: EXIT_WARN, limits.STOP: EXIT_STOP}

INTERRUPT_PREFIX = "[Request interrupted"
LIMIT_NEEDLE = "hit your"
_TS_RE = re.compile(rb'"timestamp"\s*:\s*"(\d{4}-\d\d-\d\dT[0-9:.]+(?:Z|[+-]\d\d:\d\d))"')
_BLOB_RE = re.compile(rb'^\{\s*"type"\s*:\s*"api-request-blob"')
_RESET_RE = re.compile(r"resets?\s+(.+?)\s*$")
_LIMIT_KIND_RE = re.compile(r"hit your ([\w-]+) limit")
LATER_AGENT_SLACK_S = 60.0

DEFAULT_RUN_ROOTS = ("~/.claude", "~/.claude-accounts/*")


class InputError(Exception):
    """입력 오류(종료 코드 3)."""


@dataclass
class Marker:
    kind: str
    at: datetime
    text: str
    reset: str | None = None
    limit_kind: str | None = None

    def to_json(self) -> dict:
        out = {"kind": self.kind, "at": tu.fmt_iso_kst(self.at), "text": self.text}
        if self.kind == "limit":
            out["reset"] = self.reset
            out["limit_kind"] = self.limit_kind
        return out


@dataclass
class AgentScan:
    file_found: bool = False
    first: datetime | None = None
    last: datetime | None = None
    last_any: datetime | None = None
    count: int = 0
    markers: list[Marker] = field(default_factory=list)


@dataclass
class Agent:
    agent_id: str
    label: str
    stage: str | None
    unit: str
    model: str | None
    phase: str | None
    start: datetime | None
    end: datetime | None
    minutes: float | None
    state: str
    result: dict | None
    has_result: bool
    markers: list[Marker]
    failed: bool = False
    superseded: bool = False
    key: str | None = None

    def to_json(self) -> dict:
        return {
            "agent_id": self.agent_id, "label": self.label, "stage": self.stage, "unit": self.unit,
            "model": self.model,
            "start": tu.fmt_iso_kst(self.start) if self.start else None,
            "end": tu.fmt_iso_kst(self.end) if self.end else None,
            "minutes": self.minutes, "state": self.state, "result": self.result,
            "markers": [m.to_json() for m in self.markers],
            "failed": self.failed, "superseded": self.superseded,
        }


@dataclass
class Run:
    run_id: str
    run_dir: Path
    agents: list[Agent]
    last_record_at: datetime | None
    idle_min: float | None
    alive: bool
    finished: bool

    def to_json(self) -> dict:
        return {
            "run_id": self.run_id, "run_dir": str(self.run_dir),
            "last_record_at": tu.fmt_iso_kst(self.last_record_at) if self.last_record_at else None,
            "idle_min": self.idle_min, "alive": self.alive, "finished": self.finished,
            "agents": [a.to_json() for a in self.agents],
        }


@dataclass
class TaskStatus:
    id: str
    title: str
    hours: float
    start: datetime | None
    end: datetime | None
    elapsed_h: float | None
    warn_at_h: float
    stop_at_h: float
    judgement: str | None
    labels: list[str]
    phase: str
    closed: bool
    wait_h: float

    def to_json(self) -> dict:
        return {
            "id": self.id, "hours": self.hours,
            "start": tu.fmt_iso_kst(self.start) if self.start else None,
            "elapsed_h": round(self.elapsed_h, 3) if self.elapsed_h is not None else None,
            "warn_at_h": self.warn_at_h, "stop_at_h": self.stop_at_h,
            "judgement": self.judgement, "labels": self.labels,
            "title": self.title, "end": tu.fmt_iso_kst(self.end) if self.end else None,
            "state": self.phase, "closed": self.closed, "wait_h": self.wait_h,
        }


@dataclass
class Report:
    now: datetime
    runs: list[Run]
    tasks: list[TaskStatus]
    bundle: limits.BundleLimit | None
    bundle_approved: bool
    anomalies: list[str]
    verdict: str
    reasons: list[str]

    def to_json(self) -> dict:
        bundle = None
        if self.bundle is not None:
            b = self.bundle
            bundle = {
                "t0": tu.fmt_iso_kst(b.t0), "total_h": b.total_h,
                "deadline": tu.fmt_iso_kst(b.deadline), "judgement": b.judgement,
                "expected_done": tu.fmt_iso_kst(b.expected_done), "elapsed_h": round(b.elapsed_h, 3),
                "approved": self.bundle_approved, "wait_h": b.approval_wait_h,
            }
        return {
            "now": tu.fmt_iso_kst(self.now),
            "runs": [r.to_json() for r in self.runs],
            "tasks": [t.to_json() for t in self.tasks],
            "bundle": bundle,
            "anomalies": self.anomalies,
            "verdict": self.verdict,
        }


def split_label(label: str) -> tuple[str | None, str]:
    if ":" in label:
        stage, unit = label.split(":", 1)
        return stage, unit
    return None, label


def _parse_ts(raw: bytes | str) -> datetime | None:
    text = raw.decode("ascii", "ignore") if isinstance(raw, bytes) else raw
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo is not None else None


def _text_blocks(content) -> list[str]:
    if isinstance(content, str):
        return [content]
    out = []
    if isinstance(content, list):
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text" and isinstance(block.get("text"), str):
                out.append(block["text"])
    return out


def detect_marker(record: dict, at: datetime) -> Marker | None:
    message = record.get("message") if isinstance(record.get("message"), dict) else {}
    rtype = record.get("type")
    if rtype == "user":
        for text in _text_blocks(message.get("content")):
            if text.startswith(INTERRUPT_PREFIX):
                return Marker("interrupted", at, text[:200])
        return None
    if rtype == "assistant":
        flagged = (record.get("isApiErrorMessage") is True
                   or record.get("apiError") == "usage_limit_reached"
                   or message.get("model") == "<synthetic>")
        if not flagged:
            return None
        for text in _text_blocks(message.get("content")):
            if LIMIT_NEEDLE in text:
                reset = _RESET_RE.search(text)
                kind = _LIMIT_KIND_RE.search(text)
                return Marker("limit", at, text[:200], reset.group(1) if reset else None, kind.group(1) if kind else None)
    return None


def scan_agent_file(path: Path, now: datetime) -> AgentScan:
    scan = AgentScan()
    try:
        handle = path.open("rb")
    except OSError:
        return scan
    scan.file_found = True
    with handle:
        for raw in handle:
            raw = raw.strip()
            if not raw or not raw.startswith(b"{") or not raw.endswith(b"}") or _BLOB_RE.match(raw):
                continue
            found = _TS_RE.findall(raw)
            record = None
            stamp = _parse_ts(found[0]) if len(found) == 1 else None
            candidate = (INTERRUPT_PREFIX.encode() in raw) or (LIMIT_NEEDLE.encode() in raw)
            if len(found) > 1 or candidate:
                try:
                    record = json.loads(raw)
                except ValueError:
                    continue
                if not isinstance(record, dict):
                    continue
                if len(found) != 1 or stamp is None:
                    top = record.get("timestamp")
                    stamp = _parse_ts(top) if isinstance(top, str) else stamp
            if stamp is None:
                continue
            if scan.last_any is None or stamp > scan.last_any:
                scan.last_any = stamp
            if stamp > now:
                continue
            scan.count += 1
            if scan.first is None or stamp < scan.first:
                scan.first = stamp
            if scan.last is None or stamp > scan.last:
                scan.last = stamp
            if candidate and record is not None:
                marker = detect_marker(record, stamp)
                if marker is not None:
                    scan.markers.append(marker)
    return scan


@dataclass
class Journal:
    started: list[dict] = field(default_factory=list)
    results: dict[str, dict] = field(default_factory=dict)
    failed: set[str] = field(default_factory=set)


def read_journal(path: Path) -> Journal:
    journal = Journal()
    seen: set[str] = set()
    try:
        data = path.read_bytes()
    except OSError:
        return journal
    for raw in data.split(b"\n"):
        raw = raw.strip()
        if not raw:
            continue
        try:
            record = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(record, dict):
            continue
        kind = record.get("type")
        agent_id = record.get("agentId")
        if not isinstance(agent_id, str):
            continue
        if kind == "started" and agent_id not in seen:
            seen.add(agent_id)
            journal.started.append(record)
        elif kind == "result":
            journal.results[agent_id] = record
        elif kind == "failed":
            journal.failed.add(agent_id)
    return journal


def summarize_result(result) -> dict | None:
    if isinstance(result, str):
        return {"kind": "text", "chars": len(result)}
    if not isinstance(result, dict):
        return None

    def count(value):
        if isinstance(value, list):
            return len(value)
        return value if isinstance(value, int) and not isinstance(value, bool) else 0

    if isinstance(result.get("subtasks"), list) and "refuted" not in result:
        return {"kind": "plan", "trivial": bool(result.get("trivial")), "subtasks": len(result["subtasks"])}
    if "refuted" in result:
        return {"kind": "verify", "refuted": bool(result["refuted"]), "blocking": count(result.get("blocking")),
                "decision_request": count(result.get("decision_request")), "unverified": count(result.get("unverified"))}
    if "passed" in result and "issues" in result:
        return {"kind": "check", "passed": bool(result["passed"]), "issues": count(result.get("issues"))}
    if "budget_exceeded" in result or ("runs" in result and "req_map" not in result):
        return {"kind": "smoke", "verdict": result.get("verdict"), "budget_exceeded": result.get("budget_exceeded"),
                "runs": count(result.get("runs"))}
    if "req_map" in result or "commits" in result or "verdict" in result:
        out: dict = {"kind": "impl", "verdict": result.get("verdict")}
        req_map = result.get("req_map")
        if isinstance(req_map, list):
            out["req_done"] = sum(1 for r in req_map if isinstance(r, dict) and r.get("status") == "done")
            out["req_total"] = len(req_map)
        if "commits" in result:
            out["commits"] = count(result.get("commits"))
        return out
    return {"kind": "other"}


def _read_meta(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _classify(scan: AgentScan, journal_result: dict | None, failed: bool, now: datetime, stale_min: float) -> tuple[str, bool]:
    ended_by_now = scan.last_any is None or scan.last_any <= now
    has_result = journal_result is not None and ended_by_now
    is_failed = failed and ended_by_now and not has_result
    limit = next((m for m in scan.markers if m.kind == "limit"), None)
    interrupted = next((m for m in scan.markers if m.kind == "interrupted"), None)
    if has_result:
        if journal_result.get("result") is None:
            if limit:
                return "limit", True
            if interrupted:
                return "interrupted", True
            return "no_result", True
        return "done", True
    if limit:
        return "limit", False
    if interrupted:
        return "interrupted", False
    if is_failed:
        return "no_result", False
    if scan.last is not None and (now - scan.last).total_seconds() / 60.0 > stale_min:
        return "stale", False
    return "running", False


def build_run(run_dir: Path, now: datetime, stale_min: float) -> Run:
    journal = read_journal(run_dir / "journal.jsonl")
    results = journal.results
    entries: list[tuple[str, dict]] = [(s["agentId"], s) for s in journal.started]
    known = {aid for aid, _ in entries}
    for meta_file in sorted(run_dir.glob("agent-*.meta.json")):
        aid = meta_file.name[len("agent-"):-len(".meta.json")]
        if aid not in known:
            entries.append((aid, {}))
            known.add(aid)
    agents: list[Agent] = []
    for aid, entry in entries:
        scan = scan_agent_file(run_dir / f"agent-{aid}.jsonl", now)
        if scan.file_found and scan.first is None:
            continue
        meta = _read_meta(run_dir / f"agent-{aid}.meta.json")
        label = entry.get("label") or meta.get("description") or aid
        stage, unit = split_label(label)
        journal_result = results.get(aid)
        failed = aid in journal.failed and journal_result is None
        state, has_result = _classify(scan, journal_result, failed, now, stale_min)
        result = summarize_result(journal_result.get("result")) if (has_result and journal_result) else None
        end = scan.last
        minutes = round((end - scan.first).total_seconds() / 60.0, 1) if (scan.first and end) else None
        agents.append(Agent(
            agent_id=aid, label=label, stage=stage, unit=unit,
            model=meta.get("model") if isinstance(meta.get("model"), str) else None,
            phase=entry.get("phase") or meta.get("workflowPhase"),
            start=scan.first, end=end, minutes=minutes, state=state, result=result,
            has_result=has_result, markers=scan.markers,
            failed=failed and state == "no_result",
            key=entry.get("key") if isinstance(entry.get("key"), str) else None,
        ))
    for i, agent in enumerate(agents):
        retried = any((agent.key is not None and other.key == agent.key) or other.label == agent.label
                      for other in agents[i + 1:])
        agent.superseded = retried and agent.state != "done"
    lasts = [a.end for a in agents if a.end is not None]
    last_record = max(lasts) if lasts else None
    idle = round((now - last_record).total_seconds() / 60.0, 1) if last_record else None
    current = [a for a in agents if not a.superseded]
    return Run(
        run_id=run_dir.name, run_dir=run_dir, agents=agents, last_record_at=last_record, idle_min=idle,
        alive=any(a.state == "running" for a in current),
        finished=bool(current) and all(a.has_result for a in current),
    )


def run_roots() -> list[str]:
    env = os.environ.get("PK_RUN_ROOTS") or os.environ.get("PO_RUN_ROOTS")
    if env:
        return [r for r in env.split(os.pathsep) if r.strip()]
    return list(DEFAULT_RUN_ROOTS)


def _looks_like_run_dir(path: Path) -> bool:
    return path.is_dir() and ((path / "journal.jsonl").exists() or any(path.glob("agent-*.jsonl")))


def find_run(spec: str, base_dir: Path | None = None) -> Path:
    tried: list[Path] = []
    raw = Path(spec).expanduser()
    candidates = [raw] if raw.is_absolute() else ([base_dir / raw] if base_dir else []) + [Path.cwd() / raw]
    for cand in candidates:
        tried.append(cand)
        if _looks_like_run_dir(cand):
            return cand
    if os.sep in spec or spec.startswith(("~", ".")):
        raise InputError(f"run 기록 폴더를 찾을 수 없습니다: {spec} (찾아본 곳: {', '.join(str(t) for t in tried)})")
    roots = run_roots()
    matches: list[Path] = []
    for root in roots:
        pattern = os.path.join(os.path.expanduser(root), "projects", "*", "*", "subagents", "workflows", spec)
        matches.extend(Path(m) for m in glob.glob(pattern) if _looks_like_run_dir(Path(m)))
    if not matches:
        raise InputError(f"run id '{spec}'를 찾을 수 없습니다 (찾은 뿌리: {', '.join(roots)})")
    matches.sort(key=lambda p: ((p / "journal.jsonl").stat().st_mtime if (p / "journal.jsonl").exists() else 0), reverse=True)
    return matches[0]


def _hhmm(dt: datetime | None) -> str:
    return tu.fmt_human(dt)


def evaluate_tasks(plan: plan_mod.Plan, runs: list[Run], now: datetime, pol: policy_mod.PhasePolicy | None = None) -> list[TaskStatus]:
    sched = {s.task.id: s for s in plan_mod.compute_schedule(plan, pol)}
    matched: dict[str, list[Agent]] = {t.id: [] for t in plan.tasks}
    owner: dict[int, str] = {}
    for run in runs:
        for agent in run.agents:
            for task in plan.tasks:
                if agent.unit in task.units or agent.label in task.units:
                    matched[task.id].append(agent)
                    if not agent.superseded:
                        owner[id(agent)] = task.id
                    break
    run_of = {id(a): r for r in runs for a in r.agents}
    out: list[TaskStatus] = []
    for task in plan.tasks:
        s = sched[task.id]
        every = matched[task.id]
        agents = [a for a in every if not a.superseded]
        plan_started = task.started if (task.started is not None and task.started <= now) else None
        starts = [a.start for a in every if a.start is not None] + ([plan_started] if plan_started else [])
        start = min(starts) if starts else None
        end: datetime | None = None
        closed = False
        if task.finished is not None and task.finished <= now and start is not None:
            end = task.finished
            closed = True
        elif agents and all(a.state == "done" for a in agents):
            last_end = max(a.end for a in agents if a.end is not None)
            runs_done = all(run_of[id(a)].finished for a in agents)
            others = [other for run in runs for other in run.agents
                      if id(other) in owner and owner[id(other)] != task.id]
            later = any(other.start is not None and (other.start - last_end).total_seconds() >= -LATER_AGENT_SLACK_S
                        for other in others)
            parallel_running = any(other.state == "running" for other in others)
            if runs_done or later or parallel_running:
                end = last_end
        elapsed: float | None = None
        judgement: str | None = None
        phase = "before"
        if start is not None:
            phase = "finished" if end is not None else "running"
            raw_elapsed = tu.hours_between(start, end if end is not None else now)
            elapsed = raw_elapsed - task.approval_wait_h
            judgement = limits.judge_task(task.hours, raw_elapsed, task.approval_wait_h, pol)
        out.append(TaskStatus(
            id=task.id, title=task.title, hours=task.hours, start=start, end=end, elapsed_h=elapsed,
            warn_at_h=s.warn_at_h, stop_at_h=s.stop_at_h, judgement=judgement,
            labels=[a.label for a in agents], phase=phase, closed=closed, wait_h=task.approval_wait_h))
    return out


def collect_anomalies(runs: list[Run], now: datetime, stale_min: float) -> list[str]:
    multi = len(runs) > 1
    out: list[str] = []
    for run in runs:
        prefix = f"[run {run.run_id}] " if multi else ""
        current = [a for a in run.agents if not a.superseded]
        last_reverify: dict[str, Agent] = {}
        for a in current:
            if a.stage == "reverify" and a.state == "done" and a.result and a.result.get("kind") == "verify":
                prev = last_reverify.get(a.unit)
                if prev is None or (a.start is not None and (prev.start is None or a.start >= prev.start)):
                    last_reverify[a.unit] = a
        for a in current:
            marker = next((m for m in a.markers if m.kind == a.state), None)
            if a.state == "interrupted" and marker:
                out.append(f"{prefix}중단 표시: {a.label} — \"{marker.text}\" ({_hhmm(marker.at)})")
            elif a.state == "limit" and marker:
                reset = f" — 재설정: {marker.reset}" if marker.reset else ""
                out.append(f"{prefix}한도 도달: {a.label} — \"{marker.text}\" ({_hhmm(marker.at)}){reset}")
            elif a.state == "stale":
                idle = (now - a.end).total_seconds() / 60.0 if a.end else 0.0
                out.append(f"{prefix}기록 멈춤(stale): {a.label} — 결과 없이 마지막 기록 {_hhmm(a.end)} 뒤 {idle:.0f}분째 조용합니다 (기준 {stale_min:g}분)")
            elif a.state == "no_result" and a.failed:
                out.append(f"{prefix}결과 없음(no_result): {a.label} — journal에 실패(failed)로 적혔고 구조화 결과가 없습니다")
            elif a.state == "no_result":
                out.append(f"{prefix}결과 없음(no_result): {a.label} — journal에 result 줄은 있으나 구조화 결과가 null입니다")
            if a is last_reverify.get(a.unit) and a.result and a.result.get("blocking", 0):
                out.append(f"{prefix}재검증 차단 {a.result['blocking']}건 남음({a.unit}) — 다음 단계 시작 금지 대상")
    return out


def evaluate(runs: list[Run], plan: plan_mod.Plan | None, now: datetime, stale_min: float, pol: policy_mod.PhasePolicy | None = None) -> Report:
    tasks: list[TaskStatus] = []
    bundle = None
    approved = False
    if plan is not None:
        tasks = evaluate_tasks(plan, runs, now, pol)
        bundle = plan_mod.bundle_limit(plan, now, pol)
        approved = plan.approved_total_h is not None
    anomalies = collect_anomalies(runs, now, stale_min)
    level = limits.OK
    reasons: list[str] = []
    if anomalies:
        level = limits.STOP
        reasons.append(f"이상 {len(anomalies)}건")
    for t in tasks:
        if t.judgement in (limits.WARN, limits.STOP) and not t.closed:
            level = limits.worst(level, t.judgement)
            word = "2단 정지" if t.judgement == limits.STOP else "1단 경고"
            reasons.append(f"task {t.id} {word}")
    if bundle is not None and bundle.judgement != limits.OK:
        level = limits.worst(level, bundle.judgement)
        reasons.append("묶음 전체 한도 넘김" if bundle.judgement == limits.STOP else "묶음 예상 완료 넘김")
    return Report(now=now, runs=runs, tasks=tasks, bundle=bundle, bundle_approved=approved,
                  anomalies=anomalies, verdict=level, reasons=reasons)


def _build_parser():
    parser = tu.make_parser(
        "python -m phase_kit.status",
        "실행 기록을 읽어 에이전트 상태·task 한도·묶음 한도를 판정한다. 종료 코드: 0 ok, 1 warn, 2 stop/이상, 3 입력 오류.",
        error_exit=EXIT_INPUT,
    )
    parser.add_argument("runs", nargs="*", metavar="run", help="run 기록 폴더 경로 또는 run id")
    parser.add_argument("--plan", default=None, help="계획 YAML")
    parser.add_argument("--policy", default=None, help="정책 팩 YAML")
    parser.add_argument("--now", default=None, help="기준 시각(ISO 8601)")
    parser.add_argument("--stale-min", type=float, default=STALE_MIN_DEFAULT, help="stale 판정 분(기본 30)")
    parser.add_argument("--json", action="store_true", help="JSON 출력")
    return parser


def run_status(args) -> tuple[Report, float]:
    pol = policy_mod.load_policy(args.policy)
    now = tu.parse_iso(args.now, "--now") if args.now else tu.now_utc()
    if args.stale_min < 0:
        raise InputError("--stale-min은 0 이상이어야 합니다")
    plan = None
    base_dir = None
    if args.plan:
        try:
            plan = plan_mod.load_plan(args.plan)
        except plan_mod.PlanError as exc:
            raise InputError("계획 파일 오류: " + "; ".join(exc.errors)) from None
        base_dir = Path(args.plan).resolve().parent
    specs = list(args.runs)
    if not specs and plan is not None:
        specs = list(plan.current_runs)
    if not specs and plan is None:
        raise InputError("run 인자도 --plan도 없습니다")
    dirs: list[Path] = []
    for spec in specs:
        run_dir = find_run(spec, base_dir if not args.runs else None)
        if run_dir not in dirs:
            dirs.append(run_dir)
    runs = [build_run(d, now, args.stale_min) for d in dirs]
    return evaluate(runs, plan, now, args.stale_min, pol), args.stale_min


def main(argv: list[str] | None = None) -> int:
    try:
        args = _build_parser().parse_args(argv)
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else EXIT_INPUT
    try:
        report, _stale = run_status(args)
    except (InputError, tu.TimeError, policy_mod.PolicyError) as exc:
        print(f"입력 오류: {exc}", file=sys.stderr)
        return EXIT_INPUT
    except Exception as exc:
        print(f"status 내부 오류: {type(exc).__name__}: {exc}", file=sys.stderr)
        return EXIT_INPUT
    if args.json:
        print(json.dumps(report.to_json(), ensure_ascii=False, indent=2))
    else:
        print(f"판정: {report.verdict} (" + (", ".join(report.reasons) if report.reasons else "이상 없음") + ")")
    return _EXIT[report.verdict]


if __name__ == "__main__":
    sys.exit(main())
