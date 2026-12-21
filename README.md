# phase-kit

**Universal Multi-Session, Multi-Repository Phase Orchestration Skill & Compiler for AI Coding Agents.**

`phase-kit` packages structured multi-phase execution rules — progressive resolution, deterministic two-tier time limits, no-context ("goldfish") pre-review & verification, repository and sub-path ownership boundaries, and post-execution empirical worktree audits — into a project-agnostic core that individual projects customize through declarative **Project Packs** and compile-time **`SKILL.md` Slot Composition**.

See [SKILL.md](./SKILL.md) for the operational agent procedure.

---

## Key Capabilities

1. **Decoupled Phase Policy Pack ([policies/default-phase-policy.yaml](./policies/default-phase-policy.yaml))**
   - Two-tier task limits (`1.5x` / min `+30m` warn, `2x` / min `+1h` stop) and immutable phase deadlines (`T0 + approved_total_h + 24h`, unaffected by re-planning).
   - 4-bucket goldfish pre-review (`[A]` blocker, `[B]` ambiguity, `[C]` waste/risk, `[D]` minor) and pipeline halt on unresolved `reverify` blockers.
   - 5-trigger conditional lesson/skill evolution rule.

2. **Compile-Time `SKILL.md` Slot Composition (`phase_kit.skill_builder`)**
   - Avoids runtime double-loading of parent/child skills.
   - A version-pinned parent template ([skill_templates/parent_SKILL.md.tmpl](./skill_templates/parent_SKILL.md.tmpl)) declares explicit `required-slots` and `optional-block-slots`. Child `skill_slots.yaml` files fill only declared slots and compile into a single standard `SKILL.md` verified by byte-exact (`SHA-256`) parity checks.

3. **Unified Multi-Session Ownership Schema (`phase_kit.schema` & `phase_kit.guards`)**
   - **Multi-Repository Ownership:** Per-profile `repos[].role` (`work` | `read_only` | `forbidden`), per-round temporary promotion (`authorized_work_repos`), and cross-session promotion blocks (`disallowed_work_overrides`).
   - **Shared Monorepo Path Ownership:** `write_scope.<repo>` with **longest-prefix precedence** so multiple sessions can safely work inside one repository without colliding.
   - **Public Repository Leak Guard:** Automatic scan on `visibility: public` repositories blocking host home paths, private/internal IPs, and secret tokens.
   - **6-Point Empirical Audit:** Verifies external receipt contract, `read_only` repo immutability, `repo_dirty` cleanliness, `write_scope` boundaries, public repo hygiene, and git commit existence.

4. **Pluggable Executor Adapters (`phase_kit.executors`)**
   - `phase_kit.compiler` lowers `plan.yaml` + `policy` + `pack` + `round.yaml` into an executor-neutral `CompiledRoundIR` and `ReceiptContract`.
   - Built-in adapters: `managed-worker`, `standing-worker`, `workflow-js` (with wrapped `node --check` and `Date` ban), `local-bench`, and `harness-bundle` (standardized `phase-kit-round-bundle/v1` export + `compare_recorded_round` replay equivalence checker).
   - Worker model routing restrictions default to `null` (unrestricted) in the generic core and are opt-in per project pack.

---

## Repository Layout

```text
phase-kit/
├── SKILL.md                          # Built generic agent skill (from packs/default/skill_slots.yaml)
├── policies/default-phase-policy.yaml
├── skill_templates/parent_SKILL.md.tmpl
├── lessons/core.yaml                 # Project-agnostic operational lessons
├── prompts/                          # Goldfish review, gate, monitor, and report templates
├── packs/default/                    # Unrestricted default project pack
├── examples/
│   ├── multi-repo-pack/              # Synthetic 3-session multi-repo example (acme-platform)
│   └── shared-monorepo-pack/         # Synthetic shared-monorepo write_scope example (atlas-monorepo)
├── phase_kit/                        # Core Python package & 5 executor adapters
└── tests/                            # Unit, slot-parity, example-pack, fault-injection bench, and hygiene tests
```

---

## Quick Start

```bash
python3.12 -m venv .venv
.venv/bin/pip install -e ".[dev]"

# 1. Run full test gate (0 failures, 0 skips, 0 xfails required)
./scripts/check.sh

# 2. Run standalone 3-session, 4-repo fault-injection benchmark (8 scenarios)
.venv/bin/python -m phase_kit.bench

# 3. Validate & approve a phase plan, then render markdown schedule table
.venv/bin/python -m phase_kit.plan check examples/multi-repo-pack/sample-plan.yaml
.venv/bin/python -m phase_kit.plan table examples/multi-repo-pack/sample-plan.yaml

# 4. Compile goldfish pre-review and unit worker prompts for a project pack
.venv/bin/python -m phase_kit.compiler prereview examples/multi-repo-pack/sample-round.yaml \
  --pack examples/multi-repo-pack -o /tmp/acme-prereview.txt

.venv/bin/python -m phase_kit.compiler unit-prompt examples/multi-repo-pack/sample-round.yaml \
  --pack examples/multi-repo-pack --unit U1 --adapter managed-worker -o /tmp/acme-u1.txt

# 5. Build or verify a derived project SKILL.md from pinned parent template + slots
.venv/bin/python -m phase_kit.skill_builder examples/multi-repo-pack/skill_slots.yaml \
  --verify-against examples/multi-repo-pack/SKILL.md
```

## License

[MIT](./LICENSE)
