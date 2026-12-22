---
name: phase-kit
description: "Use when planning, pre-reviewing, dispatching, verifying, and reporting multi-phase work across single or multiple repositories and sessions with policy packs, ownership boundaries (work/read_only/forbidden repos and write_scope paths), goldfish no-context review, and pluggable executor adapters (managed-worker, standing-worker, workflow-js, local-bench, harness-bundle). Triggers: plan phase, phase budget, check time limits, goldfish pre-review, dispatch round, report against plan table, approve phase."
---

# phase-kit — Universal Multi-Session, Multi-Repository Phase & Round Orchestration

Combines the default phase policy pack ([default-phase-policy.yaml](./policies/default-phase-policy.yaml)) with declarative project packs (`pack.yaml`, `profiles/*.yaml`, `lessons/*.yaml`), compiles rounds into an executor-neutral IR, and dispatches, audits, and reports work through pluggable `ExecutorAdapter` backends.

- **When to use** — Planning, pre-reviewing, executing, monitoring, and reporting multi-phase product, documentation, or audit work across tasks and rounds. Dispatch runs executor-neutrally through the `ExecutorAdapter` interface (`managed-worker`, `standing-worker`, `workflow-js`, `local-bench`, `harness-bundle`).
- **When NOT to use:** Single-step or trivial edits (handle directly) and ordinary coding tasks that do not require phase orchestration.
- **Tooling environment:** `PK=<path-to-phase-kit-repo>`, `PY=$PK/.venv/bin/python` (run modules via `-m` from `$PK`).

## Project Packs (`pack.yaml`) & Multi-Session Ownership Boundaries

| Layer | Files | Responsibility |
|---|---|---|
| **Policy Pack** | [default-phase-policy.yaml](./policies/default-phase-policy.yaml) | Defines time budgets (`+24h`, `1.5x` warn, `2x` stop), 4-bucket goldfish pre-review, halt on reverify blockers, and 5 evolution triggers |
| **Project Pack** | `<pack>/pack.yaml` · `profiles/*.yaml` · `lessons/*.yaml` | Declares per-role sessions (`session`), repository roles (`work` / `read_only` / `forbidden`), shared-repo path ownership (`write_scope` with longest-prefix precedence), public hygiene guards (`visibility: public`), and optional worker routing policies |
| **Executor Adapter** | [base.py](./phase_kit/executors/base.py) | Consumes `CompiledRoundIR` + `ReceiptContract`, captures pre-run git baselines (`begin_unit`), emits adapter payloads, and gates acceptance via `verify_and_accept_unit` |

- In multi-session topologies, the control-plane (Supervisor/Lead) session routes each unit into the workspace of the role profile that owns the target repository or `write_scope` prefix (`L38`, `L45`).
- Worker model selection and pool quota rules default to `null` (unrestricted) in the generic core and are opted into only when declared in `pack.yaml`.

## Procedure (Every Phase & Round)

1. **Plan.** Define the phase tasks in a plan YAML (`schema_version: 1`), validate and render the schedule/limit table via `$PY -m phase_kit.plan check <plan.yaml>` -> `table`, obtain user approval, and freeze `approved_total_h` with `plan approve <plan.yaml>`. Always inspect the live system clock (`date`) output first before stamping `started` or `finished` timestamps (`L29`).
2. **Decision Table.** Consolidate blockers and policy questions uncovered during research or review into the plan's "Master Decisions" table, and cross-check line-by-line that all remaining scope from the previous decision request is accounted for in tasks (`L30`).
3. **Round Specification.** Author the round spec in YAML (containing `meta`, `profile`, `units`, and `gates`). Acceptance items (`accept`) must always be a non-empty list of strings.
4. **Goldfish Pre-Review (Mandatory).** Before executing any round, have a zero-context reviewer audit the compiled instructions to catch `[A]` blockers, `[B]` missing facts / ambiguities, `[C]` risks / waste, and `[D]` minor checks, archiving the raw output as `goldfish-review.txt`.
- Compile the pre-review prompt via your chosen executor adapter and dispatch it to a read-only review worker:
  ```bash
  cd "$PK"
  "$PY" -m phase_kit.compiler prereview /abs/round.yaml --pack /abs/pack -o /tmp/<round>/prereview-prompt.txt
  ```
  Fold `[A]` and `[B]` findings back into the round spec and decision table before dispatching workers.
5. **Snapshot, Dispatch via Executor Adapter & Empirically Audit (`phase_kit.audit`).**
- Capture the pre-execution git baseline, generate the unit prompt (`managed-worker` by default, or `local-bench` for in-process sandbox verification), and verify acceptance upon completion:
  ```bash
  cd "$PK"
  "$PY" -m phase_kit.audit snapshot /abs/round.yaml --pack /abs/pack --unit <ID> \
    --receipt-path /tmp/<round>/<ID>-receipt.json -o /tmp/<round>/<ID>-baseline.json
  "$PY" -m phase_kit.compiler unit-prompt /abs/round.yaml --pack /abs/pack --unit <ID> \
    --adapter managed-worker --receipt-path /tmp/<round>/<ID>-receipt.json -o /tmp/<round>/<ID>-prompt.txt
  # After worker finishes, gate acceptance before unlocking downstream units:
  "$PY" -m phase_kit.audit verify /abs/round.yaml --pack /abs/pack --unit <ID> \
    --baseline /tmp/<round>/<ID>-baseline.json -o /tmp/<round>/<ID>-decision.json
  ```
- Unlock downstream units or end-of-round gates strictly when `phase_kit.audit verify` exits `0` (`accepted: true`) and the lead session inspects key diffs (`L28`).
6. **Monitor, Audit & Report.** Compute time budgets strictly via `$PY -m phase_kit.limits` (never calculate by hand). Render report templates ([report_checkpoint.txt](./prompts/report_checkpoint.txt), [report_milestone.txt](./prompts/report_milestone.txt), [report_phase_end.txt](./prompts/report_phase_end.txt)) via `$PY -m phase_kit.render`. Never rely solely on worker claims — the lead/master session must directly inspect real artifacts, commits, and empirical evidence (`L28`), plus ownership and clean-worktree integrity (`write_scope` and `repo_dirty`).

## Time Limits

| Budget Tier | Definition | Action When Exceeded |
|---|---|---|
| **Phase Bundle Deadline** | `T0 (approval time) + approved_total_h + 24h` (never increases on re-planning) | Halt all work immediately and report root cause plus scope-reduction options |
| **Task Tier 1 Warning** | `planned_hours * 1.5` (minimum `+30m`), measured from task start | Re-plan, record in the plan file, and post a brief status note |
| **Task Tier 2 Stop** | `planned_hours * 2.0` (minimum `+1h`) | Stop that task, report options, and resume only after approval |

- Exclude only user approval wait (`approval_wait_h`); quota waits, host load, and server startup time count toward wall-clock elapsed hours.

## Executor Adapter Backends (`managed-worker` · `standing-worker` · `workflow-js` · `local-bench` · `harness-bundle`)

- `managed-worker`: Emits prompts and dispatch metadata for asynchronous completion-notified (`notifyOnFinish: true`) managed subagent workers, paired with `phase_kit.audit snapshot/verify`.
- `standing-worker`: Emits SHA-256 hashed manifests and root-acceptance separation contracts for persistent named workers configured under `pack.yaml` (`standing_worker`).
- `workflow-js`: Generates JavaScript workflow scripts from [round-engine.js](./phase_kit/executors/round-engine.js) (`prepare_round` for full rounds, `prepare_unit` for single-unit scripts) and verifies wrapped `node --check` syntax plus lexical deterministic clock rules.
- `local-bench` / `harness-bundle`: Runs local multi-repo fault-injection benchmarks in-process, exports complete `phase-kit-round-bundle/v1` packages for external CLI harnesses, and verifies replay equivalence across independent audited runs.

## Conditional 5-Trigger Skill & Lesson Evolution Rule

Do not add rules reflexively after every round. Update the project pack's `lessons/*.yaml` or `profiles/*.yaml` (or [core.yaml](./lessons/core.yaml) for universal rules) **only** when one or more of the **5 Triggers** actually occurred during the round:

1. **Trigger 1 — User Correction or Rejection:** The user corrected direction, scope, reporting format, or judgment criteria, or rejected an output.
2. **Trigger 2 — Post-Hoc Measurement or Verification Blind Spot:** Verification, gates, or adversarial audit uncovered an illusion or blind spot missed by existing rules.
3. **Trigger 3 — Budget Overrun or Unit Rework:** A unit exceeded time/memory/disk budgets or required rework due to file-ownership collisions or false assumptions.
4. **Trigger 4 — Recurring Improvised Procedure:** Such as release preflight or environment checks — A procedure missing from the skill had to be improvised and will recur in future rounds.
5. **Trigger 5 — Operational Fact Change:** Service ports, canonical repositories/branches, session workspace IDs, owned `write_scope` prefixes, or other canonical operational facts changed.

- **Revision Discipline** — Merge duplicate rules across `lessons/*.yaml` and `profiles/*.yaml` when adding a new lesson. Keep each lesson string single-line (no newlines or tabs), verify `$PK/scripts/check.sh` passes completely, and commit only modified files by explicit path. Confirm remote branch sync status within approved scope after independent lead audit.

## Validation Gate

`$PK/scripts/check.sh` — Runs the full pytest suite and exits `0` strictly when `failed`, `errors`, `skipped`, `xfailed`, and `xpassed` are all `0`.
