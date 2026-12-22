<div align="center">

<img src="./assets/hero-banner.svg" alt="phase-kit — Universal Multi-Session Phase Orchestration Skill & Compiler" width="100%"/>

<br/>

<!-- Language Switcher Banner -->
<p align="center">
  <a href="./README.md"><img src="https://img.shields.io/badge/Language-English_(Default)-0284C7?style=for-the-badge" alt="English (Default)"/></a>
  <a href="./README.ko.md"><img src="https://img.shields.io/badge/Language-Korean_(KR)-1E293B?style=for-the-badge" alt="Korean Documentation"/></a>
</p>

<!-- Validation & Runtime Status Badges -->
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
  <a href="#-why-phase-kit">Why phase-kit?</a> •
  <a href="#-architecture">Architecture</a> •
  <a href="#-core-pillars">Core Pillars</a> •
  <a href="#-quick-start">Quick Start</a> •
  <a href="#-inheriting-phase-kit-for-your-project">Project Inheritance</a> •
  <a href="#-8-scenario-fault-injection-benchmark">Fault Benchmark</a> •
  <a href="#-cli-reference">CLI Reference</a>
</p>

</div>

---

**`phase-kit`** is a project-agnostic multi-phase orchestration skill and deterministic round compiler for AI coding agents operating across **multiple concurrent sessions and repositories**.

It separates **universal execution discipline**—progressive phase planning, immutable phase deadlines, no-context ("goldfish") pre-review, strict repository/path ownership boundaries, and post-run empirical git audits—from **project-specific topology**, allowing any team or codebase to inherit and customize the workflow through declarative **Project Packs** and compile-time **`SKILL.md` Slot Composition**.

> [!TIP]
> **Using `phase-kit` directly with an AI coding agent?** Point your agent to [`SKILL.md`](./SKILL.md) for the standalone operational procedure, or compile a tailored project skill from [`skill_templates/parent_SKILL.md.tmpl`](./skill_templates/parent_SKILL.md.tmpl) using `python -m phase_kit.skill_builder`.

---

## ✨ Why `phase-kit`?

Multi-agent coding sessions break down in predictable ways once work spans more than one repository or session: silent scope creep across re-plans, cross-session file collisions, hallucinated commit SHAs, polluted worktrees, and fragile copy-pasted prompt instructions.

| Failure Mode in Ad-hoc Agent Loops | How `phase-kit` Solves It Deterministically |
|---|---|
| **Deadline Drift on Re-planning** — Re-estimating tasks silently pushes out the phase deadline. | **Locked `approved_total_h`** — Phase approval freezes `T0 + approved_total_h + 24h`; per-task `1.5x` warn and `2x` stop thresholds run automatically. |
| **Context-Biased Self-Review** — The planning session overlooks missing prerequisites it implicitly assumes. | **Zero-Context ("Goldfish") Pre-Review** — Fresh reviewer classifies defects into `[A\|B\|C\|D]`; any unresolved `reverify` blocker halts downstream units and gates. |
| **Cross-Session Repo Collisions** — Parallel workers mutate sibling repositories or shared monorepo folders. | **Unified Ownership Schema** — Enforces `work \| read_only \| forbidden` repo roles plus **longest-prefix `write_scope`** inside shared repositories. |
| **Unverified Worker Claims** — Workers report `"done"` with untracked files, fake commit SHAs, or leaked local paths. | **6-Point Empirical Git Audit** — Compares actual `HEAD`, `git status --porcelain`, changed paths, commit existence, external JSON receipt, and public leak rules. |
| **Prompt Double-Loading & Drift** — Forking `SKILL.md` per project causes diverging rules or double token cost. | **Compile-Time Slot Composition** — Version-pinned parent template + child `skill_slots.yaml` compiles into one standard `SKILL.md` with `SHA-256` parity checks. |

---

## 🏗 Architecture

<div align="center">
  <img src="./assets/architecture.svg" alt="phase-kit 4-stage architecture and 6-point empirical audit pipeline" width="100%"/>
</div>

`phase-kit` compiles four declarative inputs into an executor-neutral intermediate representation (`CompiledRoundIR`) and verifies every execution through an external receipt and live worktree audit:

1. **Declarative Inputs**:
   - **Policy Pack** ([`policies/default-phase-policy.yaml`](./policies/default-phase-policy.yaml)) — Two-tier time budgets, goldfish severity rules, and lesson evolution triggers.
   - **Project Pack** (`pack.yaml`, `profiles/*.yaml`, `lessons.yaml`) — Session topology, repo roles, `write_scope` boundaries, and optional worker routing policies.
   - **SKILL Slot Template** ([`skill_templates/parent_SKILL.md.tmpl`](./skill_templates/parent_SKILL.md.tmpl) + `skill_slots.yaml`) — Single-pass compiled `SKILL.md` without runtime inheritance overhead.
   - **Phase Plan & Round Spec** (`plan.yaml` + `round.yaml`) — Approved task graph, unit acceptance criteria, and smoke/gate commands.
2. **Compiler & Validator (`phase_kit.*`)**: Validates dependency graphs, ownership promotions (`authorized_work_repos` vs. `disallowed_work_overrides`), and lowers units into `CompiledRoundIR` + `ReceiptContract`.
3. **Pluggable Executor Adapters (`phase_kit.executors`)**: Emits prompts, dispatch plans, wrapped Node.js workflows, or replayable `phase-kit-round-bundle/v1` artifacts without coupling the core to a single agent harness.
4. **6-Point Empirical Audit (`phase_kit.guards`)**: Independently inspects git worktrees and external receipts after every unit before unlocking dependent units or phase gates.

---

## 🛡 Core Pillars

### 1. Decoupled Phase Policy & Immutable Two-Tier Time Limits
Defined declaratively in [`policies/default-phase-policy.yaml`](./policies/default-phase-policy.yaml) and enforced by `phase_kit.plan` and `phase_kit.limits`:
- **Task Tier 1 (`warn`)**: `max(planned_hours × 1.5, planned_hours + 0.5h)` — triggers scope split or status check without killing active work.
- **Task Tier 2 (`stop`)**: `max(planned_hours × 2.0, planned_hours + 1.0h)` — halts execution for re-planning and root-cause review.
- **Immutable Phase Deadline (`stop`)**: `T0 + approved_total_h + 24h`. Once `python -m phase_kit.plan approve` locks `approved_total_h`, subsequent task re-estimates cannot inflate the phase deadline.

### 2. No-Context ("Goldfish") Pre-Review & Re-Verify Gate
Before dispatching worker units, `compiler prereview` builds a self-contained audit prompt for a fresh, zero-context reviewer:
- **`[A]` Blocker** (will fail or violate ownership immediately) · **`[B]` Ambiguity** (divergent worker interpretations) · **`[C]` Waste / Risk** · **`[D]` Editorial**.
- Every `[A]`/`[B]` finding requires an exact text diff proposal; if an unresolved `reverify` blocker remains after unit execution, `phase_kit` automatically halts downstream units and gates (`B07`).

### 3. Multi-Session Repository & Shared-Monorepo Ownership
`phase_kit.schema` and `phase_kit.guards` model both **multi-repo** and **shared-monorepo** topologies under one contract:
- **Repository Roles**: Each session profile assigns `work`, `read_only`, or `forbidden` per repository.
- **Controlled Promotion**: A round may temporarily promote a `read_only` repo via `authorized_work_repos`, except for repositories protected by pack-level `disallowed_work_overrides` globs.
- **Longest-Prefix `write_scope`**: Multiple sessions sharing a single repository own disjoint path prefixes (e.g., `packages/core/` vs. `packages/core/experimental/`), resolved deterministically by longest matching path prefix (`B03`).
- **Public Repository Leak Guard**: Repositories marked `visibility: public` are automatically scanned for host home paths (`/home/<user>`, `/Users/<user>`), private/CGNAT IPs, secret tokens, and pack-configured forbidden substrings (`B04`).

### 4. Compile-Time `SKILL.md` Slot Composition
Instead of chaining parent and child `SKILL.md` files at runtime (which wastes context tokens and invites conflicting instructions):
- The parent template ([`skill_templates/parent_SKILL.md.tmpl`](./skill_templates/parent_SKILL.md.tmpl)) pins `template_id` + `version` and declares explicit `required-slots` and `optional-block-slots`.
- Child packs fill only those declared slots in `skill_slots.yaml` and compile a standalone `SKILL.md` verified by `SHA-256` byte-parity (`--verify-against`).

### 5. Five Pluggable Executor Adapters & 6-Point Empirical Audit
Worker routing restrictions default to `null` (unrestricted) in the generic core and are opt-in per project pack.

| Adapter | Execution Mode & Audit Binding |
|---|---|
| `managed-worker` | Emits unit prompts & completion-subscribed dispatch metadata; paired with `phase_kit.audit snapshot` / `verify` to gate downstream units. |
| `standing-worker` | Emits SHA-256 hashed manifests separating `worker_verdict` from `root_acceptance`, verified via `phase_kit.audit verify`. |
| `workflow-js` | Generates wrapped Node.js workflow scripts (`prepare_round` for full rounds, `prepare_unit` for single-unit scripts) with deterministic acceptance/reverify rules and lexical clock checks. |
| `local-bench` | Executes the full `begin_unit -> worker -> verify_and_accept_unit -> live gate` loop in-process across isolated git repositories. |
| `harness-bundle` | Exports portable `phase-kit-round-bundle/v1` packages and runs `compare_recorded_round` replay equivalence checks across audited runs. |

Every unit's acceptance is gated through `phase_kit.audit` (`ExecutorAdapter.begin_unit` -> worker execution -> `ExecutorAdapter.verify_and_accept_unit`) against the **6-Point Empirical Audit**:
1. **External Receipt Contract** (canonical symlink-safe JSON path outside all git worktrees, fresh write anti-reuse check, strict field types, and list or keyed-object `req_map`)
2. **`read_only` / `forbidden` Immutability** (`HEAD`, `-z --untracked-files=all` porcelain status, and dirty-file SHA-256 fingerprints unchanged)
3. **Clean Worktree (`repo_dirty`)** (`git status --porcelain=v1 -z --untracked-files=all` empty; missing/broken git checkouts fail closed with `AUDIT_INDETERMINATE`)
4. **`write_scope` Boundary Compliance** (longest-prefix & `read_only_paths` check across every commit in `before.head..after.head`, including both sides of renames and initial commits)
5. **Public Hygiene Scan** (zero Linux/macOS host paths, private/CGNAT IPs, or secret tokens across commit blobs, commit messages, and symlinks in `visibility: public` repos)
6. **Commit Ancestry Verification** (every claimed hex commit SHA was newly created after `before.head` and is reachable from `after.head` in an owned work repo)

---

## 🚀 Quick Start

### Prerequisites
- **Python `3.11+`** (`3.12` recommended)
- **Node.js `22+`** (used by `workflow-js` syntax/engine checks)
- **Git `2.30+`**

### Installation & Verification

```bash
git clone https://github.com/jimmylegendary/phase-kit.git
cd phase-kit

python3 -m venv .venv
.venv/bin/pip install --upgrade pip
.venv/bin/pip install -e ".[dev]"

# 1. Run strict test & hygiene gate (requires 0 failures, 0 skips, 0 xfails)
./scripts/check.sh

# 2. Run standalone 3-session, 5-repo fault-injection benchmark (8 scenarios)
.venv/bin/python -m phase_kit.bench
```

### Try the Synthetic Multi-Repo Pack (`acme-platform`)

```bash
# Validate a phase plan and render the Markdown schedule table
.venv/bin/python -m phase_kit.plan check examples/multi-repo-pack/sample-plan.yaml
.venv/bin/python -m phase_kit.plan table examples/multi-repo-pack/sample-plan.yaml

# Compile a zero-context ("goldfish") pre-review prompt
.venv/bin/python -m phase_kit.compiler prereview examples/multi-repo-pack/sample-round.yaml \
  --pack examples/multi-repo-pack \
  -o /tmp/acme-prereview.txt

# Compile unit U1 prompt for a managed worker with an external receipt path
.venv/bin/python -m phase_kit.compiler unit-prompt examples/multi-repo-pack/sample-round.yaml \
  --pack examples/multi-repo-pack \
  --unit U1 \
  --adapter managed-worker \
  --receipt-path /tmp/acme-evidence/U1-receipt.json \
  -o /tmp/acme-u1-prompt.txt

# Verify byte-exact SKILL.md parity from parent template + child slots
.venv/bin/python -m phase_kit.skill_builder examples/multi-repo-pack/skill_slots.yaml \
  --verify-against examples/multi-repo-pack/SKILL.md
```

---

## 🧩 Inheriting `phase-kit` for Your Project

You never need to fork `phase_kit` internals to adapt it to your repositories. Create a **Project Pack** directory (see [`examples/multi-repo-pack/`](./examples/multi-repo-pack) or [`examples/shared-monorepo-pack/`](./examples/shared-monorepo-pack)):

### Step 1 — Define `pack.yaml`
Declare lesson overlays, protected repositories that cannot be promoted ad-hoc, optional routing rules, and public leak guards:

```yaml
schema_version: 1
name: my-org-pack
description: "3-session multi-repo orchestration pack"
profiles_dir: profiles
lessons_file: lessons.yaml
lessons_mode: overlay          # overlay on lessons/core.yaml
required_lessons:
  - ORG-1-contract-sync
disallowed_work_overrides:
  - "prod-gateway*"            # never promotable to role: work via round overrides
routing_policy: null           # unrestricted by default; opt-in pool rules when needed
public_leak_guard:
  forbid_host_home: true
  forbid_private_ips: true
  extra_forbidden_substrings:
    - "ORG_INTERNAL_TOKEN"
```

### Step 2 — Declare Session Profiles (`profiles/<session>.yaml`)
Map each session to its owned `work` repositories, `read_only` reference repositories, and optional sub-path `write_scope`:

```yaml
schema_version: 2
name: core-session
status: active
runtime: agnostic
description: "Core engine and docs/core/ session"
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

### Step 3 — Fill `skill_slots.yaml` & Build Your Single `SKILL.md`
Populate your project's session table and domain guardrails, then compile and lock parity in CI:

```bash
# Generate your project's standalone SKILL.md
.venv/bin/python -m phase_kit.skill_builder my-org-pack/skill_slots.yaml \
  -o my-org-pack/SKILL.md

# Enforce zero-drift parity in CI
.venv/bin/python -m phase_kit.skill_builder my-org-pack/skill_slots.yaml \
  --verify-against my-org-pack/SKILL.md
```

---

## 🧪 8-Scenario Fault-Injection Benchmark

`python -m phase_kit.bench` spins up an isolated temporary sandbox (`prism-core`, `prism-service`, `prism-service-prod`, `prism-docs` (`public`), and `prism-ledger`) across 3 role profiles and injects 8 real orchestration scenarios:

| ID | Scenario Under Test | Expected Guard / Outcome | Status |
|---|---|---|---|
| **`B01`** | End-to-end multi-session (`core → service`) flow, gate pass, report rendering, and `harness-bundle` replay equivalence | 2 sessions, 4 commits audited cleanly + deterministic replay match | **PASS** |
| **`B02`** | Worker mutates a sibling session's `read_only` repository | Immediate halt with `READONLY_REPO_MUTATED` | **PASS** |
| **`B03`** | Worker writes into another session's sub-directory inside a shared repository | Blocked by longest-prefix resolver with `WRITE_SCOPE_VIOLATION` | **PASS** |
| **`B04`** | Commit in a `visibility: public` repo contains a host home path or internal IP | Blocked by hygiene guard (`PUBLIC_REPO_LEAK`) | **PASS** |
| **`B05`** | Receipt path placed inside a git repo, or untracked artifacts left behind after smoke tests | In-repo receipt rejected + worktree flagged with `REPO_DIRTY` | **PASS** |
| **`B06`** | Worker receipt claims a fabricated or pre-existing baseline commit SHA | Rejected by git ancestry verifier with `FAKE_COMMIT_CLAIM` | **PASS** |
| **`B07`** | Unresolved goldfish `reverify` blocker remains after `U1` | Downstream unit `U2` and phase gate halt immediately | **PASS** |
| **`B08`** | Task hours inflated (`2.0h → 6.0h`) during mid-phase re-planning | `approved_total_h` stays locked at `2.0h`; `1.5x` warn, `2x` stop, `+24h` bundle stop fire accurately | **PASS** |

---

## 🛠 CLI Reference

All tools run cleanly via `python -m phase_kit.<module>`:

| Module | Subcommands / Flags | Description |
|---|---|---|
| `phase_kit.plan` | `check` · `table` · `write` · `set-status` · `approve` | Validate task DAGs, freeze `approved_total_h`, update task statuses, and render Markdown plan tables. |
| `phase_kit.limits` | `task` · `bundle` (`--policy`) | Evaluate two-tier task (`1.5x`/`2x`) and phase bundle (`+24h`) elapsed time budgets (`ok \| warn \| stop`). |
| `phase_kit.compiler` | `ir` · `prereview` · `unit-prompt` · `round-artifact` · `dispatch-plan` | Compile `round.yaml` + project pack into `CompiledRoundIR`, goldfish review prompts, or adapter payloads. |
| `phase_kit.audit` | `snapshot` · `verify` | Capture pre-execution git baselines and run the 6-point empirical acceptance gate (`AcceptanceDecision`). |
| `phase_kit.skill_builder` | `<slots.yaml> [-o SKILL.md] [--verify-against]` | Build or `SHA-256` verify a single `SKILL.md` from the version-pinned parent template and slot YAML. |
| `phase_kit.status` | `[run ...] [--plan] [--now] [--timezone] [--json]` | Inspect active run directories against stale heartbeats, task limits, and bundle limits (exit `0 \| 1 \| 2 \| 3`). |
| `phase_kit.results` | `<path> [--json]` | Parse and summarize round/workflow result JSON files, standalone unit receipts, and acceptance decisions. |
| `phase_kit.render` | `<template> [k=v ...] [--from-json] [--list]` | Strictly render `{{placeholder}}` report/gate templates with zero unresolved tokens. |
| `phase_kit.bench` | `[--json]` | Execute the standalone 3-session, 5-repository, 8-scenario fault-injection benchmark suite. |

---

## 📁 Repository Layout

```text
phase-kit/
├── assets/                           # Hero banner, skill emblem logo, and architecture SVG diagrams
├── policies/
│   └── default-phase-policy.yaml     # Decoupled time limits, goldfish buckets, and 5 evolution triggers
├── skill_templates/
│   └── parent_SKILL.md.tmpl          # Version-pinned parent SKILL.md template with declared slots
├── packs/
│   └── default/                      # Generic unrestricted default project pack & slot values
├── lessons/
│   └── core.yaml                     # Project-agnostic operational lessons (L01+)
├── prompts/                          # Goldfish pre-review, gate, monitor, and checkpoint report templates
├── examples/
│   ├── multi-repo-pack/              # 3-session multi-repository synthetic pack (acme-platform)
│   └── shared-monorepo-pack/         # Shared-monorepo longest-prefix write_scope pack (atlas-monorepo)
├── phase_kit/                        # Core compiler, schema, guards, plan/limits CLI, & 5 executor adapters
├── scripts/
│   └── check.sh                      # Zero-skip pytest + Node syntax validation gate
├── SKILL.md                          # Compiled default universal phase orchestration skill
├── README.md                         # English documentation (default)
└── README.ko.md                      # Korean documentation
```

---

## 📄 License

Released under the [MIT License](./LICENSE).
