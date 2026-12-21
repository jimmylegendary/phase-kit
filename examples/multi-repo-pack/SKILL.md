---
name: acme-phase-ops
description: "Use when running multi-phase builds across Acme Core, Acme Gateway, and Acme Audit sessions under phase-kit rules."
---

# acme-phase-ops — Acme 3세션 phase·라운드 운영 (예제 파생 스킬)

`phase-kit` 부모 템플릿의 slot을 채워 빌드 타임에 단일 `SKILL.md`로 합성한 멀티레포 프로젝트 파생 스킬 예제다.

- **쓰는 때** — 여러 phase·task로 된 제품·문서·감사 작업을 계획·실행·감시·보고할 때. 3개 세션 프로필(`acme-core`, `acme-gateway`, `acme-audit`)을 `--pack examples/multi-repo-pack`으로 컴파일해 발주한다.
- **쓰지 않는 때:** 단일·사소한 작업(직접 처리), 이 절차가 필요 없는 일반 코딩.
- **도구 실행 환경:** `PK=<phase-kit 경로>`, `PACK=$PK/examples/multi-repo-pack`, `PY=$PK/.venv/bin/python`.

## Acme 3대 세션 역할 (합성 예제)

| 세션 | 워크스페이스 | 프로필 | 작업 범위(`role: work`) |
|---|---|---|---|
| **Acme Core** | `ws_acme_core` | `acme-core.yaml` | `/srv/acme/repos/acme-core` (`acme-contracts`는 승인 라운드에서만 승격) |
| **Acme Gateway** | `ws_acme_gateway` | `acme-gateway.yaml` | `/srv/acme/repos/acme-gateway` (운영 포트 `8080·8443` 건드리지 않음) |
| **Acme Audit** | `ws_acme_audit` | `acme-audit.yaml` | `/srv/acme/audit-ledger` (컨트롤 플레인 및 독립 감사) |

### 프로젝트 워커 라우팅 정책 (예제 Slot)

- `pack.yaml`의 `routing_policy`에 따라 `*deprecated-preview*` 모델 계열을 워커에서 제외하고 쿼터 확인 뒤 균형 배정한다.

### Acme 도메인 불변 가드레일 (예제 Slot)

- API 스키마 변경 시 반드시 `acme-contracts` 계약 검증을 함께 통과시켜야 한다(`ACME-1-schema-contract-sync`).

## 절차 (phase·라운드마다)

1. **계획.** 계획 YAML(예시 `examples/multi-repo-pack/sample-plan.yaml`)에 phase의 task를 적고 `$PY -m phase_kit.plan check <plan.yaml>` → `table`로 표와 한도를 확인해 사용자 승인을 받은 뒤 `plan approve <plan.yaml>`로 `approved_total_h`를 고정한다. 시각(`started`·`finished`)은 반드시 `date` 출력을 먼저 확인한 다음 명령에서 적는다(`L29`).
2. **결정표.** 조사·검토가 남긴 막힘과 정책 질문은 계획 문서의 "마스터 결정" 표로 모으고, 직전 판정 요청서의 남은 범위가 빠짐없이 task에 들어갔는지 한 줄씩 대조한다(`L30`).
3. **라운드 명세.** YAML로 작성한다(예시 `examples/multi-repo-pack/sample-round.yaml`). 수용 항목(`accept`)은 반드시 문자열 목록으로 적는다.
4. **금붕어 사전 검토 (필수).** 라운드 실행 전에 맥락 없는 검토자에게 지시문을 읽혀 `[A]` 막힘·`[B]` 넣을 사실·`[C]` 위험·`[D]` 사소함을 잡고 원문을 `goldfish-review.txt`로 남긴다.
- 사전 검토 프롬프트 생성:
  ```bash
  "$PY" -m phase_kit.compiler prereview "$PACK/sample-round.yaml" --pack "$PACK" -o /tmp/acme-r1/prereview.txt
  ```
5. **관리형 워커 실행 (`managed-worker`, `notifyOnFinish: true`).**
- 단위 프롬프트 생성 및 발주:
  ```bash
  "$PY" -m phase_kit.compiler unit-prompt "$PACK/sample-round.yaml" --pack "$PACK" --unit U1 \
    --receipt-path /tmp/acme-r1/U1-receipt.json -o /tmp/acme-r1/U1-prompt.txt
  ```
6. **감시·결과 대조·보고.** 시간 한도는 `$PY -m phase_kit.limits`로 계산한다(손 계산 금지). 보고 양식(`prompts/report_checkpoint.txt`·`prompts/report_milestone.txt`·`prompts/report_phase_end.txt`)은 `$PY -m phase_kit.render`로 채운다. 워커 주장만 믿지 않고 마스터가 실제 산출물·커밋·화면 캡처(`L28`)·계약 스키마 호환성(`ACME-1`)를 직접 확인한다.

## 시간 한도

| 한도 | 정의 | 넘으면 |
|---|---|---|
| phase 전체 | T0(승인 시각) + 승인 총 예상 + 24h. 재계획으로 늘지 않는다 | 모든 작업을 멈추고 원인 소명과 시간을 줄일 방법을 보고한다 |
| task 1단 경고 | 소요 × 1.5(최소 +30분), task 시작부터 잰다 | 마스터가 다시 계획하고 기록한 뒤 짧게 알린다 |
| task 2단 정지 | 소요 × 2(최소 +1h) | 그 task를 멈추고 보고한다. 승인 뒤 재개 |

- 승인 대기만 빼고(`approval_wait_h`), 계정 한도·호스트 부하·서버 기동 대기는 벽시계에 넣는다.

## 라운드 종료 시 5대 트리거 조건부 스킬/교훈 업데이트 규칙

라운드를 마칠 때마다 무조건 규칙을 늘리지 않는다. 아래 **5대 트리거** 중 하나 이상이 실제로 발생했을 때만 `examples/multi-repo-pack/lessons.yaml` 또는 `profiles/*.yaml`을 개정한다:

1. **① 사용자 교정 또는 반려:** 사용자가 작업 방향, 범위, 보고 방식, 판정 기준을 교정하거나 산출물을 반려했을 때.
2. **② 사후 발견된 측정·검증 사각지대:** 검증·gate·적대적 감사에서 이전 규칙이 놓친 착시·사각지대(예: 스키마 버전 불일치)가 드러났을 때.
3. **③ 한도 초과 또는 재작업:** 시간·메모리·디스크 한도를 넘겼거나 파일 소유권 충돌·전제 오류로 단위를 재작업했을 때.
4. **④ 스킬에 없어 즉석 판단한 반복 절차:** 시험 서버 포트 정리처럼 문서에 없어 즉석에서 판단했으나 다음 라운드에도 반복될 절차일 때.
5. **⑤ 운영 사실 변경:** 서비스 포트(`8080·8443`), 저장소 경로, 워크스페이스 ID 등 운영 정본 사실이 바뀌었을 때.

- **개정 수칙** — 새 교훈·규칙을 넣을 때는 기존 `lessons.yaml`·`profiles/*.yaml`의 중복 문장을 통합한다. 각 문자열은 줄바꿈·탭 없는 단일 행으로 적고 `$PK/scripts/check.sh` 전수 통과를 확인한 뒤 변경 파일만 명시적 경로로 커밋한다. 검수 뒤 변경 파일만 명시 경로로 커밋한다.

## 시험

`$PK/scripts/check.sh` — 전체 pytest를 실행해 실패·오류·skip·xfail·xpass가 모두 `0`일 때만 통과(exit 0)한다.
