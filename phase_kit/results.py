"""Workflow and round result JSON summarizer CLI."""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

EXIT_OK = 0
EXIT_INPUT = 3
RESULT_KEYS = ("reviews", "decisions", "gateChecklist", "notes", "facts", "stopped", "gates")
_ITEM_PAREN = re.compile(r"\((\d+)\)")
_ITEM_LEAD = re.compile(r"^\s*(\d+)")
_COMMIT = re.compile(r"^\s*([0-9a-fA-F]{7,40})\b")


class InputError(Exception):
    """Raised when the input JSON file cannot be parsed as a valid round result (exit code 3)."""


def _list(x: Any) -> list:
    return x if isinstance(x, list) else []


def _dict(x: Any) -> dict | None:
    return x if isinstance(x, dict) else None


def _text(x: Any) -> str:
    if x is None:
        return ""
    return x if isinstance(x, str) else json.dumps(x, ensure_ascii=False)


def item_key(x: Any) -> str:
    s = _text(x)
    m = _ITEM_PAREN.search(s) or _ITEM_LEAD.match(s)
    return f"({m.group(1)})" if m else s.strip()


def commit_id(c: Any) -> str:
    s = _text(c).strip()
    m = _COMMIT.match(s)
    return m.group(1) if m else s


def merge_commits(*lists: Any) -> list[str]:
    out: list[str] = []
    for lst in lists:
        for c in _list(lst):
            cid = commit_id(c)
            if cid and cid not in out:
                out.append(cid)
    return out


def _acceptance(*req_maps: Any) -> dict | None:
    items: dict[str, str] = {}
    seen_any = False
    for rm in req_maps:
        for r in _list(rm):
            d = _dict(r)
            if d is None:
                continue
            seen_any = True
            st = d.get("status")
            items[item_key(d.get("item"))] = st if isinstance(st, str) else "unknown"
    if not seen_any:
        return None
    return {
        "done": sum(1 for s in items.values() if s == "done"),
        "total": len(items),
        "open": [{"item": k, "status": s} for k, s in items.items() if s != "done"],
    }


def summarize(data: Any, source: str | None = None) -> dict:
    if not isinstance(data, dict):
        raise InputError("Top-level JSON value must be an object")
    wrapper, result = (data, data["result"]) if "result" in data else ({}, data)
    if isinstance(result, str):
        try:
            result = json.loads(result)
        except ValueError as exc:
            raise InputError("'result' field is not valid JSON") from exc
    if not isinstance(result, dict) or not any(k in result for k in RESULT_KEYS):
        raise InputError("Unrecognized round result JSON structure")

    units = []
    cautions = []
    for rv in _list(result.get("reviews")):
        d = _dict(rv)
        if not d:
            continue
        impl, cont, v, repair, reverify, smoke = (_dict(d.get(k)) for k in ("impl", "cont", "v", "repair", "reverify", "smoke"))
        uid = _text(d.get("id")) or "(missing-id)"
        rv_blocking = len(_list((reverify or {}).get("blocking"))) if reverify else 0
        if rv_blocking > 0:
            cautions.append({"kind": "reverify_blocking", "unit": uid, "count": rv_blocking})
        if smoke and smoke.get("verdict") != "pass":
            cautions.append({"kind": "smoke_verdict", "unit": uid, "verdict": smoke.get("verdict")})
        units.append({
            "id": uid,
            "verdict": (impl or {}).get("verdict"),
            "commits": merge_commits((impl or {}).get("commits"), (cont or {}).get("commits"), (repair or {}).get("commits")),
            "acceptance": _acceptance((impl or {}).get("req_map"), (cont or {}).get("req_map"), (repair or {}).get("req_map")),
            "reverify_blocking": rv_blocking if reverify else None,
            "smoke_verdict": (smoke or {}).get("verdict") if smoke else None,
        })

    if result.get("stopped"):
        cautions.append({"kind": "stopped", "text": _text(result["stopped"])})

    gates = []
    raw_gates = _dict(result.get("gates")) or {}
    for gname, gval in raw_gates.items():
        gd = _dict(gval)
        verdict = (gd or {}).get("verdict") if gd else None
        if gd is None or verdict != "pass":
            cautions.append({"kind": "gate_issue", "gate": gname, "verdict": verdict})
        gates.append({"name": gname, "present": gd is not None, "verdict": verdict})

    return {
        "source": source,
        "title": wrapper.get("summary"),
        "stopped": result.get("stopped"),
        "cautions": cautions,
        "units": units,
        "gates": gates,
        "decisions": [_text(x) for x in _list(result.get("decisions"))],
        "gate_checklist": list(dict.fromkeys(_text(x).strip() for x in _list(result.get("gateChecklist")))),
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="python -m phase_kit.results",
        description="Parse and summarize round/workflow result JSON files.",
    )
    ap.add_argument("path", help="Path to result JSON file")
    ap.add_argument("--json", action="store_true", help="Emit JSON summary")
    args = ap.parse_args(argv)
    try:
        raw = json.loads(Path(args.path).read_text(encoding="utf-8-sig"))
        s = summarize(raw, source=args.path)
    except (OSError, ValueError, InputError) as exc:
        sys.stderr.write(f"error: {exc}\n")
        return EXIT_INPUT
    if args.json:
        sys.stdout.write(json.dumps(s, ensure_ascii=False, indent=2) + "\n")
    else:
        sys.stdout.write(f"# Result Summary ({len(s['units'])} units, {len(s['cautions'])} cautions)\n")
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
