#!/usr/bin/env python3
"""Retry unresolved original R1 once, record residuals, then screen only new passes.

Accepted source rows and their input digests are retained. A sealed delta excludes
all contexts already present in the previous completed-R1 campaign. Historical
cumulative R1 usage is linked as reused and cannot be billed again by the delta.
The downstream recovery runner stops after conditional R3; it does not publish.
"""
from __future__ import annotations

import argparse
import os
import sys
from contextlib import contextmanager
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))
from scripts import dual_screening as screening
from scripts import run_completed_r1 as prior
from scripts import run_screening_validation as validation

MANIFEST = "recovered_r1_delta_manifest.json"
STATE = "r1_retry_then_delta_status.json"


@contextmanager
def retry_once_mode():
    key = "FIRST_SCREEN_RETRY_DEFERRED_ONCE"
    previous = os.environ.get(key)
    os.environ[key] = "1"
    try:
        yield
    finally:
        if previous is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = previous


def project(candidates: dict, ids: set[str]) -> dict:
    articles = []
    for article in candidates.get("articles", []):
        contexts = [context for context in article.get("candidate_contexts", [])
                    if screening.context_id(str(article.get("pmid") or ""), context["exposure"], context["cancer"]) in ids]
        if contexts:
            articles.append({**article, "candidate_contexts": contexts})
    result = {**candidates, "articles": articles}
    if set(screening.expected_contexts(result)) != ids:
        raise screening.ScreeningValidationError("R1 delta projection changed context coverage")
    return result


def read_source(source: Path, candidates: dict) -> dict:
    """Validate final output or native sealed checkpoint and every accepted shard."""
    expected = screening.expected_contexts(candidates)
    model = screening.CHATGPT_FIRST_MODEL
    digest = screening.first_input_digest(candidates, model)
    context_digests = screening.first_context_input_digests(candidates, model)
    final = source / "chatgpt_first_screen.json"
    if final.exists():
        packet = screening._validated_completed_screening_output(
            validation._json_object(final), track="chatgpt", stage="first", model=model,
            input_digest=digest, expected=expected, candidates=candidates)
        completed = {row["context_id"]: row for row in packet["results"]}
        state_path = final
        state = {"input_digest": digest, "state_sha256": packet["packet_sha256"],
                 "deferred_screening_problems": []}
        usage = packet["usage"]
    else:
        state_path = source / "chatgpt_first_screen_progress.json"
        state = validation._json_object(state_path)
        claimed = screening._validated_sharded_progress_state(state, track="chatgpt", stage="first",
            model=model, input_digest=digest, expected_contexts=len(expected))
        usage = screening._validated_screening_usage(state.get("usage"), model=model, label="Original R1 recovery")
        completed = screening._load_screening_result_shards(source, track="chatgpt", stage="first",
            model=model, input_digest=digest, expected=expected, context_input_digests=context_digests)
        if claimed != len(completed) or (completed and usage["calls"] < 1):
            raise screening.ScreeningValidationError("R1 recovery source usage or completed coverage is invalid")
    missing = set(expected) - set(completed)
    recorded = {cid for item in state.get("deferred_screening_problems", []) for cid in item.get("context_ids", [])}
    if recorded - set(expected) or missing != recorded - set(completed):
        raise screening.ScreeningValidationError("R1 recovery errors do not exactly cover unresolved contexts")
    return {"expected": expected, "input_digest": digest, "context_digests": context_digests,
            "completed": completed, "missing": missing, "usage": usage, "state": state,
            "state_path": state_path, "state_sha256": prior.file_sha(state_path)}


def validate_delta(delta: Path, source: Path, baseline: Path) -> dict:
    manifest = validation._json_object(delta / MANIFEST)
    if (manifest != prior.sealed(manifest)
            or manifest.get("source_directory") != str(source.resolve())
            or manifest.get("baseline_directory") != str(baseline.resolve())):
        raise screening.ScreeningValidationError("Recovered R1 delta manifest integrity or lineage mismatch")
    for name, digest in manifest["files_sha256"].items():
        if Path(name).name != name or prior.file_sha(delta / name) != digest:
            raise screening.ScreeningValidationError("Recovered R1 delta files changed; preserve existing downstream work")
    if prior.file_sha(baseline / "chatgpt_first_screen.json") != manifest["baseline_first_packet_sha256"]:
        raise screening.ScreeningValidationError("Baseline R1 packet changed after delta preparation")
    candidates = validation._json_object(delta / "candidates.json")
    first = validation._json_object(delta / "chatgpt_first_screen.json")
    screening._validated_completed_screening_output(first, track="chatgpt", stage="first",
        model=screening.CHATGPT_FIRST_MODEL,
        input_digest=screening.first_input_digest(candidates, screening.CHATGPT_FIRST_MODEL),
        expected=screening.expected_contexts(candidates), candidates=candidates)
    return manifest


def prepare_delta(source: Path, baseline: Path, delta: Path, candidates: dict) -> dict:
    if len({source.resolve(), baseline.resolve(), delta.resolve()}) != 3:
        raise ValueError("R1 recovery requires separate source, baseline and delta directories")
    if (delta / MANIFEST).exists():
        return validate_delta(delta, source, baseline)
    if delta.exists() and any(delta.glob("*_second_screen*")):
        raise screening.ScreeningValidationError("Unsealed R1 delta has downstream work; refusing replacement")
    with prior.source_r1_read_lock(source):
        baseline_manifest = prior.validate_snapshot(baseline, source)
        audit = read_source(source, candidates)
        source_sha = prior.file_sha(source / "candidates.json")
        if (baseline_manifest["source_input_digest"] != audit["input_digest"]
                or baseline_manifest["source_candidates_sha256"] != source_sha):
            raise screening.ScreeningValidationError("Baseline and recovered R1 have different source inputs")
        old_first = validation._json_object(baseline / "chatgpt_first_screen.json")
        old_rows = {row["context_id"]: row for row in old_first["results"]}
        old_subset = project(candidates, set(old_rows))
        screening._validated_completed_screening_output(old_first, track="chatgpt", stage="first",
            model=screening.CHATGPT_FIRST_MODEL,
            input_digest=screening.first_input_digest(old_subset, screening.CHATGPT_FIRST_MODEL),
            expected=screening.expected_contexts(old_subset), candidates=old_subset)
        del old_subset
        if any(audit["completed"].get(cid) != row or row["decision"] != "PASS" for cid, row in old_rows.items()):
            raise screening.ScreeningValidationError("Accepted baseline R1 rows changed or are absent from the source")
        passing = {cid: row for cid, row in audit["completed"].items()
                   if row["decision"] == "PASS" and cid not in old_rows}
        subset = project(candidates, set(passing))
        context_digests = screening.first_context_input_digests(subset, screening.CHATGPT_FIRST_MODEL)
        if any(context_digests[cid] != audit["context_digests"][cid] for cid in passing):
            raise screening.ScreeningValidationError("Recovered R1 projection changed article/context inputs")
        # Native grouped failures remain open until their last member resolves.
        # Export only currently unresolved IDs while retaining original provenance.
        error_state = {**audit["state"], "deferred_screening_problems": [
            {**problem, "context_ids": sorted(audit["missing"].intersection(problem.get("context_ids", [])))}
            for problem in audit["state"].get("deferred_screening_problems", [])
            if audit["missing"].intersection(problem.get("context_ids", []))]}
        counts = prior.export_errors(source, delta, error_state, set(audit["expected"]), set(audit["completed"]))
        # The CSV/JSON retain only sanitized categories. Full original details remain in the source ledger.
        errors = validation._json_object(delta / "r1_deferred_errors.json")
        errors.update(retry_policy="one_retry_then_record_and_proceed", revisit_after="downstream_screening",
                      error_context_scope="Unresolved IDs only; completed members of original grouped errors omitted")
        screening.save_json(delta / "r1_deferred_errors.json", errors)
        first = {"schema_version": 2, "created_at": screening.utc_now(), "track": "chatgpt",
            "model": screening.CHATGPT_FIRST_MODEL, "protocol_version": screening.FIRST_SCREEN_PROTOCOL_VERSION,
            "input_digest": screening.first_input_digest(subset, screening.CHATGPT_FIRST_MODEL),
            "source_candidates": len(subset["articles"]), "source_contexts": len(passing),
            "pass": len(passing), "fail": 0, "usage": audit["usage"],
            "r1_reuse": {"source_directory": str(source.resolve()), "source_input_digest": audit["input_digest"],
                "source_state_sha256": audit["state_sha256"], "new_r1_calls": 0,
                "usage_scope": "Cumulative source R1 usage including recovery; already accounted in the source campaign"},
            "results": sorted(passing.values(), key=lambda row: row["context_id"]), "packet_seal_version": 1}
        first["packet_sha256"] = screening.stable_json_digest(first)
        screening._validated_completed_screening_output(first, track="chatgpt", stage="first",
            model=screening.CHATGPT_FIRST_MODEL, input_digest=first["input_digest"],
            expected=screening.expected_contexts(subset), candidates=subset)
        screening.save_json(delta / "candidates.json", subset)
        screening.save_json(delta / "chatgpt_first_screen.json", first)
        screening.save_json(delta / "source_pass_context_digests.json", context_digests)
        if prior.file_sha(audit["state_path"]) != audit["state_sha256"]:
            raise screening.ScreeningValidationError("Source R1 changed during delta preparation")
        ledger = source / "screening_problem_ledger.json"
        manifest = prior.sealed({"schema_version": 1, "created_at": screening.utc_now(),
            "coverage": "recovered_r1_passes_excluding_previous_campaign", "original_r1_complete": not audit["missing"],
            "source_directory": str(source.resolve()), "source_candidates_sha256": source_sha,
            "source_input_digest": audit["input_digest"], "source_state_file": audit["state_path"].name,
            "source_state_sha256": audit["state_sha256"], "source_state_seal": audit["state"]["state_sha256"],
            "source_problem_ledger_sha256": prior.file_sha(ledger) if ledger.exists() else None,
            "baseline_directory": str(baseline.resolve()), "baseline_first_packet_sha256": prior.file_sha(baseline / "chatgpt_first_screen.json"),
            "baseline_manifest_sha256": prior.file_sha(baseline / prior.MANIFEST),
            "source_contexts": len(audit["expected"]), "source_completed_contexts": len(audit["completed"]),
            "excluded_prior_pass_contexts": len(old_rows),
            "excluded_source_fail_contexts": sum(row["decision"] == "FAIL" for row in audit["completed"].values()),
            "new_pass_contexts": len(passing), "delta_candidate_articles": len(subset["articles"]),
            "new_r1_calls": 0, **counts,
            "files_sha256": {name: prior.file_sha(delta / name) for name in (
                "candidates.json", "chatgpt_first_screen.json", "source_pass_context_digests.json",
                "r1_deferred_errors.json", "r1_deferred_contexts.csv")}})
        if manifest["source_contexts"] != sum(manifest[key] for key in (
                "excluded_prior_pass_contexts", "excluded_source_fail_contexts", "new_pass_contexts", "deferred_contexts")):
            raise screening.ScreeningValidationError("R1 delta coverage accounting is incomplete")
        screening.save_json(delta / MANIFEST, manifest)
        return manifest


def run_recovery(source: Path, baseline: Path, delta: Path, recovery_dir: Path, outputs: Path, *,
                 batch_size: int = 8, concurrency: int | None = None, validate_only: bool = False) -> int:
    if (delta / MANIFEST).exists():
        manifest = validate_delta(delta, source, baseline)
        if validate_only:
            print({"status": "validated_sealed_delta", "new_pass_contexts": manifest["new_pass_contexts"]}, flush=True)
            return 0
    else:
        validation.monthly.require_candidate_generation_ready(source)
        print("Validating original R1 inputs and retry coverage", flush=True)
        candidates = validation._json_object(source / "candidates.json")
        with prior.source_r1_read_lock(source):
            before = read_source(source, candidates)
            prior.validate_snapshot(baseline, source)
        if validate_only:
            print({"status": "validated_retry_inputs", "completed_contexts": len(before["completed"]),
                   "retry_contexts": len(before["missing"]), "batch_size": 1}, flush=True)
            return 0
        outputs.mkdir(parents=True, exist_ok=True)
        state_path = outputs / STATE
        state = validation._json_object(state_path) if state_path.exists() else {}
        if state and (state.get("source_directory") != str(source.resolve()) or state.get("source_input_digest") != before["input_digest"]):
            raise screening.ScreeningValidationError("R1 retry receipt has mismatched source inputs")
        state.update(source_directory=str(source.resolve()), source_input_digest=before["input_digest"],
                     updated_at=screening.utc_now(), retry_policy="one_retry_then_record_and_proceed",
                     delta_directory=str(delta.resolve()), publication="not_requested")
        if not state.get("r1_retry_complete"):
            state.setdefault("retry_contexts", len(before["missing"]))
            state.setdefault("completed_before", len(before["completed"]))
            state.setdefault("source_state_before_sha256", before["state_sha256"])
            state.setdefault("retry_started_at", screening.utc_now())
            state.update(status="retrying_r1", remaining_at_resume=len(before["missing"]))
            screening.save_json(state_path, state)
            del before
            runtime = screening.configure_runtime("chatgpt", REPO_ROOT)
            with screening._exclusive_screening_stage_lock(source, "validation_pipeline", "orchestrator"):
                with retry_once_mode():
                    try:
                        packet = screening.run_first_track(source, candidates, runtime, batch_size=1, concurrency=concurrency)
                        state["r1_result"] = {"completed_contexts": len(packet["results"]), "deferred_contexts": 0}
                    except screening.DeferredScreeningPassComplete as exc:
                        state["r1_result"] = {key: value for key, value in exc.report.items() if key != "errors"}
                    except Exception as exc:
                        state.update(status="retry_blocked", error=validation.safe_error(exc), updated_at=screening.utc_now())
                        screening.save_json(state_path, state)
                        raise
            state.update(r1_retry_complete=True, status="preparing_delta", updated_at=screening.utc_now())
            screening.save_json(state_path, state)
        else:
            del before
        manifest = prepare_delta(source, baseline, delta, candidates)
        del candidates
        state.update(status="delta_ready", delta_manifest=str(delta / MANIFEST),
                     new_pass_contexts=manifest["new_pass_contexts"], deferred_contexts=manifest["deferred_contexts"])
        screening.save_json(state_path, state)
    if not manifest["new_pass_contexts"]:
        print({"status": "no_new_r1_passes", "deferred_contexts": manifest["deferred_contexts"]}, flush=True)
        return 0
    from scripts.retry_r2_then_r3 import run_recovery as run_downstream
    return run_downstream(delta, recovery_dir, outputs / "delta_downstream", batch_size=batch_size, validate_only=False)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-dir", type=Path, default=REPO_ROOT / "data/monthly_updates/all_history_through_2026-09-02")
    parser.add_argument("--baseline-dir", type=Path, default=REPO_ROOT / "data/monthly_updates/completed_r1_through_2026-09-02_2026-09-09")
    parser.add_argument("--delta-dir", type=Path, default=REPO_ROOT / "data/monthly_updates/recovered_r1_delta_2026-09-10")
    parser.add_argument("--recovery-dir", type=Path, default=REPO_ROOT / "data/monthly_updates/recovered_r1_delta_r3_2026-09-10")
    parser.add_argument("--outputs-dir", type=Path, default=REPO_ROOT / "outputs/r1_retry_2026-09-10")
    parser.add_argument("--batch-size", type=int, default=8)
    parser.add_argument("--concurrency", type=int)
    parser.add_argument("--validate-only", action="store_true")
    args = parser.parse_args(argv)
    if args.batch_size < 1 or (args.concurrency is not None and args.concurrency < 1):
        parser.error("Batch size and concurrency must be positive")
    try:
        return run_recovery(args.source_dir, args.baseline_dir, args.delta_dir, args.recovery_dir,
            args.outputs_dir, batch_size=args.batch_size, concurrency=args.concurrency, validate_only=args.validate_only)
    except Exception as exc:
        print({"status": "blocked", "error": validation.safe_error(exc)}, file=sys.stderr, flush=True)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
