"""관리형 서브에이전트 워커(create_agent, notifyOnFinish: true) 실행자 어댑터.

- 비동기 완료 콜백(notifyOnFinish), 선택적 usage 조회 및 워커 라우팅(routing_policy)을 코어 밖 이 어댑터에 격리한다.
- 팩의 routing_policy가 None이면 어떠한 모델 금지·비율 규칙도 강제하지 않으며, 선언된 경우에만 메타데이터와 검증을 활성화한다.
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

from phase_kit import guards
from phase_kit.compiler import CompiledRoundIR
from phase_kit.executors.base import DispatchPlan, ExecutorAdapter, QuotaSnapshot


class ManagedWorkerAdapter(ExecutorAdapter):
    name = "managed-worker"

    def check_capacity(self, ir: CompiledRoundIR, *, live: bool = False) -> QuotaSnapshot:
        rp = ir.pack.routing_policy
        if rp is None or not rp.usage_check_cmd or not live:
            return QuotaSnapshot(
                pools={},
                source="routing_policy_unset" if rp is None else "dry_run",
            )
        cp = subprocess.run(rp.usage_check_cmd, shell=True, capture_output=True, text=True, timeout=15)
        if cp.returncode != 0:
            return QuotaSnapshot(pools={}, source=f"cmd_failed:{cp.returncode}")
        try:
            parsed = json.loads(cp.stdout)
            return QuotaSnapshot(pools=parsed if isinstance(parsed, dict) else {"items": parsed}, source="usage_live")
        except json.JSONDecodeError:
            return QuotaSnapshot(pools={}, source="invalid_json")

    def _routing_metadata(self, ir: CompiledRoundIR) -> dict[str, Any]:
        rp = ir.pack.routing_policy
        meta: dict[str, Any] = {
            "tool": "create_agent",
            "notifyOnFinish": True,
            "workspaceId": ir.target_workspace_id,
            "ownerAgentId": ir.target_agent_id,
        }
        if rp is not None:
            meta["routing_policy"] = {
                "usage_check_cmd": rp.usage_check_cmd,
                "forbidden_patterns": list(rp.forbidden_patterns),
                "allowed_pools": list(rp.allowed_pools),
                "min_pool_share": dict(rp.min_pool_share),
                "guidance": rp.guidance,
            }
        return meta

    def prepare_prereview(self, ir: CompiledRoundIR) -> DispatchPlan:
        spec = ir.spec
        profile = ir.profile
        works = [f"{guards.effective_repo_path(r)} ({r['name']})" for r in profile["repos"] if r["role"] == "work"]
        work_str = ", ".join(works) if works else "(작업 저장소 없음)"

        lines: list[str] = [
            '너는 "금붕어 사전 검토자"다. 구현 대화 맥락이 없다. 곧 관리형 하위 워커(notifyOnFinish: true)들이 받을 라운드 지시문을 읽고, 그대로 발주하면 막히거나 오판하거나 시간을 크게 버릴 곳을 미리 찾는 것이 임무다.',
            "파일은 하나도 고치지 않는다(읽기·grep·가벼운 확인 명령만 허용 — 시험 실행·컨테이너 기동·빌드·파일 쓰기 금지). 결과는 텍스트로만 반환하며 마스터가 라운드 폴더에 `goldfish-review.txt`로 보관한다. 15분 안에 끝낸다.",
            "",
            f"[검토 대상 라운드] {spec['meta']['name']} — {spec['meta']['description']}",
            f"- 프로필: {profile['name']} (runtime: {profile['runtime']}, status: {profile['status']})",
            f"- 원본 명세: {ir.spec_path}",
            f"- 기준 결정표: {spec.get('decisions_ref') or '(명세에 decisions_ref 없음 — 결정 표가 따로 있는지 전제 확인에 적는다)'}",
            f"- 기준 커밋: {spec.get('base_commit') or '(명세에 base_commit 없음)'}",
            f"- 작업 저장소: {work_str}",
            "",
            "[마스터 교훈 — 계획·사전 검토 기준 (audience: master)]",
        ]
        if ir.master_lessons:
            for les in ir.master_lessons:
                lines.append(f"- ({les['id']}) {les['rule']}")
        else:
            lines.append("- (해당 master 교훈 없음)")

        lines.extend([
            "",
            "[프로필 공통 규칙 및 에이전트 교훈 (COMMON — 모든 단위 워커에 주입됨, audience: agent 포함)]",
            ir.common,
            "",
            "[gate 공통 규칙 및 gate 전용 교훈 (audience: gate)]",
            ir.gate_common,
        ])
        if not ir.gate_lessons:
            lines.append("(추가 gate 전용 교훈 없음 — agent+gate 겸용 교훈은 위 COMMON 에 이미 포함됨)")

        if spec["prior"]:
            lines.extend(["", "[앞 단계 요약 (prior)]"])
            for p in spec["prior"]:
                lines.append(f"- {p['id']} ({p['verdict']}): {p['summary']}")

        if spec["facts"]:
            lines.extend(["", "[초기 운영 사실 (facts)]"])
            for f in spec["facts"]:
                lines.append(f"- {f['id']}: {f['text']}")

        lines.extend(["", f"[단위별 상세 명세 ({len(spec['units'])}개)]"])
        for u in spec["units"]:
            rcpt = ir.default_receipt_path(u["id"])
            lines.append(f"### 단위 {u['id']} — {u['title']} (기본 영수증: {rcpt})")
            lines.append("수용 기준:")
            for idx, item in enumerate(u["accept"], 1):
                lines.append(f"  ({idx}) {item}")
            lines.append("작업 지시:")
            lines.append(u["prompt"].strip())
            if u["smoke"]:
                lines.append("단위 smoke:")
                lines.append(u["smoke"].strip())
            lines.append("")

        lines.append(f"[라운드 끝 gate 목록 ({len(spec['gates'])}개)]")
        if spec["gates"]:
            for g in spec["gates"]:
                lines.append(
                    f"- {g['name']} (확인 항목 {'붙임' if g['with_checklist'] else '안 붙임'}, "
                    f"실패 시 {'멈춤' if g['stop_on_fail'] else '계속'}): {g['prompt'].strip()}"
                )
        else:
            lines.append("- (gate 없음)")

        lines.extend([
            "",
            "[찾을 것 — 우선순위 순]",
            "A. 막힘: 지시대로 실행하면 막히는 사실(없는 경로·파일·함수·옵션·시험 마커, 파일 소유권 충돌, 잠금 교착, 포트·자원 하한 충돌 등). 근거 file:line 명시.",
            "B. 넣을 사실·애매함: 워커가 다르게 해석할 문장, 성공·실패 판정 경계가 모호한 곳.",
            "C. 위험·시간 낭비: 같은 무거운 시험 중복 실행, 호스트 부하·저장소 오염(repo_dirty) 위험.",
            "D. 사소함·빠진 확인: gate나 마스터 직접 대조에서 추가로 볼 항목.",
            "",
            "[반환 형식 — 텍스트]",
            '`#번호 [A|B|C|D] 위치(단위 id·수용 번호 또는 gate 이름) — 문제 한 줄 / 근거(file:line) / 제안(지시문에 바로 넣을 한두 문장)`. 중요한 순서로 최대 15개, 마지막에 "전제 확인" 5~8줄(전제 → 맞음/틀림 + 근거). 한국어(코드 식별자·경로는 원문).',
        ])
        prompt = "\n".join(lines).rstrip() + "\n"
        return DispatchPlan(
            adapter=self.name,
            kind="prereview",
            round_name=spec["meta"]["name"],
            profile_name=profile["name"],
            prompt=prompt,
            target_workspace_id=ir.target_workspace_id,
            target_agent_id=ir.target_agent_id,
            metadata=self._routing_metadata(ir),
        )

    def prepare_unit(
        self,
        ir: CompiledRoundIR,
        unit_id: str,
        *,
        receipt_path: str | Path | None = None,
    ) -> DispatchPlan:
        spec = ir.spec
        profile = ir.profile
        matches = [u for u in spec["units"] if u["id"] == unit_id]
        if not matches:
            known = ", ".join(u["id"] for u in spec["units"])
            raise ValueError(f"단위 '{unit_id}'가 명세에 없습니다(있는 단위: {known})")
        unit = matches[0]
        rcpt = (
            guards.validate_receipt_path_outside_repos(receipt_path, profile)
            if receipt_path is not None
            else ir.default_receipt_path(unit_id)
        )

        lines: list[str] = [
            f"너는 라운드 `{spec['meta']['name']}`의 단위 `{unit['id']}` ({unit['title']}) 담당 관리형 워커다.",
            f"- 적용 프로필: `{profile['name']}` (runtime: `{profile['runtime']}`)",
            f"- 원본 명세: `{ir.spec_path}`",
        ]
        if spec.get("base_commit"):
            lines.append(f"- 기준 커밋(base_commit): `{spec['base_commit']}`")

        lines.extend(["", ir.common])

        if spec["prior"]:
            lines.extend(["", "[앞 단계 요약]"])
            for p in spec["prior"]:
                lines.append(f"- {p['id']} ({p['verdict']}): {p['summary']}")

        if spec["facts"]:
            lines.extend(["", "[운영 사실 — 앞 단계에서 확인된 사실]"])
            for f in spec["facts"]:
                lines.append(f"- {f['id']}: {f['text']}")

        lines.extend([
            "",
            f"[단위 작업 지시 — {unit['id']}: {unit['title']}]",
            unit["prompt"].strip(),
            "",
            "수용 기준(번호마다 req_map 한 줄로 검증 근거를 남긴다):",
        ])
        for idx, item in enumerate(unit["accept"], 1):
            lines.append(f"({idx}) {item}")

        if unit["smoke"]:
            lines.extend([
                "",
                f"[단위 독립 smoke 확인 — {unit['id']}]",
                unit["smoke"].strip(),
            ])

        lines.extend([
            "",
            "[영수증 JSON 저장 및 완료 보고 규칙 — notifyOnFinish: true]",
            f"- 영수증 JSON 출력 경로: `{rcpt}` (저장소 내부에는 임시·로그·영수증 파일을 절대 만들지 않는다).",
            f"- 작업을 마치면 `{rcpt}`에 UTF-8 JSON으로 다음 필드를 기록하라: "
            f'`round`("{spec["meta"]["name"]}"), `profile`("{profile["name"]}"), `unit_id`("{unit["id"]}"), '
            '`verdict`("done" | "partial" | "blocked"), `files`(변경·생성한 파일 목록), `commits`(생성한 커밋 SHA 목록), '
            '`req_map`("(1)".."(N)" 각 번호의 `item`·`status`·`evidence`), `commands`(실행한 시험·검증 명령과 통과 수), '
            '`evidence`(핵심 실증 수치 요약), `blockers`(막힘이 있으면 원인, 없으면 빈 목록), `summary`(한국어 3~6줄), '
            '`guide_delta`(다음 단위에 넘길 운영 사실, 없으면 빈 문자열).',
            "- 상위 마스터가 완료 알림(`notifyOnFinish: true`)으로 재진입해 영수증과 실제 산출물·커밋을 직접 대조하므로, "
            "영수증 기록을 확인한 뒤 핵심 결과만 간결히 보고하고 턴을 종료하라.",
        ])
        prompt = "\n".join(lines).rstrip() + "\n"
        return DispatchPlan(
            adapter=self.name,
            kind="unit",
            round_name=spec["meta"]["name"],
            profile_name=profile["name"],
            unit_id=unit_id,
            prompt=prompt,
            target_workspace_id=ir.target_workspace_id,
            target_agent_id=ir.target_agent_id,
            receipt_path=str(rcpt),
            metadata=self._routing_metadata(ir),
        )
