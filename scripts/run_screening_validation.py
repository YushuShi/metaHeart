#!/usr/bin/env python3
"""Resume two independent screening pipelines, compare, and adjudicate with Astra.

Saved R1 is shared; R2 uses Sol/Opus 5 and R3 uses Luna/Gemini 3.7. Remaining
discrepancies go to Astra abstract first and available full text only if needed.
Only the reconciled records are applied to the app; unresolved cases are held
out of pooling and exported for human review. Checkpoints remain resumable.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from scripts import dual_screening as screening  # noqa: E402
from scripts import monthly_evidence_update as monthly  # noqa: E402


VALIDATION_TRACK = "claude_gemini"
STAGES = (
    "r1", "r2", "r3", "gpt-finalize", "shared-r1",
    "validation-r2", "validation-r3", "validation-finalize", "compare", "adjudicate", "reconciled-apply",
)
PREFLIGHT_FILE = "gateway_preflight.json"
STATUS_FILE = "runtime_status.json"


class PipelineBlocked(RuntimeError):
    def __init__(self, details: dict[str, Any]):
        self.details = details
        super().__init__(str(details.get("reason") or "Screening is blocked"))


def safe_error(exc: Exception) -> dict[str, Any]:
    """Never persist provider exception text, keys, request bodies, or endpoints."""
    details: dict[str, Any] = {
        "error_type": type(exc).__name__,
        "http_status": getattr(exc, "status_code", None),
        "reason": "The operation failed; durable screening checkpoints are preserved.",
    }
    body = getattr(exc, "body", None)
    if isinstance(body, dict):
        error = body.get("error", body)
        if isinstance(error, dict):
            if error.get("type") == "budget_exceeded":
                details["error_code"] = "budget_exceeded"
                details["reason"] = "The Cornell gateway key budget is exhausted."
                message = str(error.get("message") or "")
                for label, key in (("Current cost", "current_cost_usd"), ("Max budget", "max_budget_usd")):
                    match = re.search(re.escape(label) + r"\s*:\s*([0-9]+(?:\.[0-9]+)?)", message)
                    if match:
                        number = float(match.group(1))
                        if math.isfinite(number):
                            details[key] = number
    if isinstance(exc, PipelineBlocked):
        return dict(exc.details)
    return details


def _json_object(path: Path) -> dict[str, Any]:
    with path.open(encoding="utf-8") as handle:
        value = json.load(handle)
    if not isinstance(value, dict):
        raise ValueError(f"Expected a JSON object in {path.name}")
    return value


def _model_ids(runtime: screening.TrackRuntime, validation: screening.TrackRuntime, astra_model: str) -> dict[str, str]:
    return {
        "r1": runtime.first_model,
        "r2": runtime.second_model,
        "r3": runtime.full_text_model,
        "validation-r2": validation.second_model,
        "validation-r3": validation.full_text_model,
        "adjudicate": astra_model,
    }


def require_requested_model(stage: str, model: str) -> None:
    """Allow provider/date aliases of the requested version, never substitutes."""
    contracts = {
        "validation-r2": (r"claude-opus-5(?:\.0)?", "Claude Opus 5"),
        "validation-r3": (r"gemini-3[.-]7(?:-flash)?", "Gemini 3.7"),
        "adjudicate": (r"gpt-6-astra", "GPT-6 Astra"),
    }
    if screening.monthly_profile.enabled():
        for check, role in (("validation-r2", "opus"), ("validation-r3", "gemini")):
            expected = screening.monthly_profile.MODELS[role]
            contracts[check] = (re.escape(expected), expected)
    if stage not in contracts:
        return
    version, label = contracts[stage]
    # The catalog must still contain the complete original ID exactly. This
    # check permits only a provider namespace and an optional dated release.
    provider = r"(?:[A-Za-z0-9_.-]+/)*"
    dated_release = r"(?:-(?:[0-9]{8}|[0-9]{4}-[0-9]{2}-[0-9]{2}))?"
    if not isinstance(model, str) or re.fullmatch(provider + version + dated_release, model) is None:
        raise PipelineBlocked({
            "error_code": "unrequested_model_version", "stage": stage,
            "reason": f"The configured {stage} model must be {label}; no substitute is permitted.",
        })


def checkpoint_snapshot(output_dir: Path, previous: dict[str, Any] | None = None) -> dict[str, Any]:
    """Read only the compact manifest; preserve a previously audited denominator."""
    path = output_dir / "chatgpt_first_screen_progress.json"
    if not path.exists():
        return {"checkpoint_present": False}
    packet = _json_object(path)
    snapshot = {
        "checkpoint_present": True, "status": packet.get("status"),
        "updated_at": packet.get("updated_at"), "model": packet.get("model"),
        "input_digest": packet.get("input_digest"),
        "completed_contexts": packet.get("completed_contexts"),
        "deferred_batches": len(packet.get("deferred_screening_problems") or []),
        "total_contexts": packet.get("total_contexts"),
    }
    if previous and previous.get("input_digest") == snapshot["input_digest"]:
        for key in ("total_contexts", "candidate_articles", "denominator_source"):
            if previous.get(key) is not None:
                snapshot[key] = previous[key]
    if isinstance(snapshot["total_contexts"], int) and isinstance(snapshot["completed_contexts"], int):
        snapshot["remaining_contexts"] = snapshot["total_contexts"] - snapshot["completed_contexts"]
    return snapshot


def preflight(client: Any, required_models: list[str], outputs_dir: Path) -> dict[str, Any]:
    """Read the gateway catalog and require exact model IDs, with no aliases."""
    required = sorted(set(required_models))
    record: dict[str, Any] = {
        "schema_version": 1,
        "checked_at": screening.utc_now(),
        "required_models": required,
        "paid_calls_made": 0,
        "pricing_status": "not_reported",
    }
    try:
        result = client.with_options(timeout=30, max_retries=0).models.list()
        models: dict[str, dict[str, Any]] = {}
        for item in result.data:
            raw = item.model_dump() if hasattr(item, "model_dump") else vars(item)
            identifier = str(raw.get("id") or "")
            if identifier not in required:
                continue
            # Retain only explicit numeric rates. Never assume an unavailable
            # model's price or copy arbitrary provider metadata into outputs.
            clean: dict[str, Any] = {"id": identifier}
            for key in ("input_cost_per_token", "output_cost_per_token", "cache_read_input_token_cost"):
                value = raw.get(key)
                if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value >= 0:
                    clean[key] = value
            models[identifier] = clean
        record["available_required_models"] = [models[name] for name in sorted(models)]
        record["missing_models"] = sorted(set(required) - set(models))
        record["status"] = "blocked" if record["missing_models"] else "ready"
        if any(len(item) > 1 for item in models.values()):
            record["pricing_status"] = "gateway_metadata_available"
        if record["missing_models"]:
            record["error"] = {
                "error_code": "requested_models_unavailable",
                "reason": "One or more exact requested model IDs are unavailable; no substitute was selected.",
                "missing_models": record["missing_models"],
            }
    except Exception as exc:
        record.update(status="blocked", error=safe_error(exc))
    outputs_dir.mkdir(parents=True, exist_ok=True)
    screening.save_json(outputs_dir / PREFLIGHT_FILE, record)
    if record["status"] != "ready":
        raise PipelineBlocked(record["error"])
    return record


def share_first_screen(output_dir: Path, candidates: dict[str, Any], first_model: str) -> dict[str, Any]:
    """Save the complete GPT R1 decisions as explicitly shared validation input."""
    source = _json_object(output_dir / "chatgpt_first_screen.json")
    screening._validate_packet_header(source, stage="first", track="chatgpt", expected_model=first_model)
    expected = screening.expected_contexts(candidates)
    screening._require_exact_context_ids(source, expected, track="chatgpt", stage="first")
    if source.get("input_digest") != screening.first_input_digest(candidates, first_model):
        raise screening.ScreeningValidationError("Shared R1 has stale candidate lineage")
    if any(item.get("decision") not in {"PASS", "FAIL"} for item in source["results"]):
        raise screening.ScreeningValidationError("Shared R1 contains an invalid decision")
    source_digest = source.get("packet_sha256") or screening.stable_json_digest(source)
    path = output_dir / f"{VALIDATION_TRACK}_first_screen.json"
    if path.exists():
        existing = _json_object(path)
        screening._validate_packet_header(existing, stage="first", track=VALIDATION_TRACK, expected_model=first_model)
        if existing.get("source_packet_sha256") == source_digest:
            return existing
    shared = dict(source)
    shared.pop("packet_sha256", None)
    shared.update(
        track=VALIDATION_TRACK,
        created_at=screening.utc_now(),
        role="shared_gpt_r1_input",
        source_track="chatgpt",
        source_model=first_model,
        source_packet="chatgpt_first_screen.json",
        source_packet_sha256=source_digest,
        source_input_digest=source["input_digest"],
        r1_calls_performed_for_validation=0,
        usage=screening.empty_usage(first_model),
        packet_seal_version=1,
    )
    shared["packet_sha256"] = screening.stable_json_digest(shared)
    screening.save_json(path, shared)
    return shared


def validation_full_text(output_dir: Path, runtime: screening.TrackRuntime) -> dict[str, Any]:
    """Review only the established missing-quantitative/Fair R3 gate."""
    second = _json_object(output_dir / f"{VALIDATION_TRACK}_second_screen.json")
    existing_path = output_dir / f"{VALIDATION_TRACK}_full_text_review.json"
    contexts = {item["context_id"]: item for item in second.get("results", []) if screening.is_full_text_candidate(item)}
    # R3 progress, transient text, and any explicit human adjudications have a
    # separate directory, so GPT's manual decisions cannot enter validation.
    work_dir = output_dir / "claude_gemini_r3"
    manual = screening.load_full_text_manual_adjudications(work_dir, contexts)
    if existing_path.exists():
        existing = _json_object(existing_path)
        try:
            screening.validate_full_text_packet_lineage(second, existing, VALIDATION_TRACK, runtime.full_text_model, manual_adjudications=manual)
        except screening.ScreeningValidationError:
            pass
        else:
            screening.reconcile_completed_problem_ledger(work_dir, {item["context_id"]: item for item in existing.get("results", [])}, track=VALIDATION_TRACK, stage="full_text")
            return existing
    if contexts:
        monthly.configure_entrez()
    sources, _requests = screening.prepare_full_text_sources(work_dir, [second], monthly.fetch_pmc_full_text, monthly.jats_to_text)
    packet = screening.run_full_text_track(work_dir, second, sources, runtime)
    screening.save_json(existing_path, packet)
    # Full text is transient and is never an input to the comparison/adjudicator.
    text_dir = work_dir / "full_text"
    if text_dir.exists():
        for path in text_dir.glob("*.txt"):
            path.unlink()
        try:
            text_dir.rmdir()
        except OSError:
            pass
    return packet


def finalize_validation(output_dir: Path, runtime: screening.TrackRuntime, candidates: dict[str, Any] | None = None, *, refresh: bool = False) -> dict[str, Any]:
    if candidates is None:
        candidates = _json_object(output_dir / "candidates.json")
    source_first = _json_object(output_dir / "chatgpt_first_screen.json")
    shared_first = _json_object(output_dir / f"{VALIDATION_TRACK}_first_screen.json")
    source_digest = source_first.get("packet_sha256") or screening.stable_json_digest(source_first)
    if (
        shared_first.get("source_packet_sha256") != source_digest
        or shared_first.get("source_track") != "chatgpt"
        or shared_first.get("source_model") != runtime.first_model
        or shared_first.get("results") != source_first.get("results")
    ):
        raise screening.ScreeningValidationError("Validation must use the exact current shared GPT R1 decisions")
    del source_first, shared_first
    expected, first, second, full_text, lineage = monthly._validated_finalization_inputs(output_dir, candidates, VALIDATION_TRACK, runtime)
    packet = monthly._finalize_track_from_indexes(expected, first, second, full_text, VALIDATION_TRACK, candidates.get("publication_date_start"), candidates.get("publication_date_end"))
    packet = monthly.apply_reclassification_wording_boundaries(candidates, packet)
    packet.update(lineage)
    packet.update(role="validation_only", canonical_track="chatgpt", source_r1_track="chatgpt", applies_to_app=False)
    path = output_dir / f"{VALIDATION_TRACK}_final_screening.json"
    if path.exists():
        existing = _json_object(path)
        expected_content = {k: v for k, v in packet.items() if k != "created_at"}
        saved_content = {k: v for k, v in existing.items() if k != "created_at"}
        if saved_content == expected_content:
            return existing  # Keep the exact source packet hash stable across validation reads.
        if not refresh:
            raise screening.ScreeningValidationError("Validation final packet is stale; rerun validation-finalize before comparison")
    screening.save_json(path, packet)
    return packet


def astra_transport(client: Any, request: dict[str, Any]) -> dict[str, Any]:
    """Retain billed usage before validating the Astra decision; no tool access."""
    require_requested_model("adjudicate", request["model"])
    raw = client.responses.with_raw_response.create(
        model=request["model"], instructions=request["system"],
        input=json.dumps(request["input"], ensure_ascii=False, allow_nan=False),
        text={"format": {"type": "json_schema", "name": "astra_adjudication",
                         "strict": True, "schema": request["response_schema"]}},
        max_output_tokens=16384, store=False,
    )
    response = raw.parse()
    usage = response.usage
    details = getattr(usage, "input_tokens_details", None)
    receipt: dict[str, Any] = {
        "result": response.output_text,
        "usage": {
            "input_tokens": getattr(usage, "input_tokens", None),
            "output_tokens": getattr(usage, "output_tokens", None),
            "cached_input_tokens": getattr(details, "cached_tokens", None),
        },
        "response_id": response.id,
    }
    raw_cost = raw.headers.get("x-litellm-response-cost")
    if raw_cost is not None:
        try:
            cost = float(raw_cost)
        except (TypeError, ValueError):
            cost = math.nan
        if math.isfinite(cost) and cost >= 0:
            receipt.update(actual_cost_usd=cost, actual_cost_provenance="Cornell gateway x-litellm-response-cost header")
    return receipt


class ValidationRunner:
    def __init__(self, output_dir: Path, outputs_dir: Path, report_dir: Path, *, batch_size: int = 8, retry_failed_astra: bool = False):
        self.output_dir = output_dir
        self.outputs_dir = outputs_dir
        self.report_dir = report_dir
        self.batch_size = batch_size
        self.gpt = screening.configure_runtime("chatgpt", REPO_ROOT)
        self.validation = screening.configure_runtime(VALIDATION_TRACK, REPO_ROOT)
        self.astra_model = "gpt-6-astra"
        self.retry_failed_astra = retry_failed_astra
        self.models = _model_ids(self.gpt, self.validation, self.astra_model)
        self.state_path = outputs_dir / STATUS_FILE
        self.state = _json_object(self.state_path) if self.state_path.exists() else {}
        self.state.update(schema_version=1, canonical_track="combined", primary_track="chatgpt", validation_track=VALIDATION_TRACK, input_directory=str(output_dir.resolve()), requested_models=self.models, astra_source_scope=["title", "abstract", "mesh", "available_full_text_if_unresolved"], reconciliation_policy="nonpoolable-retain-richer-then-astra-abstract-fulltext-v1", excluded_outcomes=["hypertension", "blood pressure"])
        self.state.setdefault("stages", {})

    def persist(self) -> None:
        self.state["updated_at"] = screening.utc_now()
        self.state["r1_checkpoint"] = checkpoint_snapshot(self.output_dir, self.state.get("r1_checkpoint"))
        self.outputs_dir.mkdir(parents=True, exist_ok=True)
        screening.save_json(self.state_path, self.state)

    def run_stage(self, stage: str) -> dict[str, Any]:
        if stage not in STAGES and stage != "preflight":
            raise ValueError("Unknown pipeline stage")
        self.state.update(status="running", current_stage=stage)
        self.state["stages"][stage] = {"status": "running", "started_at": screening.utc_now()}
        self.persist()
        try:
            # Validate later provider configuration only when it becomes
            # relevant, allowing funded GPT work to finish independently.
            checks = {
                "preflight": ("validation-r2", "validation-r3", "adjudicate"),
                "validation-r2": ("validation-r2",),
                "validation-r3": ("validation-r2", "validation-r3"),
                "validation-finalize": ("validation-r2", "validation-r3"),
                "compare": ("validation-r2", "validation-r3"),
                "adjudicate": ("validation-r2", "validation-r3", "adjudicate"),
                "reconciled-apply": ("validation-r2", "validation-r3", "adjudicate"),
            }
            for checked_stage in checks.get(stage, ()):
                require_requested_model(checked_stage, self.models[checked_stage])
            if stage == "preflight":
                result = preflight(self.gpt.client, list(self.models.values()), self.outputs_dir)
            else:
                monthly.require_candidate_generation_ready(self.output_dir)
                if stage in self.models and stage != "adjudicate":
                    preflight(self.gpt.client, [self.models[stage]], self.outputs_dir)
                result = self._execute(stage)
        except Exception as exc:
            self.state.update(status="blocked", error=safe_error(exc))
            self.state["stages"][stage].update(status="blocked", error=safe_error(exc), updated_at=screening.utc_now())
            self.persist()
            raise
        self.state.pop("error", None)
        self.state.update(status="stage_complete")
        self.state["stages"][stage].update(status="complete", completed_at=screening.utc_now())
        self.persist()
        return result

    def _execute(self, stage: str) -> dict[str, Any]:
        runtimes = {"chatgpt": self.gpt}
        if stage == "r1":
            return monthly.first_screen(self.output_dir, batch_size=20, runtimes=runtimes)
        if stage == "r2":
            return monthly.second_screen(self.output_dir, batch_size=self.batch_size, runtimes=runtimes)
        if stage == "r3":
            return monthly.full_text_review(self.output_dir, runtimes=runtimes)
        if stage == "gpt-finalize":
            return monthly.finalize_evidence(self.output_dir, self.report_dir)
        if stage == "shared-r1":
            return share_first_screen(self.output_dir, _json_object(self.output_dir / "candidates.json"), self.gpt.first_model)
        if stage == "validation-r2":
            candidates = _json_object(self.output_dir / "candidates.json")
            shared = share_first_screen(self.output_dir, candidates, self.gpt.first_model)
            return screening.run_second_track(self.output_dir, candidates, shared, self.validation, batch_size=self.batch_size)
        if stage == "validation-r3":
            return validation_full_text(self.output_dir, self.validation)
        if stage == "validation-finalize":
            return finalize_validation(self.output_dir, self.validation, refresh=True)
        # Comparison is source-independent; only unresolved Astra contexts request
        # available full text through the lazy verified source loader.
        from scripts import screening_comparison
        if stage == "compare":
            packet = self._compare_current()
            screening_comparison.write_discrepancy_csv(self.outputs_dir / "chatgpt_claude_gemini_discrepancies.csv", packet)
            screening.save_json(self.outputs_dir / "chatgpt_claude_gemini_discrepancies.json", packet)
            return packet
        from scripts import astra_screening_adjudication as astra
        from scripts import reconciled_screening_apply as reconciled
        if stage == "reconciled-apply":
            from scripts.astra_reconciliation_protocol import digest
            ledger_digest = digest(_json_object(self.outputs_dir / "astra_adjudications.json"))
            return reconciled.apply_reconciled_results(
                self.output_dir,
                packet_path=self.outputs_dir / "combined_final_screening.json",
                validate_sources=self._validated_source_packets,
                expected_adjudication_digest=ledger_digest, generate_plots=True,
            )
        packet = _json_object(self.outputs_dir / "chatgpt_claude_gemini_discrepancies.json")
        current = self._compare_current()
        if packet["records"] != current["records"] or packet["compared_contexts"] != current["compared_contexts"]:
            raise screening.ScreeningValidationError("Comparison report is stale; rerun the compare stage before Astra adjudication")
        if packet["records"]:
            preflight(self.gpt.client, [self.astra_model], self.outputs_dir)
        from scripts.astra_screening_sources import build_full_text_loader
        sources = self._validated_source_packets()
        previous_path = self.outputs_dir / "combined_final_screening.json"
        previous = _json_object(previous_path) if previous_path.exists() else None
        result = astra.reconcile(
            sources["chatgpt"], sources[VALIDATION_TRACK],
            _json_object(self.output_dir / "candidates.json"), self.outputs_dir,
            call_model=lambda request: astra_transport(self.gpt.client, request),
            full_text_sources=build_full_text_loader(self.output_dir / "astra_full_text"),
            previous_packet=previous, execute=True, retry_failed=self.retry_failed_astra, workers=2,
        )
        combined_path = self.outputs_dir / "combined_final_screening.json"
        combined = _json_object(combined_path)
        sealed = reconciled.seal_reconciled_packet(combined, sources, combined["adjudication_digest"])
        screening.save_json(combined_path, sealed)
        return result

    def _validated_source_packets(self) -> dict[str, dict[str, Any]]:
        candidates = _json_object(self.output_dir / "candidates.json")
        primary = _json_object(self.output_dir / "final_screening.json")
        monthly._validate_current_chatgpt_lineage(self.output_dir, candidates, primary)
        validation = finalize_validation(self.output_dir, self.validation, candidates)
        return {"chatgpt": primary, VALIDATION_TRACK: validation}

    def _compare_current(self) -> dict[str, Any]:
        """Validate both complete current source lineages before comparison."""
        from scripts import screening_comparison
        candidates = _json_object(self.output_dir / "candidates.json")
        sources = self._validated_source_packets()
        return screening_comparison.compare_final_packets(sources["chatgpt"], sources[VALIDATION_TRACK], candidates)

    def run(self, stage: str, *, wait_for_r1: bool = False) -> None:
        selected = STAGES if stage == "all" else STAGES[1:] if stage == "after-r1" else (stage,)
        # An additional whole-run lock also protects compare/Astra and prevents
        # two orchestrators racing on the shared R1/status files.
        with screening._exclusive_screening_stage_lock(self.output_dir, "validation_pipeline", "orchestrator", wait=wait_for_r1):
            if stage == "after-r1":
                if self.state_path.exists():
                    latest = _json_object(self.state_path)
                    self.state["stages"] = latest.get("stages", {})
                    self.state["r1_checkpoint"] = latest.get("r1_checkpoint", {})
                if not (self.output_dir / "chatgpt_first_screen.json").exists():
                    error = {"error_code": "r1_incomplete", "reason": "R1 stopped before completion; saved checkpoints are preserved. Resume R1 before later stages."}
                    self.state.update(status="blocked", error=error, current_stage="waiting-for-r1")
                    self.persist()
                    raise PipelineBlocked(error)
            for item in selected:
                print(f"MetaHeart validation pipeline: {item}", flush=True)
                self.run_stage(item)
            if stage in {"all", "after-r1"}:
                self.state.update(status="complete", completed_at=screening.utc_now())
                self.persist()


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--all-history-through", default="2026-09-02")
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--outputs-dir", type=Path, default=REPO_ROOT / "outputs")
    parser.add_argument("--report-dir", type=Path, default=REPO_ROOT / "data/monthly_reports")
    parser.add_argument("--stage", choices=("all", "after-r1", "preflight", *STAGES), default="all")
    parser.add_argument("--batch-size", type=int, default=8)
    parser.add_argument("--wait-for-r1", action="store_true", help="Wait for the active R1 orchestrator, then continue only if R1 completed")
    parser.add_argument("--retry-failed-astra", action="store_true", help="Explicitly retry incomplete Astra receipts, retaining all attempt costs")
    args = parser.parse_args(argv)
    if args.wait_for_r1 and args.stage != "after-r1":
        parser.error("--wait-for-r1 requires --stage after-r1")
    if args.batch_size < 1:
        parser.error("--batch-size must be positive")
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", args.all_history_through):
        parser.error("--all-history-through must be YYYY-MM-DD")
    if args.output_dir is None:
        args.output_dir = REPO_ROOT / "data/monthly_updates" / f"all_history_through_{args.all_history_through}"
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    os.environ.setdefault("MPLCONFIGDIR", "/tmp/metaheart-mpl")
    try:
        runner = ValidationRunner(args.output_dir, args.outputs_dir, args.report_dir, batch_size=args.batch_size, retry_failed_astra=args.retry_failed_astra)
        runner.run(args.stage, wait_for_r1=args.wait_for_r1)
    except Exception as exc:
        error = safe_error(exc)
        print(json.dumps({"status": "blocked", "error": error}), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
