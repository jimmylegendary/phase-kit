"""빌드 타임 SKILL.md 슬롯 합성기 및 바이트 동치 검증기.

원칙:
1. 런타임에 자식 SKILL.md가 부모 SKILL.md를 다시 읽게 하는 이중 로딩을 쓰지 않는다.
2. 부모 템플릿은 고유 id·version과 허용된 required_slots / optional_block_slots를 명시 선언한다.
3. 자식 slot YAML은 부모 id와 version을 고정(pin)하고, 선언된 slot만 채워 단일 표준 SKILL.md를 생성한다.
4. 재구성 동치 시험(--verify-against <원본 SKILL.md>)은 SHA-256 바이트 단위 100% 일치를 검증한다.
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

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_PARENT_TEMPLATE = ROOT / "skill_templates" / "parent_SKILL.md.tmpl"

_PARENT_HEADER_RE = re.compile(
    r"\A<!--\s*skill-parent:\s*id=([a-z0-9-]+)\s+version=([0-9]+\.[0-9]+\.[0-9]+)\s*-->\n"
    r"<!--\s*required-slots:\s*([a-z0-9_,\s]+)\s*-->\n"
    r"<!--\s*optional-block-slots:\s*([a-z0-9_,\s]*)\s*-->\n"
)
_INLINE_SLOT_RE = re.compile(r"\{\{slot:([a-z0-9_]+)\}\}")
_BLOCK_SLOT_LINE_RE = re.compile(r"^\{\{block_slot:([a-z0-9_]+)\}\}\n(?:\n)?", re.MULTILINE)
_ANY_LEFTOVER_RE = re.compile(r"\{\{(?:slot|block_slot):[a-z0-9_]+\}\}|<!--\s*(?:skill-parent|required-slots|optional-block-slots):")


class SkillBuildError(ValueError):
    """SKILL.md 슬롯 합성 또는 바이트 동치 검증 실패."""


@dataclass(frozen=True)
class ParentTemplate:
    path: Path
    template_id: str
    version: str
    required_slots: tuple[str, ...]
    optional_block_slots: tuple[str, ...]
    body: str


def parse_parent_template(path: str | Path | None = None) -> ParentTemplate:
    target = Path(path) if path is not None else DEFAULT_PARENT_TEMPLATE
    if not target.is_file():
        raise SkillBuildError(f"부모 템플릿 파일이 없습니다: {target}")
    raw = target.read_text(encoding="utf-8")
    m = _PARENT_HEADER_RE.match(raw)
    if not m:
        raise SkillBuildError(
            f"부모 템플릿({target}) 맨 위에 skill-parent(id/version), required-slots, optional-block-slots 선언 주석 3줄이 필요합니다"
        )
    tid, ver, req_csv, opt_csv = m.groups()
    req = tuple(s.strip() for s in req_csv.split(",") if s.strip())
    opt = tuple(s.strip() for s in opt_csv.split(",") if s.strip())
    if not req:
        raise SkillBuildError("부모 템플릿에 required-slots가 비었습니다")
    overlap = set(req) & set(opt)
    if overlap:
        raise SkillBuildError(f"부모 템플릿의 required-slots와 optional-block-slots가 겹칩니다: {sorted(overlap)}")

    body = raw[m.end():]
    used_inline = set(_INLINE_SLOT_RE.findall(body))
    used_blocks = set(_BLOCK_SLOT_LINE_RE.findall(body))
    if used_inline != set(req):
        missing_in_body = sorted(set(req) - used_inline)
        undeclared_in_body = sorted(used_inline - set(req))
        raise SkillBuildError(
            f"부모 템플릿 본문 인라인 slot 불일치 (선언만 됨={missing_in_body}, 미선언 사용={undeclared_in_body})"
        )
    if used_blocks != set(opt):
        missing_b = sorted(set(opt) - used_blocks)
        undeclared_b = sorted(used_blocks - set(opt))
        raise SkillBuildError(
            f"부모 템플릿 본문 block_slot 불일치 (선언만 됨={missing_b}, 미선언 사용={undeclared_b})"
        )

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
        raise SkillBuildError(f"자식 slot 파일이 없습니다: {target}")
    try:
        data = yaml.safe_load(target.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise SkillBuildError(f"자식 slot YAML 문법 오류({target}): {exc}") from exc
    if not isinstance(data, dict) or data.get("schema_version") != 1 or isinstance(data.get("schema_version"), bool):
        raise SkillBuildError(f"자식 slot 파일({target})에는 schema_version: 1 매핑이 필요합니다")
    return data


def build_skill_markdown(
    slots_path: str | Path,
    *,
    parent_path: str | Path | None = None,
) -> str:
    parent = parse_parent_template(parent_path)
    child = load_child_slots(slots_path)

    for key in set(child) - {"schema_version", "parent_id", "parent_version", "slots", "block_slots"}:
        raise SkillBuildError(f"자식 slot 파일에 알 수 없는 최상위 칸이 있습니다: {key}")

    if child.get("parent_id") != parent.template_id:
        raise SkillBuildError(
            f"부모 템플릿 ID 불일치: 자식={child.get('parent_id')!r}, 부모={parent.template_id!r}"
        )
    if child.get("parent_version") != parent.version:
        raise SkillBuildError(
            f"부모 템플릿 버전 고정(pin) 불일치: 자식={child.get('parent_version')!r}, 부모={parent.version!r}"
        )

    slots = child.get("slots")
    if not isinstance(slots, dict):
        raise SkillBuildError("자식 slot 파일의 slots는 매핑이어야 합니다")
    block_slots = child.get("block_slots") or {}
    if not isinstance(block_slots, dict):
        raise SkillBuildError("자식 slot 파일의 block_slots는 매핑이어야 합니다")

    unknown_inline = sorted(set(slots) - set(parent.required_slots))
    if unknown_inline:
        raise SkillBuildError(f"부모가 선언하지 않은 slot을 채울 수 없습니다: {unknown_inline}")
    missing_inline = sorted(set(parent.required_slots) - set(slots))
    if missing_inline:
        raise SkillBuildError(f"필수 slot이 누락되었습니다: {missing_inline}")
    for k, v in slots.items():
        if not isinstance(v, str):
            raise SkillBuildError(f"slot '{k}' 값은 문자열이어야 합니다 (받은 타입: {type(v).__name__})")

    unknown_blocks = sorted(set(block_slots) - set(parent.optional_block_slots))
    if unknown_blocks:
        raise SkillBuildError(f"부모가 선언하지 않은 block_slot을 채울 수 없습니다: {unknown_blocks}")
    for k, v in block_slots.items():
        if v is not None and not isinstance(v, str):
            raise SkillBuildError(f"block_slot '{k}' 값은 문자열 또는 null이어야 합니다")

    def replace_block(match: re.Match[str]) -> str:
        name = match.group(1)
        val = block_slots.get(name)
        if val is None or val == "":
            return ""
        has_trailing_blank = match.group(0).endswith("\n\n")
        cleaned = val.rstrip("\n")
        return cleaned + ("\n\n" if has_trailing_blank else "\n")

    rendered = _BLOCK_SLOT_LINE_RE.sub(replace_block, parent.body)
    rendered = _INLINE_SLOT_RE.sub(lambda m: slots[m.group(1)], rendered)

    if _ANY_LEFTOVER_RE.search(rendered):
        raise SkillBuildError("합성 결과에 미해석 slot 자리표 또는 부모 메타 주석이 남았습니다")
    if not rendered.endswith("\n"):
        rendered += "\n"
    return rendered


def verify_byte_parity(rendered: str, reference_path: str | Path) -> tuple[bool, str]:
    ref_file = Path(reference_path)
    if not ref_file.is_file():
        raise SkillBuildError(f"대조할 원본 SKILL.md 파일이 없습니다: {ref_file}")
    ref_bytes = ref_file.read_bytes()
    out_bytes = rendered.encode("utf-8")
    ref_sha = hashlib.sha256(ref_bytes).hexdigest()
    out_sha = hashlib.sha256(out_bytes).hexdigest()
    if out_bytes == ref_bytes:
        return True, f"바이트 동치 통과 ({len(out_bytes)} bytes, sha256={out_sha})"
    ref_lines = ref_bytes.decode("utf-8", errors="replace").splitlines(keepends=True)
    out_lines = rendered.splitlines(keepends=True)
    diff_msg = f"바이트 불일치: out={len(out_bytes)}B({out_sha[:12]}) != ref={len(ref_bytes)}B({ref_sha[:12]})"
    for idx, (ol, rl) in enumerate(zip(out_lines, ref_lines), 1):
        if ol != rl:
            diff_msg += f" | 첫 차이 {idx}행: out={ol!r} vs ref={rl!r}"
            break
    else:
        diff_msg += f" | 줄 수 차이: out={len(out_lines)} vs ref={len(ref_lines)}"
    return False, diff_msg


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="python -m phase_kit.skill_builder",
        description="부모 SKILL.md 템플릿과 자식 slot YAML을 빌드 타임 합성해 단일 SKILL.md로 내보낸다.",
    )
    ap.add_argument("slots", help="자식 skill_slots.yaml 경로")
    ap.add_argument("--parent", default=None, help="부모 템플릿 경로(기본: skill_templates/parent_SKILL.md.tmpl)")
    ap.add_argument("-o", "--output", default=None, help="출력 SKILL.md 경로(생략 시 stdout)")
    ap.add_argument("--verify-against", dest="verify_against", default=None, help="원본 SKILL.md와 바이트 단위 동치 검사")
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
        sys.stderr.write(f"오류: {exc}\n")
        return 1


if __name__ == "__main__":
    sys.exit(main())
