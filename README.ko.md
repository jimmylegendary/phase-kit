<div align="center">

<img src="./assets/hero-banner.svg" alt="phase-kit — 범용 멀티세션·멀티레포 Phase 오케스트레이션 스킬 및 컴파일러" width="100%"/>

<br/>

<!-- 언어 선택 배너 (Language Switcher Banner) -->
<p align="center">
  <a href="./README.md"><img src="https://img.shields.io/badge/Language-English_(Default)-1E293B?style=for-the-badge" alt="English (Default)"/></a>
  <a href="./README.ko.md"><img src="https://img.shields.io/badge/%EC%96%B8%EC%96%B4-%ED%95%9C%EA%B5%AD%EC%96%B4_(Korean)-0284C7?style=for-the-badge" alt="한국어 (Korean)"/></a>
</p>

<!-- 검증 및 런타임 상태 배지 (Validation & Runtime Status Badges) -->
<p align="center">
  <a href="https://github.com/jimmylegendary/phase-kit/actions/workflows/ci.yml"><img src="https://github.com/jimmylegendary/phase-kit/actions/workflows/ci.yml/badge.svg" alt="Validation Gate"/></a>
  <a href="./phase_kit/bench.py"><img src="https://img.shields.io/badge/Fault_Bench-8%2F8_Passing-10B981" alt="Fault-Injection Benchmark 8/8 Passing"/></a>
  <a href="./phase_kit/skill_builder.py"><img src="https://img.shields.io/badge/Slot_Build-SHA--256_Parity-38BDF8" alt="SKILL.md Slot Build SHA-256 Parity"/></a>
  <a href="./tests/test_public_hygiene.py"><img src="https://img.shields.io/badge/Public_Hygiene-Zero--Leak_Gate-6366F1" alt="Public Hygiene Zero-Leak Gate"/></a>
  <a href="./pyproject.toml"><img src="https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white" alt="Python 3.11+"/></a>
  <a href="./phase_kit/executors/round-engine.js"><img src="https://img.shields.io/badge/Node.js-22%2B-339933?logo=nodedotjs&logoColor=white" alt="Node.js 22+"/></a>
  <a href="./LICENSE"><img src="https://img.shields.io/badge/License-MIT-F59E0B" alt="MIT License"/></a>
</p>

<p align="center">
  <a href="#-왜-phase-kit인가">왜 phase-kit인가?</a> •
  <a href="#-시스템-아키텍처">아키텍처</a> •
  <a href="#-5대-핵심-기둥">핵심 기둥</a> •
  <a href="#-빠른-시작-quick-start">빠른 시작</a> •
  <a href="#-프로젝트별-상속-및-커스터마이징-3단계">프로젝트 상속 가이드</a> •
  <a href="#-8대-고장주입fault-injection-벤치마크">고장주입 벤치마크</a> •
  <a href="#-cli-레퍼런스">CLI 레퍼런스</a>
</p>

</div>

---

**`phase-kit`** 은 **여러 세션과 다중 저장소(Multi-Session · Multi-Repository)** 에 걸쳐 동작하는 AI 코딩 에이전트를 위한 **프로젝트 독립적(Project-Agnostic) Phase 오케스트레이션 스킬 및 결정론적 라운드 컴파일러**입니다.

점진적 해상도 계획, 재계획에도 흔들리지 않는 2단 시간 한도, 무맥락("금붕어") 사전 검토, 저장소·하위 경로 소유권 경계, 실행 후 6종 실증 Git 감사 등 **범용 운영 규율 코어**를 **프로젝트 고유 토폴로지**와 완전히 분리했습니다. 각 프로젝트는 코어를 포크하지 않고 선언형 **프로젝트 팩(Project Pack)** 과 빌드 타임 **`SKILL.md` 슬롯 합성(Slot Composition)** 만으로 자체 오케스트레이션 스킬을 파생해 사용할 수 있습니다.

> [!TIP]
> **AI 코딩 에이전트에 바로 연결하려면?** 범용 운영 절차 본문인 [`SKILL.md`](./SKILL.md)를 에이전트에 읽히거나, [`skill_templates/parent_SKILL.md.tmpl`](./skill_templates/parent_SKILL.md.tmpl)과 프로젝트별 `skill_slots.yaml`을 `python -m phase_kit.skill_builder`로 합성해 단일 파생 `SKILL.md`를 생성하세요.

---

## ✨ 왜 `phase-kit`인가?

작업이 단일 저장소를 넘어 여러 세션과 레포로 확장되면 AI 에이전트 루프는 늘 비슷한 지점에서 무너집니다. 재계획 때마다 마감 한도가 슬그머니 늘어나고, 병렬 워커가 다른 세션 소유의 레포나 공유 디렉터리를 침범하며, 존재하지 않는 커밋 SHA나 더러워진 워킹트리를 두고 `"완료"`라고 보고합니다.

| 기존 비정형 에이전트 루프의 고질적 실패 | `phase-kit`의 결정론적 해결 방식 |
|---|---|
| **재계획 시 마감 무한 연장** — 태스크 시간을 다시 잡을 때마다 전체 Phase 마감도 함께 밀림 | **`approved_total_h` 불변 고정** — 승인 시점의 `T0 + approved_total_h + 24h`를 잠그고, 태스크별 `1.5x` 경고·`2x` 정지를 자동 판정 |
| **맥락 오염 자가 검토** — 계획을 짠 세션이 암묵적 전제를 놓친 채 그대로 워커에 발주 | **무맥락("금붕어") 사전 검토** — 사전 맥락이 없는 검토자가 `[A\|B\|C\|D]` 4등급으로 결함을 분류하고, `reverify` 차단 잔존 시 후속 파이프라인 즉시 정지 |
| **세션 간 저장소·경로 충돌** — 병렬 워커가 타 세션 레포나 모노레포 공용 폴더를 임의 수정 | **통합 소유권 스키마** — 레포별 `work \| read_only \| forbidden` 역할과 공유 레포 내 **최장 접두사(`longest-prefix`) `write_scope`** 강제 |
| **검증 없는 완료 보고** — 추적 안 된 임시 파일, 허위 커밋 SHA, 로컬 경로 유출 상태로 완료 주장 | **6종 실증 Git 감사** — 저장소 외부 영수증 JSON, 실제 `HEAD`, `git status --porcelain`, 변경 경로, 커밋 실재 여부, 공개 레포 유출을 코드로 직접 대조 |
| **`SKILL.md` 복붙 분화와 이중 로딩** — 프로젝트마다 스킬을 복사해 규칙이 어긋나거나 부모·자식 이중 로딩으로 토큰 낭비 | **빌드 타임 슬롯 합성** — 버전 고정 부모 템플릿 + 자식 `skill_slots.yaml`을 단일 `SKILL.md`로 합성하고 `SHA-256` 바이트 동치로 검증 |

---

## 🏗 시스템 아키텍처

<div align="center">
  <img src="./assets/architecture.svg" alt="phase-kit 4단계 컴파일 아키텍처 및 6종 실증 감사 파이프라인" width="100%"/>
</div>

`phase-kit`은 4가지 선언형 입력을 실행자 중립 중간 표현(`CompiledRoundIR`)으로 낮춘 뒤, 실행이 끝날 때마다 외부 영수증과 실제 Git 워킹트리를 대조해 다음 단계 진입 여부를 판정합니다.

1. **선언형 입력 계층 (Declarative Inputs)**
   - **정책 팩** ([`policies/default-phase-policy.yaml`](./policies/default-phase-policy.yaml)) — 2단 시간 예산(`1.5x`/`2x`/`+24h`), 금붕어 검토 심각도 규칙, 5대 교훈 진화 트리거 정의.
   - **프로젝트 팩** (`pack.yaml`, `profiles/*.yaml`, `lessons.yaml`) — 세션별 역할, 레포 소유권, `write_scope` 하위 경로 경계, 선택적 워커 라우팅 정책 선언.
   - **SKILL 슬롯 템플릿** ([`skill_templates/parent_SKILL.md.tmpl`](./skill_templates/parent_SKILL.md.tmpl) + `skill_slots.yaml`) — 런타임 이중 로딩 없이 단일 표준 `SKILL.md`로 빌드 타임 합성.
   - **Phase 계획 및 라운드 명세** (`plan.yaml` + `round.yaml`) — 승인된 태스크 의존 그래프, 단위별 수용 기준(Acceptance Criteria), 스모크·게이트 명령.
2. **컴파일러 및 정적 검증기 (`phase_kit.*`)**: 의존성 사이클, 소유권 임시 승격(`authorized_work_repos` 대 `disallowed_work_overrides`)을 검증하고 `CompiledRoundIR` 및 `ReceiptContract`를 생성합니다.
3. **플러그형 실행자 어댑터 (`phase_kit.executors`)**: 특정 에이전트 하네스에 종속되지 않고 프롬프트, 발주 계획, 래핑된 Node.js 워크플로, 재생 가능한 `phase-kit-round-bundle/v1` 번들을 출력합니다.
4. **6종 실증 감사 게이트 (`phase_kit.guards`)**: 단위 실행 직후 Git 워킹트리와 외부 영수증을 독립 감사하여 통과 시에만 후속 단위와 게이트를 엽니다.

---

## 🛡 5대 핵심 기둥

### 1. 분리된 정책 팩과 불변 2단 시간 한도 (`1.5x` / `2x` / `+24h`)
[`policies/default-phase-policy.yaml`](./policies/default-phase-policy.yaml)에 선언되며 `phase_kit.plan` 및 `phase_kit.limits`가 결정론적으로 판정합니다.
- **태스크 1단 한도 (`warn`)**: `max(예상 시간 × 1.5, 예상 시간 + 0.5h)` — 돌고 있는 작업을 죽이지 않고 범위 분할·상태 점검을 경고합니다.
- **태스크 2단 한도 (`stop`)**: `max(예상 시간 × 2.0, 예상 시간 + 1.0h)` — 즉시 정지 후 원인 분석 및 재계획으로 전환합니다.
- **불변 Phase 전체 한도 (`stop`)**: `T0 + approved_total_h + 24h`. `python -m phase_kit.plan approve`로 승인 총합(`approved_total_h`)을 한 번 고정하면, 이후 중간 재계획에서 개별 태스크 시간을 늘려도 전체 마감 기준선은 절대 늘어나지 않습니다(`B08`).

### 2. 무맥락("금붕어") 사전 검토 및 재검증 차단 게이트
워커 발주 전 `compiler prereview`가 사전 맥락이 전혀 없는 새 검토자용 프롬프트를 생성합니다.
- **`[A]` 즉시 차단** (실행 즉시 막히거나 소유권 위반) · **`[B]` 해석 분기** (워커마다 다르게 구현할 모호성) · **`[C]` 낭비·위험** · **`[D]` 사소한 편집**.
- 모든 `[A]`·`[B]` 지적은 즉시 반영 가능한 교체 문안을 포함해야 하며, 실행 후에도 해소되지 않은 `reverify` 차단 항목이 1건이라도 남으면 후속 단위와 게이트 진입을 자동으로 멈춥니다(`B07`).

### 3. 멀티세션 다중 저장소 & 공유 모노레포 소유권 경계
`phase_kit.schema`와 `phase_kit.guards`는 **멀티레포**와 **공유 모노레포**를 하나의 일관된 모델로 보호합니다.
- **저장소 역할(`role`)**: 프로필별로 각 레포를 `work`, `read_only`, `forbidden` 중 하나로 지정합니다.
- **통제된 임시 승격**: 라운드 명세의 `authorized_work_repos`로 `read_only` 레포를 해당 라운드에 한해 승격할 수 있으나, 팩의 `disallowed_work_overrides` 글롭에 묶인 보호 레포는 승격 자체가 거부됩니다.
- **최장 접두사(`longest-prefix`) `write_scope`**: 여러 세션이 하나의 저장소를 공유할 때 하위 경로 접두사(`docs/core/` 대 `docs/service/` 등)로 소유권을 나누며, 중첩 경로는 가장 긴 접두사 규칙으로 결정론적 판정을 내립니다(`B03`).
- **공개 저장소(`visibility: public`) 유출 차단**: 호스트 홈 경로(`/home/<user>`, `/Users/<user>`), 사설·CGNAT IP 대역, 시크릿 토큰 및 팩 지정 금지 문자열이 파일이나 커밋에 포함되면 즉시 차단합니다(`B04`).

### 4. 빌드 타임 `SKILL.md` 슬롯 상속 (런타임 이중 로딩 제로)
자식 스킬이 부모 스킬을 런타임에 다시 읽게 하면 컨텍스트 토큰이 두 배로 들고 규칙 충돌이 생깁니다.
- 부모 템플릿([`skill_templates/parent_SKILL.md.tmpl`](./skill_templates/parent_SKILL.md.tmpl))이 `template_id`·`version`을 고정하고 `required-slots`와 `optional-block-slots`만 열어 둡니다.
- 자식 프로젝트는 `skill_slots.yaml`에 선언된 슬롯만 채워 빌드 타임에 **단일 표준 `SKILL.md`** 로 내보내며, `--verify-against` 플래그로 `SHA-256` 바이트 단위 동치를 검증합니다.

### 5. 5종 플러그형 실행자 어댑터와 6종 실증 Git 감사
범용 코어의 워커 모델 라우팅 제한은 기본값 `null`(제한 없음)이며, 필요한 프로젝트만 `pack.yaml`의 `routing_policy`로 선택 적용합니다.

| 어댑터 이름 | 실행 방식 및 감사 연동 |
|---|---|
| `managed-worker` | 완료 알림(`notifyOnFinish`) 기반 관리형 워커 프롬프트·발주 메타데이터 생성 (`phase_kit.audit snapshot` / `verify`로 후속 단위 잠금 해제) |
| `standing-worker` | `worker_verdict`와 `root_acceptance`를 분리한 SHA-256 매니페스트 생성 후 `phase_kit.audit verify`로 독립 수용 |
| `workflow-js` | `prepare_round`(전체 라운드) 및 `prepare_unit`(단일 단위) Node.js 워크플로 스크립트 생성, 어휘 단위 시각(`Date`) 검사 및 결정론적 수용/재검증 집행 |
| `local-bench` | 격리된 로컬 Git 저장소에서 `begin_unit -> 워커 -> verify_and_accept_unit -> 실제 pytest 게이트` 전 과정을 인프로세스로 실증 실행 |
| `harness-bundle` | 실행 의미 전체를 보존한 `phase-kit-round-bundle/v1` 번들 내보내기 및 독립 감사 실행 간 `compare_recorded_round` 재생 동치 검증 |

모든 단위의 최종 수용 여부는 워커 자기보고가 아닌 `phase_kit.audit`(`ExecutorAdapter.begin_unit` -> 워커 실행 -> `ExecutorAdapter.verify_and_accept_unit`)의 **6종 실증 감사**로 결정됩니다:
1. **외부 영수증 계약 검증** (심볼릭 링크 우회를 차단한 저장소 외부 정규 절대 경로, 이전 시도 영수증 재사용 차단, 엄격한 필드 타입, 배열·객체형 `req_map` 고유성 검증)
2. **`read_only` / `forbidden` 불변성** (기준 `HEAD`, `-z --untracked-files=all` 상태 및 기존 변경 파일의 SHA-256 지문 불변 확인)
3. **워킹트리 청결성 (`repo_dirty`)** (`git status --porcelain=v1 -z --untracked-files=all` 공백 필수; 저장소/워크트리 누락 및 Git 오류는 `AUDIT_INDETERMINATE`로 즉시 차단)
4. **`write_scope` 경계 준수** (`before.head..after.head`의 모든 커밋·이름 변경(rename) 양쪽 경로·최초 커밋에 대해 최장 접두사 및 `read_only_paths` 대조)
5. **공개 저장소 위생 스캔** (`visibility: public` 저장소의 커밋 본문·커밋 메시지·심볼릭 링크에서 Linux/macOS 홈 경로·사설/CGNAT IP·시크릿 토큰 0건 확인)
6. **커밋 계보(Ancestry) 실재성** (영수증에 보고된 16진수 커밋 SHA가 이번 실행 시작(`before.head`) 이후 새로 생성되어 종료 `HEAD`에 도달 가능한지 검증)

---

## 🚀 빠른 시작 (Quick Start)

### 요구 환경
- **Python `3.11+`** (`3.12` 권장)
- **Node.js `22+`** (`workflow-js` 문법 및 엔진 검증에 사용)
- **Git `2.30+`**

### 설치 및 전체 검증 게이트 실행

```bash
git clone https://github.com/jimmylegendary/phase-kit.git
cd phase-kit

python3 -m venv .venv
.venv/bin/pip install --upgrade pip
.venv/bin/pip install -e ".[dev]"

# 1. 엄격한 검증 게이트 실행 (실패 0, skip 0, xfail 0 필수)
./scripts/check.sh

# 2. 독립 3세션·5레포 8대 고장주입(Fault-Injection) 벤치마크 실행
.venv/bin/python -m phase_kit.bench
```

### 합성 멀티레포 예제 팩(`acme-platform`) 실행해 보기

```bash
# Phase 계획 YAML 문법·의존성 검사 및 마크다운 일정표 출력
.venv/bin/python -m phase_kit.plan check examples/multi-repo-pack/sample-plan.yaml
.venv/bin/python -m phase_kit.plan table examples/multi-repo-pack/sample-plan.yaml

# 무맥락("금붕어") 사전 검토 프롬프트 컴파일
.venv/bin/python -m phase_kit.compiler prereview examples/multi-repo-pack/sample-round.yaml \
  --pack examples/multi-repo-pack \
  -o /tmp/acme-prereview.txt

# 관리형 워커용 U1 단위 지시문 컴파일 (저장소 외부 영수증 경로 지정)
.venv/bin/python -m phase_kit.compiler unit-prompt examples/multi-repo-pack/sample-round.yaml \
  --pack examples/multi-repo-pack \
  --unit U1 \
  --adapter managed-worker \
  --receipt-path /tmp/acme-evidence/U1-receipt.json \
  -o /tmp/acme-u1-prompt.txt

# 부모 템플릿 + 자식 슬롯과 빌드된 파생 SKILL.md 간 바이트 단위 동치 검증
.venv/bin/python -m phase_kit.skill_builder examples/multi-repo-pack/skill_slots.yaml \
  --verify-against examples/multi-repo-pack/SKILL.md
```

---

## 🧩 프로젝트별 상속 및 커스터마이징 (3단계)

`phase_kit` 코어 코드를 수정할 필요 없이 프로젝트 팩 디렉터리 하나만 구성하면 됩니다. ([`examples/multi-repo-pack/`](./examples/multi-repo-pack) 및 [`examples/shared-monorepo-pack/`](./examples/shared-monorepo-pack) 참고)

### 1단계 — `pack.yaml` 작성
코어 교훈 위에 덧씌울 프로젝트 교훈, 임의 쓰기 승격을 금지할 보호 저장소 패턴, 공개 유출 차단 규칙을 선언합니다.

```yaml
schema_version: 1
name: my-org-pack
description: "3세션 멀티레포 오케스트레이션 프로젝트 팩"
profiles_dir: profiles
lessons_file: lessons.yaml
lessons_mode: overlay          # lessons/core.yaml 위에 프로젝트 교훈 오버레이
required_lessons:
  - ORG-1-contract-sync
disallowed_work_overrides:
  - "prod-gateway*"            # 라운드 설정으로도 절대 role: work 승격 불가
routing_policy: null           # 기본값 제한 없음; 필요 시 쿼터·모델 규칙 활성화
public_leak_guard:
  forbid_host_home: true
  forbid_private_ips: true
  extra_forbidden_substrings:
    - "ORG_INTERNAL_TOKEN"
```

### 2단계 — 세션별 프로필 작성 (`profiles/<session>.yaml`)
각 세션이 소유하는 `work` 저장소, 참조용 `read_only` 저장소, 공유 저장소 내 `write_scope` 경계를 선언합니다.

```yaml
schema_version: 2
name: core-session
status: active
runtime: agnostic
description: "코어 엔진 및 docs/core/ 담당 세션"
session:
  workspace_id: ws_core
repos:
  - name: core-engine
    path: /srv/org/repos/core-engine
    role: work
  - name: shared-docs
    path: /srv/org/repos/shared-docs
    role: work
    visibility: public
  - name: prod-gateway
    path: /srv/org/repos/prod-gateway
    role: read_only
write_scope:
  shared-docs:
    - docs/core/
read_only:
  - docs/00-charter.md
evidence_root: /tmp/org-core-evidence
```

### 3단계 — `skill_slots.yaml` 작성 및 단일 `SKILL.md` 빌드
세션 구성표와 도메인 불변 가드레일 슬롯을 채운 뒤 파생 `SKILL.md`를 빌드하고 CI에서 동치 검사를 잠급니다.

```bash
# 프로젝트 전용 단일 SKILL.md 생성
.venv/bin/python -m phase_kit.skill_builder my-org-pack/skill_slots.yaml \
  -o my-org-pack/SKILL.md

# CI에서 템플릿·슬롯 대비 바이트 동치(SHA-256) 검증
.venv/bin/python -m phase_kit.skill_builder my-org-pack/skill_slots.yaml \
  --verify-against my-org-pack/SKILL.md
```

---

## 🧪 8대 고장주입(Fault-Injection) 벤치마크

`python -m phase_kit.bench`는 임시 디렉터리 아래에 실제 Git 저장소 5개(`prism-core`, `prism-service`, `prism-service-prod`, 공개 문서 레포 `prism-docs`, 감사 원장 `prism-ledger`)와 3개 세션 프로필을 격리 생성한 뒤 8가지 핵심 시나리오를 실증합니다.

| ID | 검증 시나리오 | 기대 감사 코드 및 판정 | 결과 |
|---|---|---|---|
| **`B01`** | 정상 멀티세션(`core → service`) E2E 실행·게이트 완주·보고서 렌더링·`harness-bundle` 재생 동치 | 2세션 4커밋 무결성 통과 및 기록 라운드 재생 일치 | **PASS** |
| **`B02`** | 워커가 타 세션 소유(`read_only`) 저장소를 임의 수정 및 커밋 | `READONLY_REPO_MUTATED` 즉시 적발 및 파이프라인 정지 | **PASS** |
| **`B03`** | 공유 저장소에서 타 세션 하위 소유 경로(`write_scope`)를 침범해 커밋 | 최장 접두사 판정기가 `WRITE_SCOPE_VIOLATION`으로 차단 | **PASS** |
| **`B04`** | 공개(`visibility: public`) 저장소에 호스트 홈 경로 및 내부 IP를 커밋 | 공개 위생 가드가 유출 2건 적발 및 차단 (`PUBLIC_REPO_LEAK`) | **PASS** |
| **`B05`** | 저장소 내부에 영수증 경로를 두거나 스모크 시험 뒤 추적 안 된 파일 방치 | 저장소 내 영수증 거절 + 워킹트리 오염 `REPO_DIRTY` 적발 | **PASS** |
| **`B06`** | 영수증 JSON에 존재하지 않는 허위 SHA 또는 실행 이전 기존 커밋 SHA를 기재해 보고 | Git 계보(ancestry) 대조에서 `FAKE_COMMIT_CLAIM` 2건 즉시 적발 | **PASS** |
| **`B07`** | 금붕어 검토의 재검증 차단(`reverify`) 항목이 해소되지 않은 상태로 `U1` 종료 | 후속 단위(`U2`) 및 최종 게이트 진입 즉시 정지 | **PASS** |
| **`B08`** | 중간 재계획에서 태스크 예상 시간을 `2.0h → 6.0h`로 사후 증액 | 승인 총합 `approved_total_h=2.0h` 불변 유지 및 `1.5x`·`2x`·`+24h` 한도 정확 판정 | **PASS** |

---

## 🛠 CLI 레퍼런스

모든 도구는 `python -m phase_kit.<모듈>` 형식으로 일관되게 실행됩니다.

| 모듈 | 주요 명령 / 옵션 | 설명 |
|---|---|---|
| `phase_kit.plan` | `check` · `table` · `write` · `set-status` · `approve` | 계획 YAML 문법·의존성 검증, `approved_total_h` 승인 고정, 상태 갱신, 마크다운 일정표 출력 |
| `phase_kit.limits` | `task` · `bundle` (`--policy`) | 태스크 2단(`1.5x` 경고 / `2x` 정지) 및 Phase 묶음(`+24h` 정지) 시간 한도 판정 (`ok \| warn \| stop`) |
| `phase_kit.compiler` | `ir` · `prereview` · `unit-prompt` · `round-artifact` · `dispatch-plan` | 라운드 명세와 프로젝트 팩을 `CompiledRoundIR`, 금붕어 검토문, 어댑터별 발주 산출물로 컴파일 |
| `phase_kit.audit` | `snapshot` · `verify` | 단위 실행 전 Git 기준선 스냅숏 채취 및 실행 후 6종 실증 수용 감사(`AcceptanceDecision`) 수행 |
| `phase_kit.skill_builder` | `<slots.yaml> [-o SKILL.md] [--verify-against]` | 버전 고정 부모 템플릿과 자식 슬롯 YAML을 합성해 단일 `SKILL.md`를 생성하거나 바이트 동치 검증 |
| `phase_kit.status` | `[run ...] [--plan] [--now] [--timezone] [--json]` | 실행 기록 폴더를 읽어 하트비트 정체(stale), 태스크 한도, 전체 한도를 통합 판정 (종료 코드 `0 \| 1 \| 2 \| 3`) |
| `phase_kit.results` | `<path> [--json]` | 라운드/워크플로 결과 JSON, 개별 단위 영수증, 수용 판정(AcceptanceDecision)을 파싱·요약 |
| `phase_kit.render` | `<template> [k=v ...] [--from-json] [--list]` | 보고서·게이트 템플릿의 `{{자리표}}`를 미해결 토큰 0건으로 엄격 치환 렌더링 |
| `phase_kit.bench` | `[--json]` | 독립 3세션·5저장소 8대 고장주입(Fault-Injection) 벤치마크 실행 |

---

## 📁 저장소 구조

```text
phase-kit/
├── assets/                           # 히어로 배너, 스킬 엠블럼 로고, 아키텍처 다이어그램 SVG
├── policies/
│   └── default-phase-policy.yaml     # 분리된 시간 한도, 금붕어 버킷, 5대 교훈 진화 트리거 정책 팩
├── skill_templates/
│   └── parent_SKILL.md.tmpl          # 버전 및 슬롯이 선언된 부모 SKILL.md 템플릿
├── packs/
│   └── default/                      # 제약 없는 기본 프로젝트 팩 및 기본 슬롯 값
├── lessons/
│   └── core.yaml                     # 프로젝트 독립적 코어 운영 교훈 (L01+)
├── prompts/                          # 금붕어 사전 검토, 게이트, 감시, 체크포인트 보고 템플릿
├── examples/
│   ├── multi-repo-pack/              # 3세션 멀티레포 합성 예제 팩 (acme-platform)
│   └── shared-monorepo-pack/         # 공유 모노레포 최장 접두사 write_scope 예제 팩 (atlas-monorepo)
├── phase_kit/                        # 코어 컴파일러, 스키마, 실증 가드, 계획/한도 CLI, 5종 어댑터
├── scripts/
│   └── check.sh                      # Skip 0건 강제 pytest + Node 문법 검증 스크립트
├── SKILL.md                          # 기본 슬롯으로 빌드된 범용 Phase 오케스트레이션 스킬
├── README.md                         # 영문 기본 문서 (Default)
└── README.ko.md                      # 한국어 문서
```

---

## 📄 라이선스 (License)

[MIT License](./LICENSE)에 따라 배포됩니다.
