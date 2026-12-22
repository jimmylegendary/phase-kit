"""Compile-time SKILL.md slot composer and SHA-256 byte-parity verifier.

Design principles:
1. Never double-load parent and child SKILL.md files at runtime.
2. The parent template explicitly declares its id, version, required-slots, and optional-block-slots.
3. Child slot YAML files pin parent_id + parent_version and fill only declared slots in a single pass
   (user slot values are never re-interpreted as template syntax).
4. Generated YAML front matter is escaped safely and verified via yaml.safe_load.
5. Parity verification (--verify-against <reference SKILL.md>) enforces 100% SHA-256 byte equality.
"""
from __future__ import annotations

import argparse
import hashlib
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from phase_kit import resources

_PARENT_HEADER_RE = re.compile(
    r"\A<!--\s*skill-parent:\s*id=([a-z0-9-]+)\s+version=([0-9]+\.[0-9]+\.[0-9]+)\s*-->\n"
    r"<!--\s*required-slots:\s*([a-z0-9_,\s]+)\s*-->\n"
    r"<!--\s*optional-block-slots:\s*([a-z0-9_,\s]*)\s*-->\n"
)
_INLINE_SLOT_RE = re.compile(r"\{\{slot:([a-z0-9_]+)\}\}")
_BLOCK_SLOT_LINE_RE = re.compile(r"^\{\{block_slot:([a-z0-9_]+)\}\}\n(?:\n)?", re.MULTILINE)
_COMBINED_SLOT_RE = re.compile(
    r"(?P<block_full>^\{\{block_slot:(?P<block>[a-z0-9_]+)\}\}\n(?:\n)?)|\{\{slot:(?P<inline>[a-z0-9_]+)\}\}",
    re.MULTILINE,
)
_TEMPLATE_LEFTOVER_RE = re.compile(
    r"\{\{(?:slot|block_slot):[^}]*\}\}|<!--\s*(?:skill-parent|required-slots|optional-block-slots):"
)
_SKILL_NAME_RE = re.compile(r"^[a-z0-9-]+$")
_FRONT_MATTER_RE = re.compile(r"\A---\n(.*?)\n---\n", re.DOTALL)


class SkillBuildError(ValueError):
    """Raised when SKILL.md slot composition, front-matter validation, or byte-parity verification fails."""


@dataclass(frozen=True)
class ParentTemplate:
    path: Path
    template_id: str
    version: str
    required_slots: tuple[str, ...]
    optional_block_slots: tuple[str, ...]
    body: str


def _escape_yaml_double_quoted(val: str) -> str:
    return (
        val.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\r", "\\r")
        .replace("\n", "\\n")
        .replace("\t", "\\t")
    )


def parse_parent_template(path: str | Path | None = None) -> ParentTemplate:
    target = Path(path) if path is not None else resources.builtin_path("skill_templates/parent_SKILL.md.tmpl")
    if not target.is_file():
        raise SkillBuildError(f"Parent template file not found: {target}")
    raw = target.read_text(encoding="utf-8")
    m = _PARENT_HEADER_RE.match(raw)
    if not m:
        raise SkillBuildError(
            f"Parent template ({target}) must start with 3 metadata comment lines: skill-parent (id/version), required-slots, and optional-block-slots"
        )
    tid, ver, req_csv, opt_csv = m.groups()
    req = tuple(s.strip() for s in req_csv.split(",") if s.strip())
    opt = tuple(s.strip() for s in opt_csv.split(",") if s.strip())
    if not req:
        raise SkillBuildError("Parent template required-slots list is empty")
    overlap = set(req) & set(opt)
    if overlap:
        raise SkillBuildError(f"Parent template required-slots and optional-block-slots overlap: {sorted(overlap)}")

    body = raw[m.end():]
    used_inline = set(_INLINE_SLOT_RE.findall(body))
    used_blocks = set(_BLOCK_SLOT_LINE_RE.findall(body))
    if used_inline != set(req):
        missing_in_body = sorted(set(req) - used_inline)
        undeclared_in_body = sorted(used_inline - set(req))
        raise SkillBuildError(
            f"Parent template inline slot mismatch (declared_but_unused={missing_in_body}, undeclared_in_body={undeclared_in_body})"
        )
    if used_blocks != set(opt):
        missing_b = sorted(set(opt) - used_blocks)
        undeclared_b = sorted(used_blocks - set(opt))
        raise SkillBuildError(
            f"Parent template block_slot mismatch (declared_but_unused={missing_b}, undeclared_in_body={undeclared_b})"
        )

    stripped_check = _COMBINED_SLOT_RE.sub("", body)
    if _TEMPLATE_LEFTOVER_RE.search(stripped_check):
        raise SkillBuildError("Parent template contains malformed slot tokens or duplicate metadata headers")

    return ParentTemplate(
        path=target.resolve(),
        template_id=tid,
        version=ver,
        required_slots=req,
        optional_block_slots=opt,
        body=body,
    )


def load_child_slots(path: str | Path) -> dict[str, Any]:
    target = Path(path)
    if not target.is_file():
        raise SkillBuildError(f"Child slot file not found: {target}")
    try:
        data = yaml.safe_load(target.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise SkillBuildError(f"Invalid YAML syntax in child slot file ({target}): {exc}") from exc
    if not isinstance(data, dict) or data.get("schema_version") != 1 or isinstance(data.get("schema_version"), bool):
        raise SkillBuildError(f"Child slot file ({target}) must be a mapping with schema_version: 1")
    return data


def _validate_front_matter(rendered: str, expected_name: str, expected_desc: str) -> None:
    m = _FRONT_MATTER_RE.match(rendered)
    if not m:
        raise SkillBuildError("Compiled SKILL.md is missing valid YAML front matter delimiters (---)")
    try:
        fm = yaml.safe_load(m.group(1))
    except yaml.YAMLError as exc:
        raise SkillBuildError(f"Compiled SKILL.md front matter is invalid YAML: {exc}") from exc
    if not isinstance(fm, dict):
        raise SkillBuildError("Compiled SKILL.md front matter must parse as a YAML mapping")
    if fm.get("name") != expected_name or fm.get("description") != expected_desc:
        raise SkillBuildError("Compiled SKILL.md front matter values did not round-trip cleanly")


def build_skill_markdown(
    slots_path: str | Path,
    *,
    parent_path: str | Path | None = None,
) -> str:
    parent = parse_parent_template(parent_path)
    child = load_child_slots(slots_path)

    for key in set(child) - {"schema_version", "parent_id", "parent_version", "slots", "block_slots"}:
        raise SkillBuildError(f"Unknown top-level key in child slot file: {key}")

    if child.get("parent_id") != parent.template_id:
        raise SkillBuildError(
            f"Parent template ID mismatch: child={child.get('parent_id')!r}, parent={parent.template_id!r}"
        )
    if child.get("parent_version") != parent.version:
        raise SkillBuildError(
            f"Parent template version pin mismatch: child={child.get('parent_version')!r}, parent={parent.version!r}"
        )

    slots = child.get("slots")
    if not isinstance(slots, dict):
        raise SkillBuildError("Child slot file 'slots' must be a mapping")
    block_slots = child.get("block_slots") or {}
    if not isinstance(block_slots, dict):
        raise SkillBuildError("Child slot file 'block_slots' must be a mapping")

    unknown_inline = sorted(set(slots) - set(parent.required_slots))
    if unknown_inline:
        raise SkillBuildError(f"Cannot populate undeclared slot(s): {unknown_inline}")
    missing_inline = sorted(set(parent.required_slots) - set(slots))
    if missing_inline:
        raise SkillBuildError(f"Missing required slot(s): {missing_inline}")
    for k, v in slots.items():
        if not isinstance(v, str):
            raise SkillBuildError(f"Slot '{k}' value must be a string (got {type(v).__name__})")

    if "skill_name" in slots and not _SKILL_NAME_RE.match(slots["skill_name"]):
        raise SkillBuildError(f"Slot 'skill_name' must match [a-z0-9-]+ (got {slots['skill_name']!r})")

    unknown_blocks = sorted(set(block_slots) - set(parent.optional_block_slots))
    if unknown_blocks:
        raise SkillBuildError(f"Cannot populate undeclared block_slot(s): {unknown_blocks}")
    for k, v in block_slots.items():
        if v is not None and not isinstance(v, str):
            raise SkillBuildError(f"block_slot '{k}' value must be a string or null")

    fm_end = 0
    fm_match = _FRONT_MATTER_RE.match(parent.body)
    if fm_match:
        fm_end = fm_match.end()

    def replace_one_pass(match: re.Match[str]) -> str:
        block_name = match.group("block")
        if block_name is not None:
            val = block_slots.get(block_name)
            if val is None or val == "":
                return ""
            has_trailing_blank = match.group("block_full").endswith("\n\n")
            cleaned = val.rstrip("\n")
            return cleaned + ("\n\n" if has_trailing_blank else "\n")
        inline_name = match.group("inline")
        assert inline_name is not None
        raw_val = slots[inline_name]
        if match.start() < fm_end and inline_name == "skill_description":
            return _escape_yaml_double_quoted(raw_val)
        return raw_val

    rendered = _COMBINED_SLOT_RE.sub(replace_one_pass, parent.body)
    if not rendered.endswith("\n"):
        rendered += "\n"
    if "skill_name" in slots and "skill_description" in slots and fm_match:
        _validate_front_matter(rendered, slots["skill_name"], slots["skill_description"])
    return rendered


def verify_byte_parity(rendered: str, reference_path: str | Path) -> tuple[bool, str]:
    ref_file = Path(reference_path)
    if not ref_file.is_file():
        raise SkillBuildError(f"Reference SKILL.md file not found: {ref_file}")
    ref_bytes = ref_file.read_bytes()
    out_bytes = rendered.encode("utf-8")
    ref_sha = hashlib.sha256(ref_bytes).hexdigest()
    out_sha = hashlib.sha256(out_bytes).hexdigest()
    if out_bytes == ref_bytes:
        return True, f"Byte parity verified ({len(out_bytes)} bytes, sha256={out_sha})"
    ref_lines = ref_bytes.decode("utf-8", errors="replace").splitlines(keepends=True)
    out_lines = rendered.splitlines(keepends=True)
    diff_msg = f"Byte parity mismatch: out={len(out_bytes)}B({out_sha[:12]}) != ref={len(ref_bytes)}B({ref_sha[:12]})"
    for idx, (ol, rl) in enumerate(zip(out_lines, ref_lines), 1):
        if ol != rl:
            diff_msg += f" | first difference at line {idx}: out={ol!r} vs ref={rl!r}"
            break
    else:
        diff_msg += f" | line count differs: out={len(out_lines)} vs ref={len(ref_lines)}"
    return False, diff_msg


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="python -m phase_kit.skill_builder",
        description="Compile a version-pinned parent SKILL.md template and child slot YAML into a single standalone SKILL.md.",
    )
    ap.add_argument("slots", help="Path to child skill_slots.yaml")
    ap.add_argument("--parent", default=None, help="Path to parent template (default: skill_templates/parent_SKILL.md.tmpl)")
    ap.add_argument("-o", "--output", default=None, help="Output SKILL.md path (defaults to stdout)")
    ap.add_argument("--verify-against", dest="verify_against", default=None, help="Verify SHA-256 byte-exact parity against an existing SKILL.md")
    args = ap.parse_args(argv)
    try:
        rendered = build_skill_markdown(args.slots, parent_path=args.parent)
        if args.verify_against:
            ok, msg = verify_byte_parity(rendered, args.verify_against)
            if not ok:
                raise SkillBuildError(msg)
            sys.stderr.write(f"{msg}\n")
        if args.output:
            out_p = Path(args.output)
            out_p.parent.mkdir(parents=True, exist_ok=True)
            out_p.write_bytes(rendered.encode("utf-8"))
        else:
            sys.stdout.write(rendered)
        return 0
    except SkillBuildError as exc:
        sys.stderr.write(f"error: {exc}\n")
        return 1


if __name__ == "__main__":
    sys.exit(main())
