---
name: acme-phase-ops
description: "Use when running multi-phase builds across Acme Core, Acme Gateway, and Acme Audit sessions under phase-kit rules."
---

# acme-phase-ops — Acme 3-Session Phase & Round Operations (Derived Skill Example)

Example derived multi-repository project skill compiled at build time into a single standalone `SKILL.md` by filling declared slots in the `phase-kit` parent template.

- **When to use** — Planning, pre-reviewing, executing, monitoring, and reporting multi-phase product, documentation, or audit work across tasks and rounds. Compiles and dispatches across 3 session profiles (`acme-core`, `acme-gateway`, `acme-audit`) with `--pack examples/multi-repo-pack`.
- **When NOT to use:** Single-step or trivial edits (handle directly) and ordinary coding tasks that do not require phase orchestration.
- **Tooling environment:** `PK=<path-to-phase-kit>`, `PACK=$PK/examples/multi-repo-pack`, `PY=$PK/.venv/bin/python`.

## Acme 3-Session Topology (Synthetic Example)

| Session | Workspace | Profile | Owned Work Scope (`role: work`) |
|---|---|---|---|
| **Acme Core** | `ws_acme_core` | `acme-core.yaml` | `/srv/acme/repos/acme-core` (`acme-contracts` promoted only in approved rounds) |
| **Acme Gateway** | `ws_acme_gateway` | `acme-gateway.yaml` | `/srv/acme/repos/acme-gateway` (never touch production ports `8080, 8443`) |
| **Acme Audit** | `ws_acme_audit` | `acme-audit.yaml` | `/srv/acme/audit-ledger` (control-plane coordination and independent audit) |

### Project Worker Routing Policy (Example Slot)

- Per `routing_policy` in `pack.yaml`, exclude `*deprecated-preview*` model families from worker assignments and balance dispatch across approved quota pools.

### Acme Domain Invariant Guardrails (Example Slot)

- Any API schema modification must pass `acme-contracts` contract verification within the same round (`ACME-1-schema-contract-sync`).

## Procedure (Every Phase & Round)

1. **Plan.** Define the phase tasks in a plan YAML (see `examples/multi-repo-pack/sample-plan.yaml`), validate and render the schedule/limit table via `$PY -m phase_kit.plan check <plan.yaml>` -> `table`, obtain user approval, and freeze `approved_total_h` with `plan approve <plan.yaml>`. Always inspect the live system clock (`date`) output first before stamping `started` or `finished` timestamps (`L29`).
2. **Decision Table.** Consolidate blockers and policy questions uncovered during research or review into the plan's "Master Decisions" table, and cross-check line-by-line that all remaining scope from the previous decision request is accounted for in tasks (`L30`).
3. **Round Specification.** Author the round spec in YAML (see `examples/multi-repo-pack/sample-round.yaml`). Acceptance items (`accept`) must always be a non-empty list of strings.
4. **Goldfish Pre-Review (Mandatory).** Before executing any round, have a zero-context reviewer audit the compiled instructions to catch `[A]` blockers, `[B]` missing facts / ambiguities, `[C]` risks / waste, and `[D]` minor checks, archiving the raw output as `goldfish-review.txt`.
- Generate the zero-context pre-review prompt:
  ```bash
  "$PY" -m phase_kit.compiler prereview "$PACK/sample-round.yaml" --pack "$PACK" -o /tmp/acme-r1/prereview.txt
  ```
5. **Snapshot, Managed Worker Dispatch & Empirical Audit (`managed-worker`).**
- Capture pre-run baseline, generate unit prompt, and verify acceptance after completion:
  ```bash
  "$PY" -m phase_kit.audit snapshot "$PACK/sample-round.yaml" --pack "$PACK" --unit U1 \
    --receipt-path /tmp/acme-r1/U1-receipt.json -o /tmp/acme-r1/U1-baseline.json
  "$PY" -m phase_kit.compiler unit-prompt "$PACK/sample-round.yaml" --pack "$PACK" --unit U1 \
    --receipt-path /tmp/acme-r1/U1-receipt.json -o /tmp/acme-r1/U1-prompt.txt
  "$PY" -m phase_kit.audit verify "$PACK/sample-round.yaml" --pack "$PACK" --unit U1 \
    --baseline /tmp/acme-r1/U1-baseline.json -o /tmp/acme-r1/U1-decision.json
  ```
6. **Monitor, Audit & Report.** Compute time budgets strictly via `$PY -m phase_kit.limits` (never calculate by hand). Render report templates (`prompts/report_checkpoint.txt`, `prompts/report_milestone.txt`, `prompts/report_phase_end.txt`) via `$PY -m phase_kit.render`. Never rely solely on worker claims — the lead/master session must directly inspect real artifacts, commits, and empirical evidence (`L28`), plus contract schema compatibility (`ACME-1`).

## Time Limits

| Budget Tier | Definition | Action When Exceeded |
|---|---|---|
| **Phase Bundle Deadline** | `T0 (approval time) + approved_total_h + 24h` (never increases on re-planning) | Halt all work immediately and report root cause plus scope-reduction options |
| **Task Tier 1 Warning** | `planned_hours * 1.5` (minimum `+30m`), measured from task start | Re-plan, record in the plan file, and post a brief status note |
| **Task Tier 2 Stop** | `planned_hours * 2.0` (minimum `+1h`) | Stop that task, report options, and resume only after approval |

- Exclude only user approval wait (`approval_wait_h`); quota waits, host load, and server startup time count toward wall-clock elapsed hours.

## Conditional 5-Trigger Skill & Lesson Evolution Rule

Do not add rules reflexively after every round. Update `examples/multi-repo-pack/lessons.yaml` or `profiles/*.yaml` **only** when one or more of the **5 Triggers** actually occurred during the round:

1. **Trigger 1 — User Correction or Rejection:** The user corrected direction, scope, reporting format, or judgment criteria, or rejected an output.
2. **Trigger 2 — Post-Hoc Measurement or Verification Blind Spot:** Verification, gates, or adversarial audit uncovered an illusion or blind spot (e.g., contract schema version mismatch) missed by existing rules.
3. **Trigger 3 — Budget Overrun or Unit Rework:** A unit exceeded time/memory/disk budgets or required rework due to file-ownership collisions or false assumptions.
4. **Trigger 4 — Recurring Improvised Procedure:** Such as test server port cleanup — A procedure missing from the skill had to be improvised and will recur in future rounds.
5. **Trigger 5 — Operational Fact Change:** Service ports (`8080, 8443`), repository paths, workspace IDs, or other canonical operational facts changed.

- **Revision Discipline** — Merge duplicate rules across `lessons.yaml` and `profiles/*.yaml` when adding a new lesson. Keep each lesson string single-line (no newlines or tabs), verify `$PK/scripts/check.sh` passes completely, and commit only modified files by explicit path. Commit modified files by explicit path after lead inspection.

## Validation Gate

`$PK/scripts/check.sh` — Runs the full pytest suite and exits `0` strictly when `failed`, `errors`, `skipped`, `xfailed`, and `xpassed` are all `0`.
