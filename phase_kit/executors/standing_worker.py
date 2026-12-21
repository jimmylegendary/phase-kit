"""상시 워커 sidecar 실행자 어댑터 (control_script·승인 워커·스키마 접두사를 팩 설정으로 파라미터화).

워커 보고(worker_verdict)와 리더 직접 수용(root_acceptance)을 불변 SHA-256 매니페스트로 분리한다.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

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
                f"팩 '{ir.pack.name}'에 standing_worker 설정(control_script·approved_workers)이 없어 standing-worker 어댑터를 쓸 수 없습니다"
            )
        return ir.pack.standing_worker

    def prepare_prereview(self, ir: CompiledRoundIR) -> DispatchPlan:
        cfg = self._cfg(ir)
        prompt = (
            f"[금붕어 사전 검토 — 상시 워커 경로] 라운드 {ir.spec['meta']['name']} (프로필 {ir.profile['name']})\n\n"
            f"{ir.common}\n\n"
            + "\n".join(f"- {u['id']}: {u['title']} ({len(u['accept'])}개 수용 항목)" for u in ir.spec["units"])
            + "\n"
        )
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
            raise ValueError(f"단위 '{unit_id}'가 명세에 없습니다")
        unit = matches[0]
        rcpt = (
            guards.validate_receipt_path_outside_repos(receipt_path, ir.profile)
            if receipt_path is not None
            else ir.default_receipt_path(unit_id)
        )
        accept_lines = "\n".join(f"({i}) {a}" for i, a in enumerate(unit["accept"], 1))
        prompt = (
            f"[상시 승인 워커 작업 — {ir.spec['meta']['name']} / {unit['id']}]\n"
            f"{ir.common}\n\n"
            f"{unit['prompt'].strip()}\n\n"
            f"수용 기준:\n{accept_lines}\n\n"
            f"결과 JSON 경로(worker_verdict 전용, Root 수용과 분리): {rcpt}\n"
        )
        return DispatchPlan(
            adapter=self.name,
            kind="unit",
            round_name=ir.spec["meta"]["name"],
            profile_name=ir.profile["name"],
            unit_id=unit_id,
            prompt=prompt,
            receipt_path=str(rcpt),
            metadata={
                "control_script": cfg.control_script,
                "approved_workers": list(cfg.approved_workers),
                "approved_models": list(cfg.approved_models),
                "manifest_schema": f"{cfg.schema_prefix}-round/v1",
                "acceptance_schema": f"{cfg.schema_prefix}-root-acceptance/v1",
                "prompt_sha256": _sha256_text(prompt),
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
            raise ValueError("workers sidecar에 workers 목록이 필요합니다")
        for w in workers:
            wid = w.get("worker_id")
            wmodel = w.get("model")
            if cfg.approved_workers and wid not in cfg.approved_workers:
                raise ValueError(f"미승인 상시 워커 ID: {wid}")
            if cfg.approved_models and wmodel not in cfg.approved_models:
                raise ValueError(f"미승인 상시 워커 모델: {wmodel}")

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
