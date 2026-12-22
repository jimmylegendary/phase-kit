"""Standing-worker sidecar executor adapter (parameterizes control_script, approved workers, and schema prefix via pack.yaml).

Separates worker-reported verdicts (worker_verdict) from lead empirical acceptance (root_acceptance) via SHA-256 hashed manifests.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from phase_kit import compiler as compiler_mod
from phase_kit import guards
from phase_kit.compiler import CompiledRoundIR
from phase_kit.executors.base import DispatchPlan, ExecutorAdapter


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class StandingWorkerAdapter(ExecutorAdapter):
    name = "standing-worker"

    def _cfg(self, ir: CompiledRoundIR):
        if ir.pack.standing_worker is None:
            raise ValueError(
                f"Pack '{ir.pack.name}' does not define a standing_worker configuration (control_script, approved_workers)"
            )
        return ir.pack.standing_worker

    def prepare_prereview(self, ir: CompiledRoundIR) -> DispatchPlan:
        cfg = self._cfg(ir)
        prompt = compiler_mod.render_full_prereview_text(ir, header_tag="Standing Worker Path")
        return DispatchPlan(
            adapter=self.name,
            kind="prereview",
            round_name=ir.spec["meta"]["name"],
            profile_name=ir.profile["name"],
            prompt=prompt,
            metadata={
                "control_script": cfg.control_script,
                "schema_prefix": cfg.schema_prefix,
                "prompt_sha256": _sha256_text(prompt),
            },
        )

    def prepare_unit(
        self,
        ir: CompiledRoundIR,
        unit_id: str,
        *,
        receipt_path: str | Path | None = None,
    ) -> DispatchPlan:
        cfg = self._cfg(ir)
        matches = [u for u in ir.spec["units"] if u["id"] == unit_id]
        if not matches:
            raise ValueError(f"Unit '{unit_id}' not found in round spec")
        unit = matches[0]
        rcpt = (
            guards.validate_receipt_path_outside_repos(receipt_path, ir.profile, all_profiles=ir.all_profiles)
            if receipt_path is not None
            else ir.default_receipt_path(unit_id)
        )
        baseline_p = ir.default_baseline_path(unit_id)
        accept_lines = "\n".join(f"({i}) {a}" for i, a in enumerate(unit["accept"], 1))
        prompt = (
            f"[Standing Approved Worker Assignment — {ir.spec['meta']['name']} / {unit['id']}]\n"
            f"{ir.common}\n\n"
            f"{unit['prompt'].strip()}\n\n"
            f"Acceptance criteria:\n{accept_lines}\n\n"
            f"Result JSON path (worker_verdict only, audited independently before root acceptance): {rcpt}\n"
        )
        return DispatchPlan(
            adapter=self.name,
            kind="unit",
            round_name=ir.spec["meta"]["name"],
            profile_name=ir.profile["name"],
            unit_id=unit_id,
            prompt=prompt,
            receipt_path=str(rcpt),
            baseline_path=str(baseline_p),
            metadata={
                "control_script": cfg.control_script,
                "approved_workers": list(cfg.approved_workers),
                "approved_models": list(cfg.approved_models),
                "manifest_schema": f"{cfg.schema_prefix}-round/v1",
                "acceptance_schema": f"{cfg.schema_prefix}-root-acceptance/v1",
                "prompt_sha256": _sha256_text(prompt),
                "audit_verify_cmd": f"python -m phase_kit.audit verify {ir.spec_path} --unit {unit_id} --baseline {baseline_p}",
            },
        )

    def compile_manifest(
        self,
        ir: CompiledRoundIR,
        workers_sidecar: dict[str, Any],
        output_dir: Path,
    ) -> dict[str, Any]:
        cfg = self._cfg(ir)
        workers = workers_sidecar.get("workers")
        if not isinstance(workers, list) or not workers:
            raise ValueError("workers sidecar requires a non-empty 'workers' list")
        for w in workers:
            wid = w.get("worker_id")
            wmodel = w.get("model")
            if cfg.approved_workers and wid not in cfg.approved_workers:
                raise ValueError(f"Unapproved standing worker ID: {wid}")
            if cfg.approved_models and wmodel not in cfg.approved_models:
                raise ValueError(f"Unapproved standing worker model: {wmodel}")

        output_dir.mkdir(parents=True, exist_ok=True)
        jobs: list[dict[str, Any]] = []
        for idx, u in enumerate(ir.spec["units"]):
            assigned = workers[idx % len(workers)]
            plan = self.prepare_unit(ir, u["id"], receipt_path=output_dir / f"{u['id']}-worker-result.json")
            pfile = output_dir / f"{u['id']}-prompt.txt"
            pfile.write_text(plan.prompt, encoding="utf-8")
            jobs.append({
                "job_id": f"{ir.spec['meta']['name']}--{u['id']}",
                "unit_id": u["id"],
                "worker_id": assigned["worker_id"],
                "model": assigned["model"],
                "prompt_file": str(pfile),
                "prompt_sha256": plan.metadata["prompt_sha256"],
                "baseline_path": str(output_dir / f"{u['id']}-baseline.json"),
                "worker_result_path": plan.receipt_path,
                "root_accepted": False,
            })
        manifest = {
            "schema": f"{cfg.schema_prefix}-round/v1",
            "round_id": ir.spec["meta"]["name"],
            "profile": ir.profile["name"],
            "control_script": cfg.control_script,
            "jobs": jobs,
        }
        (output_dir / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        return manifest
