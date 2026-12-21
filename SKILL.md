---
name: phase-kit
description: "Use when planning, pre-reviewing, dispatching, verifying, and reporting multi-phase work across single or multiple repositories and sessions with policy packs, ownership boundaries (work/read_only/forbidden repos and write_scope paths), goldfish no-context review, and pluggable executor adapters (managed-worker, standing-worker, workflow-js, local-bench, harness-bundle). Triggers: 계획 세워, 예상 시간·한도, 한도 넘었나, 금붕어 사전 검토, 라운드 돌려, 계획 기준 표로 보고, phase 승인."
---

# phase-kit — 범용 멀티 세션·멀티 레포 phase·라운드 운영

기본 phase 정책 팩([default-phase-policy.yaml](./policies/default-phase-policy.yaml))과 프로젝트별 팩(`pack.yaml`·`profiles/*.yaml`·`lessons/*.yaml`)을 결합해 실행자 중립 IR로 컴파일하고, 선택한 실행자 어댑터(`ExecutorAdapter`)로 발주·검증·보고하는 범용 작업 운영 스킬이다.

- **쓰는 때** — 여러 phase·task로 된 제품·문서·감사 작업을 계획·실행·감시·보고할 때. 발주는 `ExecutorAdapter` 인터페이스(`managed-worker`, `standing-worker`, `workflow-js`, `local-bench`, `harness-bundle`)를 통해 실행자 중립적으로 수행한다.
- **쓰지 않는 때:** 단일·사소한 작업(직접 처리), 이 절차가 필요 없는 일반 코딩.
- **도구 실행 환경:** `PK=<phase-kit 저장소 경로>`, `PY=$PK/.venv/bin/python`(`cd $PK` 뒤 `-m`으로 실행).

## 프로젝트 팩(`pack.yaml`)과 멀티 세션·멀티 레포 경계

| 계층 | 파일 | 역할 |
|---|---|---|
| **정책 팩** | [default-phase-policy.yaml](./policies/default-phase-policy.yaml) | 시간 한도(`+24h`, `1.5x` 경고, `2x` 정지), 금붕어 4분류 검토, 재검증 차단 정지, 5대 트리거 규칙 정의 |
| **프로젝트 팩** | `<pack>/pack.yaml` · `profiles/*.yaml` · `lessons/*.yaml` | 역할별 세션(`session`), 저장소 소유권(`work`/`read_only`/`forbidden`), 공유 레포 경로 소유권(`write_scope` longest-prefix 우선), 공개 저장소 가드(`visibility: public`), 선택적 워커 라우팅 정책 선언 |
| **실행자 어댑터** | [base.py](./phase_kit/executors/base.py) | `CompiledRoundIR`과 `ReceiptContract`를 받아 `managed-worker`·`standing-worker`·`workflow-js`·`local-bench`·`harness-bundle` 중 지정된 실행자로 발주 |

- 멀티 세션 프로젝트에서는 컨트롤 플레인(Supervisor/리더)이 대상 저장소 또는 `write_scope` 경로를 소유한 역할 프로필의 워크스페이스로 단위를 라우팅한다(`L38`, `L45`).
- 워커 모델 선택·쿼터 분배 규칙은 코어에서 강제하지 않고 비워 두며(`routing_policy: null`), 필요한 프로젝트만 `pack.yaml`에 선언한다.

## 절차 (phase·라운드마다)

1. **계획.** 계획 YAML(스키마 `schema_version: 1`)에 phase의 task를 적고 `$PY -m phase_kit.plan check <plan.yaml>` → `table`로 표와 한도를 확인해 사용자 승인을 받은 뒤 `plan approve <plan.yaml>`로 `approved_total_h`를 고정한다. 시각(`started`·`finished`)은 반드시 `date` 출력을 먼저 확인한 다음 명령에서 적는다(`L29`).
2. **결정표.** 조사·검토가 남긴 막힘과 정책 질문은 계획 문서의 "마스터 결정" 표로 모으고, 직전 판정 요청서의 남은 범위가 빠짐없이 task에 들어갔는지 한 줄씩 대조한다(`L30`).
3. **라운드 명세.** YAML로 작성한다(`meta`·`profile`·`units`·`gates` 포함). 수용 항목(`accept`)은 반드시 문자열 목록으로 적는다.
4. **금붕어 사전 검토 (필수).** 라운드 실행 전에 맥락 없는 검토자에게 지시문을 읽혀 `[A]` 막힘·`[B]` 넣을 사실·`[C]` 위험·`[D]` 사소함을 잡고 원문을 `goldfish-review.txt`로 남긴다.
- 선택한 실행자 어댑터로 사전 검토 프롬프트를 생성해 읽기 전용 검토 워커에 전달한다:
  ```bash
  cd "$PK"
  "$PY" -m phase_kit.compiler prereview /abs/round.yaml --pack /abs/pack -o /tmp/<round>/prereview-prompt.txt
  ```
  검토 결과의 `[A]·[B]`를 명세와 결정표에 반영한다.
5. **실행자 어댑터 발주 및 영수증 검증 (`ExecutorAdapter`).**
- 단위별 워커 프롬프트와 발주 계획을 어댑터로 생성한다(기본 `managed-worker`, 로컬 검증 시 `local-bench`):
  ```bash
  cd "$PK"
  "$PY" -m phase_kit.compiler unit-prompt /abs/round.yaml --pack /abs/pack --unit <ID> \
    --adapter managed-worker --receipt-path /tmp/<round>/<ID>-receipt.json -o /tmp/<round>/<ID>-prompt.txt
  ```
- 완료 후 영수증 JSON(`/tmp/<round>/<ID>-receipt.json`), 커밋 SHA, 시험 통과 수, 소유권 경계(`phase_kit.guards`)를 리더가 직접 검증한 뒤 다음 적격 단위를 시작한다.
6. **감시·결과 대조·보고.** 시간 한도는 `$PY -m phase_kit.limits`로 계산한다(손 계산 금지). 보고 양식([report_checkpoint.txt](./prompts/report_checkpoint.txt)·[report_milestone.txt](./prompts/report_milestone.txt)·[report_phase_end.txt](./prompts/report_phase_end.txt))은 `$PY -m phase_kit.render`로 채운다. 워커 주장만 믿지 않고 마스터가 실제 산출물·커밋·화면 캡처(`L28`)·소유권 무결성(`write_scope`·`repo_dirty`)를 직접 확인한다.

## 시간 한도

| 한도 | 정의 | 넘으면 |
|---|---|---|
| phase 전체 | T0(승인 시각) + 승인 총 예상 + 24h. 재계획으로 늘지 않는다 | 모든 작업을 멈추고 원인 소명과 시간을 줄일 방법을 보고한다 |
| task 1단 경고 | 소요 × 1.5(최소 +30분), task 시작부터 잰다 | 마스터가 다시 계획하고 기록한 뒤 짧게 알린다 |
| task 2단 정지 | 소요 × 2(최소 +1h) | 그 task를 멈추고 보고한다. 승인 뒤 재개 |

- 승인 대기만 빼고(`approval_wait_h`), 계정 한도·호스트 부하·서버 기동 대기는 벽시계에 넣는다.

## 실행자 어댑터 확장 (`managed-worker` · `standing-worker` · `workflow-js` · `local-bench` · `harness-bundle`)

- `managed-worker`: 비동기 완료 알림(`notifyOnFinish: true`) 기반 관리형 서브에이전트 워커 프롬프트 및 발주 메타데이터를 생성한다.
- `standing-worker`: 상시 워커 sidecar와 외부 제어 스크립트(`pack.yaml`의 `standing_worker`)용 불변 해시 매니페스트·수용 분리 계약을 생성한다.
- `workflow-js`: [round-engine.js](./phase_kit/executors/round-engine.js) 템플릿으로 JS 워크플로를 생성하고 감싼 `node --check`(`Date` 금지)를 수행한다.
- `local-bench` / `harness-bundle`: 로컬 합성 멀티레포 고장주입 벤치를 실행하거나, 외부 하니스 CLI 연동용 표준 번들(`phase-kit-round-bundle/v1`)을 내보내고 기록된 라운드 재생 결과를 비교한다.

## 라운드 종료 시 5대 트리거 조건부 스킬/교훈 업데이트 규칙

라운드를 마칠 때마다 무조건 규칙을 늘리지 않는다. 아래 **5대 트리거** 중 하나 이상이 실제로 발생했을 때만 프로젝트 팩의 `lessons/*.yaml`·`profiles/*.yaml`(또는 범용 규칙이면 [core.yaml](./lessons/core.yaml))을 개정한다:

1. **① 사용자 교정 또는 반려:** 사용자가 작업 방향, 범위, 보고 방식, 판정 기준을 교정하거나 산출물을 반려했을 때.
2. **② 사후 발견된 측정·검증 사각지대:** 검증·gate·적대적 감사에서 이전 규칙이 놓친 착시·사각지대가 드러났을 때.
3. **③ 한도 초과 또는 재작업:** 시간·메모리·디스크 한도를 넘겼거나 파일 소유권 충돌·전제 오류로 단위를 재작업했을 때.
4. **④ 스킬에 없어 즉석 판단한 반복 절차:** 운영 반영이나 환경 점검처럼 문서에 없어 즉석에서 판단했으나 다음 라운드에도 반복될 절차일 때.
5. **⑤ 운영 사실 변경:** 서비스 포트, 정준 저장소·브랜치, 세션 ID, 소유 경로(`write_scope`) 등 운영 정본 사실이 바뀌었을 때.

- **개정 수칙** — 새 교훈·규칙을 넣을 때는 기존 `lessons/*.yaml`·`profiles/*.yaml`의 중복 문장을 통합한다. 각 문자열은 줄바꿈·탭 없는 단일 행으로 적고 `$PK/scripts/check.sh` 전수 통과를 확인한 뒤 변경 파일만 명시적 경로로 커밋한다. 리더의 독립 검수 뒤 승인된 범위에서 원격 브랜치 동기화 여부를 확인한다.

## 시험

`$PK/scripts/check.sh` — 전체 pytest를 실행해 실패·오류·skip·xfail·xpass가 모두 `0`일 때만 통과(exit 0)한다.
