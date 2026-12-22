"""Adversarial regression suite covering P0/P1/P2/P3 audit findings across guards, schema, JS runtime, wheel packaging, and docs."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from phase_kit import audit as audit_cli
from phase_kit import bench, compiler, guards, limits, plan, policy, render, resources, results, schema, skill_builder, status
from phase_kit.executors import LocalBenchAdapter, NormalizedReceipt, get_adapter
from phase_kit.executors.workflow_js import check_js_source

ROOT = Path(__file__).resolve().parent.parent


def _git_init(repo: Path, files: dict[str, str] | None = None) -> str | None:
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "test@phase-kit.local"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "PhaseKit Test"], cwd=repo, check=True)
    if not files:
        return None
    for rel, content in files.items():
        fp = repo / rel
        fp.parent.mkdir(parents=True, exist_ok=True)
        fp.write_text(content, encoding="utf-8")
        subprocess.run(["git", "add", "--", rel], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=repo, check=True)
    return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()


def _git_commit(repo: Path, files: dict[str, str], msg: str) -> str:
    for rel, content in files.items():
        fp = repo / rel
        fp.parent.mkdir(parents=True, exist_ok=True)
        fp.write_text(content, encoding="utf-8")
        subprocess.run(["git", "add", "--", rel], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", msg], cwd=repo, check=True)
    return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()


def test_p0_commit_ancestry_intermediate_revert_rename_and_unborn_repo(tmp_path):
    sb = bench.create_prism_sandbox(tmp_path)
    spec_path = bench._write_round_spec(sb.root / "r1.yaml", "prism-core", "r1")
    ir = compiler.compile_round(spec_path, pack_path=sb.pack_dir)
    unit = ir.spec["units"][0]

    # 1) [P0-2] Pre-existing HEAD, unrelated branch commit, and non-hex 'HEAD' expression must all fail FAKE_COMMIT_CLAIM
    old_head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=sb.core_repo, text=True).strip()
    subprocess.run(["git", "checkout", "-q", "-b", "side"], cwd=sb.core_repo, check=True)
    side_sha = _git_commit(sb.core_repo, {"prism_core/side.py": "S = 1\n"}, "side commit")
    subprocess.run(["git", "checkout", "-q", "main"], cwd=sb.core_repo, check=True)

    before = guards.take_repo_snapshots(ir.profile)
    rcpt_1 = sb.evidence_root / "rcpt1.json"
    bench._write_receipt(rcpt_1, round_name="r1", profile="prism-core", unit_id="U1", commits=[old_head, side_sha, "HEAD"])
    rep_1 = guards.audit_unit_execution(
        round_name="r1", profile=ir.profile, unit=unit, receipt_path=rcpt_1,
        before_snapshots=before, pack=ir.pack, all_profiles=ir.all_profiles,
    )
    fake_msgs = [v for v in rep_1.violations if v.code == "FAKE_COMMIT_CLAIM"]
    assert len(fake_msgs) == 3

    # 2) [P0-3] Out-of-scope file modified in commit 1 and reverted in commit 2 must still trigger WRITE_SCOPE_VIOLATION
    orig_svc_doc = (sb.docs_repo / "docs/service/index.md").read_text(encoding="utf-8")
    before_2 = guards.take_repo_snapshots(ir.profile)
    c_invade = _git_commit(sb.docs_repo, {"docs/service/index.md": "# Invaded\n"}, "invade sibling scope")
    c_revert = _git_commit(sb.docs_repo, {"docs/service/index.md": orig_svc_doc}, "revert invasion")
    rcpt_2 = sb.evidence_root / "rcpt2.json"
    bench._write_receipt(rcpt_2, round_name="r1", profile="prism-core", unit_id="U1", commits=[c_invade, c_revert])
    rep_2 = guards.audit_unit_execution(
        round_name="r1", profile=ir.profile, unit=unit, receipt_path=rcpt_2,
        before_snapshots=before_2, pack=ir.pack, all_profiles=ir.all_profiles,
    )
    assert any(v.code == "WRITE_SCOPE_VIOLATION" and "docs/service/index.md" in v.where for v in rep_2.violations)

    # 3) [P0-3] git mv rename from sibling scope into owned scope must check BOTH source and destination paths
    before_3 = guards.take_repo_snapshots(ir.profile)
    subprocess.run(["git", "mv", "docs/service/index.md", "docs/core/moved.md"], cwd=sb.docs_repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "move sibling file"], cwd=sb.docs_repo, check=True)
    c_mv = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=sb.docs_repo, text=True).strip()
    rcpt_3 = sb.evidence_root / "rcpt3.json"
    bench._write_receipt(rcpt_3, round_name="r1", profile="prism-core", unit_id="U1", commits=[c_mv])
    rep_3 = guards.audit_unit_execution(
        round_name="r1", profile=ir.profile, unit=unit, receipt_path=rcpt_3,
        before_snapshots=before_3, pack=ir.pack, all_profiles=ir.all_profiles,
    )
    assert any(v.code == "WRITE_SCOPE_VIOLATION" and "docs/service/index.md" in v.where for v in rep_3.violations)

    # 4) [P0-3] Unborn initial commit (before.head is None) inspects root commit paths
    unborn_repo = tmp_path / "unborn-docs"
    _git_init(unborn_repo, files=None)
    unborn_prof = {
        **ir.profile,
        "repos": [{"name": "prism-docs", "path": str(unborn_repo), "role": "work", "branch": "main", "visibility": "public"}],
        "write_scope": {"prism-docs": ["docs/core/"]},
    }
    before_u = guards.take_repo_snapshots(unborn_prof)
    assert before_u["prism-docs"].state == "unborn" and before_u["prism-docs"].head is None
    c_init = _git_commit(unborn_repo, {"docs/service/forbidden.md": "bad\n"}, "root commit out of scope")
    rcpt_u = sb.evidence_root / "rcpt_u.json"
    bench._write_receipt(rcpt_u, round_name="r1", profile="prism-core", unit_id="U1", commits=[c_init])
    rep_u = guards.audit_unit_execution(
        round_name="r1", profile=unborn_prof, unit=unit, receipt_path=rcpt_u,
        before_snapshots=before_u, pack=ir.pack,
    )
    assert any(v.code == "WRITE_SCOPE_VIOLATION" for v in rep_u.violations)


def test_p0_missing_repo_dirty_readonly_fingerprints_and_symlink_receipts(tmp_path):
    sb = bench.create_prism_sandbox(tmp_path)
    spec_path = bench._write_round_spec(sb.root / "r2.yaml", "prism-core", "r2")
    ir = compiler.compile_round(spec_path, pack_path=sb.pack_dir)
    unit = ir.spec["units"][0]

    # 1) [P0-5] Pre-existing dirty tracked file + existing untracked directory in read_only repo modified in-place
    dirty_tracked = sb.service_repo / "prism_service/__init__.py"
    dirty_tracked.write_text("# dirty baseline v1\n", encoding="utf-8")
    untracked_dir = sb.service_repo / "notes"
    untracked_dir.mkdir()
    (untracked_dir / "a.txt").write_text("note a\n", encoding="utf-8")

    before = guards.take_repo_snapshots(ir.profile)
    # Modify already-dirty tracked file and add second file inside existing untracked dir
    dirty_tracked.write_text("# dirty baseline v2 mutated\n", encoding="utf-8")
    (untracked_dir / "b.txt").write_text("note b\n", encoding="utf-8")
    rcpt = sb.evidence_root / "r2.json"
    bench._write_receipt(rcpt, round_name="r2", profile="prism-core", unit_id="U1", commits=[])
    rep = guards.audit_unit_execution(
        round_name="r2", profile=ir.profile, unit=unit, receipt_path=rcpt,
        before_snapshots=before, pack=ir.pack, all_profiles=ir.all_profiles,
    )
    assert any(v.code == "READONLY_REPO_MUTATED" for v in rep.violations)

    # 2) [P0-7] Symlink aliasing inside a repository and symlink receipt files are rejected
    alias_dir = tmp_path / "ext-alias"
    alias_dir.symlink_to(sb.core_repo)
    with pytest.raises(ValueError, match="resides inside repository"):
        guards.validate_receipt_path_outside_repos(alias_dir / "rcpt.json", ir.profile)

    sym_rcpt = sb.evidence_root / "sym-rcpt.json"
    sym_rcpt.symlink_to(rcpt)
    with pytest.raises(ValueError, match="symbolic link"):
        guards.validate_receipt_path_outside_repos(sym_rcpt, ir.profile)

    # 3) [P0-4] Configured worktree that does not exist must fail closed with AUDIT_INDETERMINATE (never fall back to base repo)
    missing_wt_prof = {
        **ir.profile,
        "repos": [{**ir.profile["repos"][0], "worktree": str(tmp_path / "nonexistent-worktree")}],
    }
    snaps_wt = guards.take_repo_snapshots(missing_wt_prof)
    assert snaps_wt["prism-core"].state == "missing"
    rep_wt = guards.audit_unit_execution(
        round_name="r2", profile=missing_wt_prof, unit=unit, receipt_path=rcpt,
        before_snapshots=snaps_wt, pack=ir.pack,
    )
    assert any(v.code == "AUDIT_INDETERMINATE" for v in rep_wt.violations)


def test_p0_schema_write_scope_typos_dotfiles_and_duplicate_scopes(tmp_path):
    base_prof = {
        "schema_version": 2,
        "name": "s1",
        "status": "active",
        "runtime": "agnostic",
        "description": "test",
        "repos": [{"name": "atlas", "path": "/srv/atlas", "role": "work"}],
        "evidence_root": "/tmp/ev",
    }
    # 1) [P0-6] Typo 'atlax' in write_scope must fail validation
    prof_typo, errs_typo = schema.normalize_and_validate_profile({**base_prof, "write_scope": {"atlax": ["docs/"]}}, "s1")
    assert prof_typo is None and any("undeclared repository 'atlax'" in e for e in errs_typo)

    # 2) [P0-6] Absolute path '/docs/' and traversal '../other/' rejected, while '.github/' preserved intact!
    for bad_p in ("/docs/", "../other/", "docs/../secret/"):
        p_bad, e_bad = schema.normalize_and_validate_profile({**base_prof, "write_scope": {"atlas": [bad_p]}}, "s1")
        assert p_bad is None and e_bad

    p_dot, e_dot = schema.normalize_and_validate_profile(
        {**base_prof, "write_scope": {"atlas": [".github/workflows/"]}, "read_only_paths": ["/srv/atlas/.github/workflows/locked.yml"]},
        "s1",
    )
    assert not e_dot and p_dot is not None
    assert p_dot["write_scope"]["atlas"] == [".github/workflows/"]
    assert schema.check_write_scope_access(p_dot, "atlas", ".github/workflows/ci.yml")[0] is True
    assert schema.check_write_scope_access(p_dot, "atlas", "github/workflows/ci.yml")[0] is False
    # Absolute read_only_paths inside repo enforced per-file
    assert schema.check_write_scope_access(p_dot, "atlas", ".github/workflows/locked.yml")[0] is False

    # 3) [P0-6] Duplicate equal-specificity write_scope across two profiles in a pack rejected
    p2, _ = schema.normalize_and_validate_profile({**base_prof, "name": "s2", "write_scope": {"atlas": [".github/workflows/"]}}, "s2")
    assert p2 is not None
    with pytest.raises(schema.SchemaError, match="Ambiguous duplicate write_scope"):
        schema.validate_pack_profiles_consistency({"s1": p_dot, "s2": p2})


def test_p1_utf8_paths_macos_leaks_stale_receipts_and_audit_cli(tmp_path):
    sb = bench.create_prism_sandbox(tmp_path)
    spec_path = bench._write_round_spec(sb.root / "r3.yaml", "prism-core", "r3")
    ir = compiler.compile_round(spec_path, pack_path=sb.pack_dir)

    # 1) [P1-3] Stale receipt left over from prior attempt when worker writes nothing -> RECEIPT_STALE_REUSED
    rcpt_path = sb.evidence_root / "r3" / "U1-receipt.json"
    bench._write_receipt(rcpt_path, round_name="r3", profile="prism-core", unit_id="U1")
    adapter = LocalBenchAdapter()
    res_stale = adapter.execute_round(
        ir,
        evidence_dir=sb.evidence_root / "r3",
        worker_callbacks={"U1": lambda _d: None},
        gate_callback=lambda _g: "pass",
    )
    assert any(v.code == "RECEIPT_STALE_REUSED" for v in res_stale.audits["U1"].violations)

    # 2) [P1-4] + [P1-5] UTF-8 filename `docs/core/café.md` with macOS `/Users/bob/secret` AND commit message leak
    before = guards.take_repo_snapshots(ir.profile)
    c_utf8 = _git_commit(
        sb.docs_repo,
        {"docs/core/café.md": "Leaked macOS path /Users/bob/keys\n"},
        "Commit leaking 10.12.34.56 in commit message",
    )
    rcpt_utf8 = sb.evidence_root / "utf8-rcpt.json"
    bench._write_receipt(rcpt_utf8, round_name="r3", profile="prism-core", unit_id="U1", files=["docs/core/café.md"], commits=[c_utf8])
    rep_utf8 = guards.audit_unit_execution(
        round_name="r3", profile=ir.profile, unit=ir.spec["units"][0], receipt_path=rcpt_utf8,
        before_snapshots=before, pack=ir.pack, all_profiles=ir.all_profiles,
    )
    assert "docs/core/café.md" in rep_utf8.changed_files_by_repo["prism-docs"]
    leak_wheres = [v.where for v in rep_utf8.violations if v.code == "PUBLIC_REPO_LEAK"]
    assert any("café.md" in w for w in leak_wheres)
    assert any("@" in w for w in leak_wheres)  # Commit message leak caught too!

    # 3) [P3-1] Corrupt receipt JSON produces RECEIPT_INVALID_JSON, not RECEIPT_PATH_UNSAFE
    before_clean = guards.take_repo_snapshots(ir.profile)
    bad_json = sb.evidence_root / "corrupt.json"
    bad_json.write_text("{invalid json", encoding="utf-8")
    rep_corrupt = guards.audit_unit_execution(
        round_name="r3", profile=ir.profile, unit=ir.spec["units"][0], receipt_path=bad_json,
        before_snapshots=before_clean, pack=ir.pack, all_profiles=ir.all_profiles,
    )
    assert [v.code for v in rep_corrupt.violations] == ["RECEIPT_INVALID_JSON"]

    # 4) [P0-1] Adapter-universal `python -m phase_kit.audit snapshot` & `verify` CLI end-to-end
    sb2 = bench.create_prism_sandbox(tmp_path / "cli-audit")
    sp2 = bench._write_round_spec(sb2.root / "cli-r1.yaml", "prism-core", "cli-r1")
    base_json = sb2.evidence_root / "U1-base.json"
    rcpt_cli = sb2.evidence_root / "U1-rcpt.json"
    dec_json = sb2.evidence_root / "U1-dec.json"
    assert audit_cli.main(["snapshot", str(sp2), "--pack", str(sb2.pack_dir), "--unit", "U1", "--receipt-path", str(rcpt_cli), "-o", str(base_json)]) == 0
    c_ok = _git_commit(sb2.core_repo, {"prism_core/__init__.py": "X = 42\n"}, "valid work")
    bench._write_receipt(rcpt_cli, round_name="cli-r1", profile="prism-core", unit_id="U1", files=["prism_core/__init__.py"], commits=[c_ok])
    assert audit_cli.main(["verify", str(sp2), "--pack", str(sb2.pack_dir), "--unit", "U1", "--baseline", str(base_json), "-o", str(dec_json)]) == 0
    dec_data = json.loads(dec_json.read_text(encoding="utf-8"))
    assert dec_data["accepted"] is True and dec_data["worker_receipt"]["audit"]["status"] == "passed"


def test_p1_js_runtime_incomplete_acceptance_and_reverify_enforcement(tmp_path):
    pdir = tmp_path / "profiles"
    pdir.mkdir()
    (pdir / "svc.yaml").write_text(
        yaml.safe_dump({
            "schema_version": 2, "name": "svc", "status": "active", "runtime": "agnostic",
            "description": "JS runtime test", "repos": [{"name": "svc", "path": "/tmp/svc", "role": "work"}],
            "evidence_root": "/tmp/svc-ev",
        }),
        encoding="utf-8",
    )
    pack_p = tmp_path / "pack.yaml"
    pack_p.write_text(yaml.safe_dump({"schema_version": 1, "name": "js-pack", "profiles_dir": str(pdir)}), encoding="utf-8")
    spec_p = tmp_path / "round.yaml"
    spec_p.write_text(
        yaml.safe_dump({
            "meta": {"name": "js-r1", "description": "JS execution semantics"},
            "profile": "svc",
            "units": [
                {"id": "U1", "title": "Two-req unit", "accept": ["Req 1", "Req 2"], "prompt": "Do both."},
                {"id": "U2", "title": "Downstream unit", "accept": ["Req 3"], "prompt": "Should not run if U1 incomplete."},
            ],
            "gates": [{"name": "g1", "prompt": "pytest", "stop_on_fail": True}],
        }),
        encoding="utf-8",
    )
    ir = compiler.compile_round(spec_p, pack_path=pack_p)
    wf_adapter = get_adapter("workflow-js")

    # [P1-8] Non-existent unit ID rejected; unit-scoped build contains only U1
    with pytest.raises(ValueError, match="not found in round spec"):
        wf_adapter.prepare_unit(ir, "ABSENT")
    u1_only_js = wf_adapter.prepare_unit(ir, "U1").prompt
    assert '"id": "U2"' not in u1_only_js

    # [P2-6] Comments/strings with Date.now() allowed; multi-line new\nDate() and globalThis["Date"] caught
    full_js = wf_adapter.prepare_round(ir).prompt
    assert check_js_source(full_js + '\n// Date.now() in comment\nconst msg = "new Date()";\n') == []
    assert any("Date" in e for e in check_js_source(full_js + "\nconst d = new\n  Date();\n"))
    assert any("computed global" in e for e in check_js_source(full_js + '\nconst x = globalThis["Date"].now();\n'))

    # [P1-6] & [P1-7] Execute generated JS in Node with controlled agent mocks
    body = re.sub(r"^export\s+const\s+meta\b", "const meta", full_js, count=1, flags=re.MULTILINE)
    harness_mjs = tmp_path / "run_test.mjs"
    harness_mjs.write_text(
        f"async function runWorkflow({{ agent, parallel, phase, log }}) {{\n{body}\n}}\n"
        """
        // Case 1: U1 reports only (1) done, continuation returns null -> must downgrade verdict to partial & halt before U2/g1
        const r1 = await runWorkflow({
          phase: () => {}, log: () => {},
          agent: async (_prompt, opts) => {
            if (opts.label === 'impl:U1') {
              return { task: 'U1', verdict: 'done', files: ['a.py'], commits: ['1111111'],
                       req_map: [{ item: '(1)', status: 'done', evidence: 'ok' }],
                       commands: [], evidence: ['ok'], blockers: [], summary: 'half', guide_delta: '' };
            }
            if (opts.label === 'impl-cont:U1') return null;
            return { task: 'x', refuted: false, checks: [], blocking: [], decision_request: [], unverified: [], note: [], risky_spots: [] };
          }
        });
        // Case 2: Verify reports blocker, worker self-reports tiny repair with commands=[] (unverified) -> must NOT skip reverify, and remaining blocker halts!
        let reverifyCalled = false;
        const r2 = await runWorkflow({
          phase: () => {}, log: () => {},
          agent: async (_prompt, opts) => {
            if (opts.label === 'impl:U1') {
              return { task: 'U1', verdict: 'done', files: ['a.py'], commits: ['1111111'],
                       req_map: [{ item: '(1)', status: 'done', evidence: 'ok' }, { item: '(2)', status: 'done', evidence: 'ok' }],
                       commands: [], evidence: ['ok'], blockers: [], summary: 'done', guide_delta: '' };
            }
            if (opts.label === 'verify:U1') {
              return { task: 'U1', refuted: true, checks: [], blocking: ['bug 1'], decision_request: [], unverified: [], note: [], risky_spots: [] };
            }
            if (opts.label === 'repair:U1') {
              return { task: 'U1', verdict: 'done', files: ['a.py'], commits: ['2222222'],
                       req_map: [{ item: '(1)', status: 'done', evidence: 'ok' }, { item: '(2)', status: 'done', evidence: 'ok' }],
                       commands: [], diff_lines: 2, diff_files: 1, fail_to_pass: [{ test: 't', before: 'f', after: 'p' }],
                       evidence: ['ok'], blockers: [], summary: 'fixed', guide_delta: '' };
            }
            if (opts.label === 'reverify:U1') {
              reverifyCalled = true;
              return { task: 'U1', refuted: true, checks: [], blocking: ['still broken'], decision_request: [], unverified: [], note: [], risky_spots: [] };
            }
            return null;
          }
        });
        console.log(JSON.stringify({ r1, r2, reverifyCalled }));
        """,
        encoding="utf-8",
    )
    cp = subprocess.run(["node", str(harness_mjs)], capture_output=True, text=True, check=True, timeout=30)
    out = json.loads(cp.stdout)
    assert out["r1"]["reviews"][0]["impl"]["verdict"] == "partial"
    assert out["r1"]["stopped"] is not None and len(out["r1"]["reviews"]) == 1 and out["r1"]["gates"] == {"g1": None}
    assert out["reverifyCalled"] is True
    assert out["r2"]["reviews"][0]["reverifySkipped"] is False
    assert out["r2"]["stopped"] is not None and "remaining blocking" in out["r2"]["stopped"]


def test_p1_bundled_resources_sync_and_isolated_non_editable_install(tmp_path, monkeypatch):
    # 1) [P1-1] Verify every bundled file inside phase_kit/_bundled matches top-level canonical repo files byte-for-byte
    for rel in resources.BUNDLED_RELATIVE_FILES:
        top = ROOT / rel
        bundled = ROOT / "phase_kit" / "_bundled" / rel
        assert bundled.is_file(), f"Missing bundled asset: {bundled}"
        assert bundled.read_bytes() == top.read_bytes(), f"Bundled asset drifted from top-level file: {rel}"

    # 2) [P1-1] Copy ONLY phase_kit/ into an isolated directory outside the repo checkout and verify all loaders work
    site_dir = tmp_path / "isolated_site"
    shutil.copytree(ROOT / "phase_kit", site_dir / "phase_kit")
    env = dict(os.environ)
    env["PYTHONPATH"] = str(site_dir)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    probe = (
        "import phase_kit.policy as pol, phase_kit.schema as sc, phase_kit.skill_builder as sb, pathlib; "
        "p = pol.load_policy(); "
        "pk = sc.load_pack(); "
        "tm = sb.parse_parent_template(); "
        "assert str(site := pathlib.Path(pol.__file__).resolve().parent) in str(tm.path); "
        "print('ISOLATED_OK', p.name, pk.name, tm.template_id)"
    )
    cp = subprocess.run([sys.executable, "-c", probe], cwd=tmp_path, env=env, capture_output=True, text=True, check=True)
    assert "ISOLATED_OK default-phase-policy default phase-kit-parent" in cp.stdout

    # 3) Force PK_FORCE_BUNDLED=1 in-process
    monkeypatch.setenv("PK_FORCE_BUNDLED", "1")
    assert "_bundled" in str(resources.builtin_path("policies/default-phase-policy.yaml"))


def test_p1_p2_p3_plan_status_results_timezone_nan_render_skill_and_readme(tmp_path):
    # 1) [P1-11] NormalizedReceipt audit_status defaults to 'unverified' and round-trips 'failed' without turning True
    unv = NormalizedReceipt("r1", "p1", "U1", "done", [], [], [], [], "ok", [], "s")
    assert unv.audit_passed is False and unv.audit_status == "unverified"
    unv.audit_passed = False
    unv.audit_violations = ["FAKE_COMMIT_CLAIM: bad"]
    restored = NormalizedReceipt.from_dict(unv.to_receipt_json())
    assert restored.audit_passed is False and restored.audit_status == "failed"
    assert restored.audit_violations == ["FAKE_COMMIT_CLAIM: bad"]

    # 2) [P2-1] results.summarize supports standalone unit receipts and keyed-object req_map
    unit_summary = results.summarize({
        "round": "r1", "profile": "p1", "unit_id": "U1", "verdict": "done",
        "commits": ["prism-core:abcdef1"],
        "req_map": {"(1)": {"status": "done", "evidence": "ok"}, "(2)": {"status": "partial", "evidence": ""}},
    })
    assert unit_summary["kind"] == "unit_receipt"
    assert unit_summary["units"][0]["acceptance"] == {"done": 1, "total": 2, "open": [{"item": "(2)", "status": "partial"}]}

    # 3) [P1-12] & [P2-5] plan.set_status rejects finished < started; plan.approve handles `approved_total_h:` & trailing `t0` without newline
    pfile = tmp_path / "edge_plan.yaml"
    pfile.write_text(
        "schema_version: 1\n"
        "bundle: 'Edge'\n"
        "approved_total_h:\n"
        "tasks:\n"
        "  - id: T1\n"
        "    title: 'Work'\n"
        "    model: 'worker'\n"
        "    hours: 1.0\n"
        "    approval_wait_h: 1.0\n"
        "    where: host\n"
        "    units: [U1]\n"
        "    status: 'pending'\n"
        "t0: '2026-01-15T00:00:00Z'",
        encoding="utf-8",
    )
    changed, val, _ = plan.approve(pfile)
    assert changed is True and val == 1.0
    with pytest.raises(plan.PlanError, match="earlier than started"):
        plan.set_status(pfile, "T1", "done", started="2026-01-15T05:00:00Z", finished="2026-01-15T04:00:00Z")

    # 4) [P2-2] & [P2-4] UTC default display timezone + task approval_wait_h reflected in schedule warn_time/stop_time
    loaded_p = plan.load_plan(pfile)
    sched = plan.compute_schedule(loaded_p)[0]
    # hours=1.0 -> warn_at=1.5h, plus approval_wait_h=1.0h -> warn_time = T0 + 2.5h = 02:30 UTC
    assert "01-15 02:30 UTC" in plan.render_table(loaded_p)

    # 5) [P2-3] NaN and Inf rejected in limits & plan
    for bad_float in (float("nan"), float("inf"), float("-inf")):
        with pytest.raises(ValueError, match="finite"):
            limits.judge_task(1.0, 2.0, approval_wait_h=bad_float)

    # 6) [P1-13] status.py marks failed journal + empty log file as EXIT_STOP, and completed journal without timestamps doesn't crash max()
    rdir_fail = tmp_path / "run_empty_fail"
    rdir_fail.mkdir()
    (rdir_fail / "journal.jsonl").write_text(
        json.dumps({"type": "started", "agentId": "a1", "label": "impl:U1"}) + "\n"
        + json.dumps({"type": "failed", "agentId": "a1"}) + "\n",
        encoding="utf-8",
    )
    (rdir_fail / "agent-a1.jsonl").write_text("", encoding="utf-8")
    assert status.main([str(rdir_fail), "--now", "2026-01-15T01:00:00Z"]) == status.EXIT_STOP

    rdir_nots = tmp_path / "run_done_nots"
    rdir_nots.mkdir()
    (rdir_nots / "journal.jsonl").write_text(
        json.dumps({"type": "started", "agentId": "a2", "label": "impl:U1"}) + "\n"
        + json.dumps({"type": "result", "agentId": "a2", "result": {"verdict": "done", "req_map": {"(1)": {"status": "done"}}}}) + "\n",
        encoding="utf-8",
    )
    (rdir_nots / "agent-a2.jsonl").write_text("", encoding="utf-8")
    assert status.main([str(rdir_nots), "--plan", str(pfile), "--now", "2026-01-15T01:00:00Z"]) == status.EXIT_STOP

    # 7) [P2-7] All adapters include full acceptance text in prepare_prereview
    acme_ir = compiler.compile_round(ROOT / "examples/multi-repo-pack/sample-round.yaml", pack_path=ROOT / "examples/multi-repo-pack")
    for ad_name in ("managed-worker", "standing-worker", "workflow-js", "harness-bundle"):
        pre_txt = get_adapter(ad_name).prepare_prereview(acme_ir).prompt
        assert "Add cursor signature verification helper in acme-core" in pre_txt

    # 8) [P2-9] Extract and validate the Step 2 profile YAML blocks directly from README.md and README.ko.md
    for readme_file in ("README.md", "README.ko.md"):
        md_txt = (ROOT / readme_file).read_text(encoding="utf-8")
        yaml_blocks = re.findall(r"```yaml\n(.*?)```", md_txt, flags=re.DOTALL)
        assert len(yaml_blocks) >= 2
        prof_raw = yaml.safe_load(yaml_blocks[1])
        norm_prof, prof_errs = schema.normalize_and_validate_profile(prof_raw, "core-session")
        assert not prof_errs and norm_prof is not None, f"{readme_file} profile snippet invalid: {prof_errs}"

    # 9) [P2-10] skill_builder escapes double quotes in front-matter description and never double-expands slot tokens in user values
    slots_data = yaml.safe_load((ROOT / "packs/default/skill_slots.yaml").read_text(encoding="utf-8"))
    slots_data["slots"]["skill_description"] = 'Audit "core" releases & {{slot:undeclared_token}}'
    slots_data["block_slots"]["worker_routing_block"] = "Literal token example: `{{slot:not_a_real_slot}}`"
    sp_slots = tmp_path / "quoted_slots.yaml"
    sp_slots.write_text(yaml.safe_dump(slots_data, allow_unicode=True), encoding="utf-8")
    built_md = skill_builder.build_skill_markdown(sp_slots)
    assert "{{slot:not_a_real_slot}}" in built_md

    # 10) [P3-2] render.fill rejects unresolved {{tokens}} injected through replacement values by default
    with pytest.raises(render.TemplateError, match="unresolved placeholder"):
        render.fill("Result: {{metric}}", {"metric": "{{pending}}"})
