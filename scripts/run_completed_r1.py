#!/usr/bin/env python3
"""Run both R2 tracks and gated R3 on verified R1 passes; defer unresolved R1.

The original candidate packet, R1 manifest and result shards are never replaced.
A sealed, explicitly partial pass-only campaign permits the existing exact-input
validators to remain strict. No missing R1 decision is synthesized. This runner
stops after R3; returning to original R1 and reconciling the later delta are
separate actions, with completed R2/R3 preserved in this campaign.
"""
from __future__ import annotations

import argparse
import csv
import fcntl
import hashlib
import json
import os
import sys
from collections import Counter
from contextlib import contextmanager
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))
from scripts import dual_screening as screening
from scripts import run_screening_validation as validation

MANIFEST = "completed_r1_manifest.json"
STAGES = ("r2", "validation-r2", "r3", "validation-r3")


def file_sha(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def sealed(packet: dict) -> dict:
    packet = dict(packet)
    packet.pop("manifest_sha256", None)
    return {**packet, "manifest_sha256": screening.stable_json_digest(packet)}


@contextmanager
def source_r1_read_lock(source: Path):
    """Use R1's existing lock without rewriting its process metadata."""
    with (source / "chatgpt_first_screen.lock").open("r") as handle:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise screening.ScreeningValidationError("Original R1 is still running; snapshot preparation must wait") from exc
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def error_summary(problem: dict) -> str:
    """Export useful categories without copying provider identities or secrets."""
    message = str(problem.get("last_error") or "").lower()
    if "budget" in message:
        return "Gateway budget exceeded on this recorded attempt"
    if "timed out" in message or "timeout" in message:
        return "Gateway request timed out"
    if "connection error" in message:
        return "Gateway connection error"
    if "502" in message:
        return "Gateway HTTP 502"
    if "omitted contexts" in message:
        return "Response omitted one or more required context decisions"
    if "json" in message:
        return "Response was not valid screening JSON"
    if problem.get("problem_type") == "strict_validation":
        return "Response failed strict screening validation"
    return "Gateway request failed; original details retained in the source problem ledger"


def export_errors(source: Path, destination: Path, checkpoint: dict, expected_ids: set, completed_ids: set) -> dict:
    missing = expected_ids - completed_ids
    problems = checkpoint.get("deferred_screening_problems") or []
    coverage = {cid for problem in problems for cid in problem.get("context_ids", [])}
    if coverage != missing:
        raise screening.ScreeningValidationError("Deferred R1 batches do not exactly cover the missing contexts")
    destination.mkdir(parents=True, exist_ok=True)
    batches = []
    contexts = []
    for problem in problems:
        item = {key: problem.get(key) for key in (
            "unit_key", "track", "stage", "model", "problem_type", "deferrals",
            "first_deferred_at", "last_deferred_at",
        )}
        item.update(status="deferred_by_user", error_summary=error_summary(problem),
                    context_ids=problem["context_ids"], pmids=problem.get("pmids", []),
                    revisit_after="R2", original_details="screening_problem_ledger.json")
        batches.append(item)
        for cid in problem["context_ids"]:
            pmid, exposure, disease = cid.split("|", 2)
            contexts.append({"context_id": cid, "pmid": pmid, "exposure": exposure,
                             "disease_scope": disease, "unit_key": item["unit_key"],
                             "problem_type": item["problem_type"], "error_summary": item["error_summary"],
                             "status": "deferred_by_user", "revisit_after": "R2"})
    packet = {"schema_version": 1, "recorded_at": screening.utc_now(),
              "source_directory": str(source.resolve()), "source_input_digest": checkpoint["input_digest"],
              "source_checkpoint_state_sha256": checkpoint["state_sha256"],
              "deferred_batches": len(batches), "deferred_contexts": len(missing),
              "problem_type_counts": dict(Counter(x["problem_type"] for x in batches)),
              "batches": batches}
    screening.save_json(destination / "r1_deferred_errors.json", packet)
    fields = ["context_id", "pmid", "exposure", "disease_scope", "unit_key", "problem_type", "error_summary", "status", "revisit_after"]
    with (destination / "r1_deferred_contexts.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(sorted(contexts, key=lambda x: (x["context_id"], x["unit_key"])))
    return {k: packet[k] for k in ("deferred_batches", "deferred_contexts", "problem_type_counts")}


def validate_snapshot(snapshot: Path, source: Path) -> dict:
    manifest = validation._json_object(snapshot / MANIFEST)
    if manifest != sealed(manifest) or manifest.get("source_directory") != str(source.resolve()):
        raise screening.ScreeningValidationError("Completed-R1 snapshot manifest integrity or source mismatch")
    for name, digest in manifest["files_sha256"].items():
        if Path(name).name != name or file_sha(snapshot / name) != digest:
            raise screening.ScreeningValidationError("Completed-R1 snapshot files changed; preserve the existing campaign")
    return manifest


def prepare(source: Path, snapshot: Path) -> dict:
    if source.resolve() == snapshot.resolve():
        raise ValueError("Partial continuation must have a separate output directory")
    if (snapshot / MANIFEST).exists():
        return validate_snapshot(snapshot, source)
    # Do not replace a previously started downstream campaign lacking its seal.
    if snapshot.exists() and any(snapshot.glob("*_second_screen*")):
        raise screening.ScreeningValidationError("An unsealed snapshot has downstream work; refusing to replace it")
    with source_r1_read_lock(source):
        validation.monthly.require_candidate_generation_ready(source)
        progress_path = source / "chatgpt_first_screen_progress.json"
        checkpoint_sha = file_sha(progress_path)
        checkpoint = validation._json_object(progress_path)
        model = screening.CHATGPT_FIRST_MODEL
        print("Validating immutable candidates and R1 checkpoint lineage", flush=True)
        candidates = validation._json_object(source / "candidates.json")
        expected = screening.expected_contexts(candidates)
        digest = screening.first_input_digest(candidates, model)
        claimed = screening._validated_sharded_progress_state(
            checkpoint, track="chatgpt", stage="first", model=model,
            input_digest=digest, expected_contexts=len(expected))
        usage = screening._validated_screening_usage(checkpoint.get("usage"), model=model, label="original R1")
        print("Validating durable R1 result shards and context inputs", flush=True)
        context_digests = screening.first_context_input_digests(candidates, model)
        completed = screening._load_screening_result_shards(
            source, track="chatgpt", stage="first", model=model, input_digest=digest,
            expected=expected, context_input_digests=context_digests)
        if len(completed) != claimed or (completed and usage["calls"] < 1):
            raise screening.ScreeningValidationError("R1 completed count or billed usage does not match durable results")
        counts = export_errors(source, snapshot, checkpoint, set(expected), set(completed))
        passing = {cid: row for cid, row in completed.items() if row["decision"] == "PASS"}
        articles = []
        for article in candidates.get("articles", []):
            contexts = [ctx for ctx in article.get("candidate_contexts", [])
                        if screening.context_id(str(article.get("pmid") or ""), ctx["exposure"], ctx["cancer"]) in passing]
            if contexts:
                articles.append({**article, "candidate_contexts": contexts})
        subset = {**candidates, "articles": articles}
        subset_expected = screening.expected_contexts(subset)
        if set(subset_expected) != set(passing):
            raise screening.ScreeningValidationError("Projection did not retain exactly the completed R1 passes")
        subset_context_digests = screening.first_context_input_digests(subset, model)
        if any(subset_context_digests[cid] != context_digests[cid] for cid in passing):
            raise screening.ScreeningValidationError("Projection changed a source article/context input")
        reuse = {"source_directory": str(source.resolve()), "source_input_digest": digest,
                 "source_checkpoint_sha256": checkpoint_sha,
                 "source_checkpoint_state_sha256": checkpoint["state_sha256"],
                 "new_r1_calls": 0,
                 "usage_scope": "Historical cumulative source R1 usage; already accounted in the source campaign"}
        first = {"schema_version": 2, "created_at": screening.utc_now(), "track": "chatgpt", "model": model,
                 "protocol_version": screening.FIRST_SCREEN_PROTOCOL_VERSION,
                 "input_digest": screening.first_input_digest(subset, model),
                 "source_candidates": len(articles), "source_contexts": len(passing),
                 "pass": len(passing), "fail": 0, "r1_reuse": reuse,
                 "usage": usage, "results": sorted(passing.values(), key=lambda x: x["context_id"]),
                 "packet_seal_version": 1}
        first["packet_sha256"] = screening.stable_json_digest(first)
        screening._validated_completed_screening_output(first, track="chatgpt", stage="first", model=model,
            input_digest=first["input_digest"], expected=subset_expected, candidates=subset)
        screening.save_json(snapshot / "candidates.json", subset)
        screening.save_json(snapshot / "chatgpt_first_screen.json", first)
        screening.save_json(snapshot / "source_pass_context_digests.json", subset_context_digests)
        if file_sha(progress_path) != checkpoint_sha:
            raise screening.ScreeningValidationError("Original R1 changed while preparing the snapshot")
        manifest = sealed({"schema_version": 1, "created_at": screening.utc_now(),
            "coverage": "partial_completed_r1_passes", "original_r1_complete": False,
            "source_directory": str(source.resolve()), "source_input_digest": digest,
            "source_candidates_sha256": file_sha(source / "candidates.json"),
            "source_checkpoint_sha256": checkpoint_sha, "source_checkpoint_state_sha256": checkpoint["state_sha256"],
            "source_problem_ledger_sha256": file_sha(source / "screening_problem_ledger.json"),
            "source_candidate_articles": len(candidates.get("articles", [])), "source_contexts": len(expected),
            "completed_r1_contexts": len(completed), "completed_r1_pass_contexts": len(passing),
            "completed_r1_fail_contexts": len(completed) - len(passing),
            "snapshot_candidate_articles": len(articles), "new_r1_calls": 0, **counts,
            "files_sha256": {name: file_sha(snapshot / name) for name in (
                "candidates.json", "chatgpt_first_screen.json", "source_pass_context_digests.json",
                "r1_deferred_errors.json", "r1_deferred_contexts.csv")}})
        screening.save_json(snapshot / MANIFEST, manifest)
        print(json.dumps({k: v for k, v in manifest.items() if k not in {"files_sha256"}}), flush=True)
        return manifest


class CompletedR1Runner(validation.ValidationRunner):
    def __init__(self, source: Path, snapshot: Path, outputs: Path, manifest: dict, **kwargs):
        self.source = source
        self.manifest = manifest
        super().__init__(snapshot, outputs, snapshot / "reports", **kwargs)
        self.state.update(coverage="partial_completed_r1_passes", original_r1_complete=False,
                          r1_deferred={k: manifest[k] for k in ("deferred_batches", "deferred_contexts", "problem_type_counts")},
                          completed_r1_manifest=str(snapshot / MANIFEST), r1_retry="deferred_by_user_until_after_r2",
                          r2_error_policy="record_and_skip_until_after_both_r2_passes" if os.environ.get("SECOND_SCREEN_CONTINUE_ON_ERROR") == "1" else "defer_then_retry")

    def persist(self):
        # The root status must still show the original incomplete R1 checkpoint.
        self.state["updated_at"] = screening.utc_now()
        previous = {"input_digest": self.manifest["source_input_digest"],
                    "total_contexts": self.manifest["source_contexts"],
                    "candidate_articles": self.manifest["source_candidate_articles"],
                    "denominator_source": "Verified original immutable candidate packet"}
        self.state["r1_checkpoint"] = validation.checkpoint_snapshot(self.source, previous)
        self.outputs_dir.mkdir(parents=True, exist_ok=True)
        screening.save_json(self.state_path, self.state)

    def run_completed(self):
        failures = {}
        deferred_passes = {}
        with screening._exclusive_screening_stage_lock(self.source, "validation_pipeline", "orchestrator"):
            with screening._exclusive_screening_stage_lock(self.output_dir, "completed_r1", "orchestrator"):
                validate_snapshot(self.output_dir, self.source)
                self.state["stages"]["r1"] = {"status": "deferred_by_user", **self.state["r1_deferred"]}
                for stage in STAGES:
                    prerequisite = {"r3": "r2", "validation-r3": "validation-r2"}.get(stage)
                    if prerequisite in failures or prerequisite in deferred_passes:
                        self.state["stages"][stage] = {"status": "pending", "reason": f"{prerequisite} is incomplete"}
                        self.persist()
                        continue
                    print(f"Completed-R1 continuation: {stage}", flush=True)
                    try:
                        self.run_stage(stage)
                    except screening.DeferredScreeningPassComplete as exc:
                        summary = {key: value for key, value in exc.report.items() if key != "errors"}
                        deferred_passes[stage] = summary
                        self.state["stages"][stage].update(status="main_pass_complete_with_deferred",
                            completed_contexts=summary["completed_contexts"], deferred_contexts=summary["deferred_contexts"],
                            untouched_contexts=0, report=str(self.output_dir / f"{summary['track']}_second_screen_pass_report.json"))
                        self.state["stages"][stage].pop("error", None)
                        self.state.pop("error", None)
                        self.persist()
                        print(json.dumps(summary), flush=True)
                    except Exception as exc:
                        failures[stage] = validation.safe_error(exc)
                        print(json.dumps({"stage": stage, "status": "blocked", "error": failures[stage]}), flush=True)
                        # A funded/available independent track may still proceed.
                self.state.update(status="blocked" if failures else "r2_passes_complete_with_deferred" if deferred_passes else "partial_campaign_complete",
                                  current_stage="r2-r3-completed-r1", stage_errors=failures, deferred_r2_passes=deferred_passes,
                                  next_action="Resolve incomplete downstream stages" if failures else "Revisit recorded R2 errors; all untouched R2 work has been attempted" if deferred_passes else "Revisit original deferred R1 and process only its newly passing delta")
                if not failures:
                    self.state.pop("error", None)
                else:
                    self.state["error"] = {"error_code": "downstream_stages_incomplete", "reason": "Some stages remain incomplete; their durable checkpoints are preserved."}
                self.persist()
        return 2 if failures else 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-dir", type=Path, default=REPO_ROOT / "data/monthly_updates/all_history_through_2026-09-02")
    parser.add_argument("--snapshot-dir", type=Path, default=REPO_ROOT / "data/monthly_updates/completed_r1_through_2026-09-02_2026-09-09")
    parser.add_argument("--outputs-dir", type=Path, default=REPO_ROOT / "outputs")
    parser.add_argument("--prepare-only", action="store_true")
    parser.add_argument("--defer-r2-errors", action="store_true",
                        help="Log and skip R2 failures without stopping or retrying; revisit after both R2 main passes")
    parser.add_argument("--batch-size", type=int, default=8)
    args = parser.parse_args(argv)
    if args.batch_size < 1:
        parser.error("--batch-size must be positive")
    if args.defer_r2_errors:
        os.environ["SECOND_SCREEN_CONTINUE_ON_ERROR"] = "1"
    os.environ.setdefault("MPLCONFIGDIR", "/tmp/metaheart-mpl")
    try:
        manifest = prepare(args.source_dir, args.snapshot_dir)
        if args.prepare_only:
            return 0
        return CompletedR1Runner(args.source_dir, args.snapshot_dir, args.outputs_dir, manifest,
                                 batch_size=args.batch_size).run_completed()
    except Exception as exc:
        print(json.dumps({"status": "blocked", "error": validation.safe_error(exc)}), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
