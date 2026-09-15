#!/usr/bin/env python3
"""Retry missing R2 once, retain errors, and run gated R3 on sealed partial coverage.

Source scientific decisions and immutable candidate/R1 packets are preserved.
Each track's accepted R2 coverage is projected separately, never intersected or
presented as completion of the whole campaign. This runner stops after R3 and
never publishes or reconciles unequal coverage. Finished retry passes are not
repeated on resume; an interrupted pass resumes the original durable shards.
"""
from __future__ import annotations

import argparse
import csv
import fcntl
import json
import os
import shutil
import sys
from contextlib import contextmanager
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))
from scripts import dual_screening as s
from scripts import run_completed_r1 as original
from scripts import run_screening_validation as validation

TRACKS = ("chatgpt", "claude_gemini")
MANIFEST = "completed_r2_manifest.json"


def seal(packet):
    packet = dict(packet)
    packet.pop("packet_sha256", None)
    packet["packet_seal_version"] = 1
    packet["packet_sha256"] = s.stable_json_digest(packet)
    return packet


@contextmanager
def first_read_lock(campaign):
    # A sealed pass-only campaign may never have needed a first-stage writer.
    path = campaign / "chatgpt_first_screen.lock"
    with path.open("a+") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise s.ScreeningValidationError("R1 is active; wait before projecting source decisions") from exc
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def source_inputs(campaign):
    validation.monthly.require_candidate_generation_ready(campaign)
    with first_read_lock(campaign):
        candidates = validation._json_object(campaign / "candidates.json")
        first = validation._json_object(campaign / "chatgpt_first_screen.json")
        expected = s.expected_contexts(candidates)
        s._validated_completed_screening_output(first, track="chatgpt", stage="first",
            model=s.CHATGPT_FIRST_MODEL, input_digest=s.first_input_digest(candidates, s.CHATGPT_FIRST_MODEL),
            expected=expected, candidates=candidates)
    return candidates, first


def read_source_r2(campaign, track, candidates, first, *, allow_untouched=False):
    """Validate actual durable rows and require every missing context be recorded."""
    model = s.CHATGPT_SECOND_MODEL if track == "chatgpt" else s.CLAUDE_SECOND_MODEL
    if track == "claude_gemini":
        shared = validation._json_object(campaign / "claude_gemini_first_screen.json")
        s._validate_packet_header(shared, stage="first", track=track, expected_model=s.CHATGPT_FIRST_MODEL)
        if (shared.get("source_packet_sha256") != first.get("packet_sha256")
                or shared.get("results") != first["results"]
                or shared.get("input_digest") != first["input_digest"]
                or shared.get("usage") != s.empty_usage(s.CHATGPT_FIRST_MODEL)):
            raise s.ScreeningValidationError("Validation R2 shared R1 provenance changed")
        first = shared
    all_expected = s.expected_contexts(candidates)
    expected = {r["context_id"]: all_expected[r["context_id"]]
                for r in first["results"] if r["decision"] == "PASS"}
    digest = s.second_input_digest(candidates, first, model)
    final_path = campaign / f"{track}_second_screen.json"
    with s._exclusive_screening_stage_lock(campaign, track, "second"):
        if final_path.exists():
            packet = validation._json_object(final_path)
            s._validated_completed_screening_output(packet, track=track, stage="second", model=model,
                input_digest=digest, expected=expected, candidates=candidates, first_packet=first)
            rows = {r["context_id"]: r for r in packet["results"]}
            usage, problems, checkpoint = packet["usage"], [], packet
            source_path = final_path
        else:
            source_path = campaign / f"{track}_second_screen_progress.json"
            if allow_untouched and not source_path.exists():
                return expected, {}, s.empty_usage(model), [], {
                    "source_directory": str(campaign.resolve()), "track": track, "model": model,
                    "source_input_digest": digest, "source_contexts": len(expected),
                    "accepted_contexts": 0, "unresolved_contexts": 0, "untouched_contexts": len(expected)}
            checkpoint = validation._json_object(source_path)
            claimed = s._validated_sharded_progress_state(checkpoint, track=track, stage="second",
                model=model, input_digest=digest, expected_contexts=len(expected))
            rows = s._load_screening_result_shards(campaign, track=track, stage="second",
                model=model, input_digest=digest, expected=expected)
            if claimed != len(rows):
                raise s.ScreeningValidationError("R2 checkpoint count and durable shards disagree")
            usage = s._validated_screening_usage(checkpoint.get("usage"), model=model, label="R2 recovery source")
            if rows and usage["calls"] < 1:
                raise s.ScreeningValidationError("R2 source lacks billed usage")
            problems = checkpoint["deferred_screening_problems"]
        missing = set(expected) - set(rows)
        recorded = {cid for item in problems for cid in item.get("context_ids", [])}
        if recorded - set(expected) or missing - recorded:
            raise s.ScreeningValidationError("Missing R2 contexts lack exact source error coverage")
        audit = {"source_directory": str(campaign.resolve()), "track": track, "model": model,
            "source_input_digest": digest, "source_state_file": source_path.name,
            "source_state_sha256": original.file_sha(source_path),
            "source_accepted_results_sha256": s.stable_json_digest(sorted(rows.values(), key=lambda r: r["context_id"])),
            "source_contexts": len(expected), "accepted_contexts": len(rows), "unresolved_contexts": len(missing)}
    return expected, rows, usage, problems, audit


def validate_projection(destination, campaign, track):
    manifest = validation._json_object(destination / MANIFEST)
    if (manifest != original.sealed(manifest)
            or manifest.get("source_directory") != str(campaign.resolve())
            or manifest.get("track") != track):
        raise s.ScreeningValidationError("R2 projection manifest seal or identity changed")
    for name, digest in manifest["files_sha256"].items():
        if Path(name).name != name or original.file_sha(destination / name) != digest:
            raise s.ScreeningValidationError("Sealed R2 projection changed; preserve existing R3 work")
    return manifest


def prepare_projection(campaign, destination, track):
    if campaign.resolve() == destination.resolve():
        raise ValueError("Accepted R2 projection requires a separate directory")
    if (destination / MANIFEST).exists():
        return validate_projection(destination, campaign, track)
    if destination.exists() and any(destination.glob("*full_text*")):
        raise s.ScreeningValidationError("Unsealed projection has R3 work; refusing to replace it")
    candidates, first = source_inputs(campaign)
    expected, rows, usage, problems, audit = read_source_r2(campaign, track, candidates, first)
    ids = set(rows)
    articles = []
    for article in candidates["articles"]:
        contexts = [ctx for ctx in article.get("candidate_contexts", [])
            if s.context_id(str(article.get("pmid") or ""), ctx["exposure"], ctx["cancer"]) in ids]
        if contexts:
            articles.append({**article, "candidate_contexts": contexts})
    subset = {**candidates, "articles": articles}
    subset_expected = s.expected_contexts(subset)
    if set(subset_expected) != ids or any(subset_expected[cid] != expected[cid] for cid in ids):
        raise s.ScreeningValidationError("R2 projection changed original per-context evidence inputs")
    first_rows = [r for r in first["results"] if r["context_id"] in ids]
    if len(first_rows) != len(ids) or any(r["decision"] != "PASS" for r in first_rows):
        raise s.ScreeningValidationError("Accepted R2 source is not fully covered by verified R1 passes")
    first_reuse = {"source_directory": str(campaign.resolve()),
        "source_packet_sha256": first["packet_sha256"], "new_r1_calls": 0,
        "usage_scope": "Historical source R1 usage; already accounted in source campaign"}
    projected_first = seal({**first, "created_at": s.utc_now(),
        "input_digest": s.first_input_digest(subset, s.CHATGPT_FIRST_MODEL),
        "source_candidates": len(articles), "source_contexts": len(ids), "pass": len(ids), "fail": 0,
        "r1_reuse": first_reuse, "results": first_rows,
        "coverage": "partial_accepted_r2_contexts", "full_campaign_complete": False})
    s._validated_completed_screening_output(projected_first, track="chatgpt", stage="first",
        model=s.CHATGPT_FIRST_MODEL, input_digest=projected_first["input_digest"],
        expected=subset_expected, candidates=subset)
    destination.mkdir(parents=True, exist_ok=True)
    s.save_json(destination / "candidates.json", subset)
    s.save_json(destination / "chatgpt_first_screen.json", projected_first)
    track_first = projected_first if track == "chatgpt" else validation.share_first_screen(destination, subset, s.CHATGPT_FIRST_MODEL)
    result_rows = sorted(rows.values(), key=lambda r: r["context_id"])
    second = seal({"schema_version": 2, "created_at": s.utc_now(), "track": track, "model": audit["model"],
        "protocol_version": s.SCREENING_PROTOCOL_VERSION,
        "input_digest": s.second_input_digest(subset, track_first, audit["model"]),
        "source_first_model": track_first["model"], "source_first_input_digest": track_first["input_digest"],
        "source_first_screen_pass": len(ids), "include": sum(r["eligibility"] == "INCLUDE" for r in result_rows),
        "exclude": sum(r["eligibility"] == "EXCLUDE" for r in result_rows),
        "needs_full_text": sum(bool(r["needs_full_text"]) for r in result_rows),
        "pmcid_full_text_candidates": sum(bool(r["full_text_eligible"]) for r in result_rows),
        "usage": usage, "results": result_rows, "coverage": "partial_accepted_r2_contexts",
        "full_campaign_complete": False, "r2_reuse": {**audit, "new_r2_calls": 0,
            "usage_scope": "Historical source R2 usage; already accounted in source campaign"}})
    s._validated_completed_screening_output(second, track=track, stage="second", model=audit["model"],
        input_digest=second["input_digest"], expected=subset_expected, candidates=subset, first_packet=track_first)
    s.save_json(destination / f"{track}_second_screen.json", second)
    pending = set(expected) - ids
    errors = []
    for problem in problems:
        contexts = sorted(pending.intersection(problem.get("context_ids", [])))
        if contexts:
            errors.append({"unit_key": problem["unit_key"], "context_ids": contexts,
                "problem_type": problem.get("problem_type"), "error_summary": original.error_summary(problem),
                "last_deferred_at": problem.get("last_deferred_at"), "deferrals": problem.get("deferrals"),
                "status": "unresolved_operational_error", "scientific_decision": None})
    s.save_json(destination / "r2_remaining_errors.json", {**audit, "recorded_at": s.utc_now(), "errors": errors})
    # One row per unresolved context, even where historical retry units overlap.
    by_id = {cid: item for item in errors for cid in item["context_ids"]}
    with (destination / "r2_remaining_contexts.csv").open("w", newline="", encoding="utf-8") as handle:
        fields = ["context_id", "pmid", "exposure", "disease_scope", "problem_type", "error_summary", "status"]
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        for cid in sorted(by_id):
            pmid, exposure, disease = cid.split("|", 2)
            writer.writerow({"context_id": cid, "pmid": pmid, "exposure": exposure, "disease_scope": disease,
                **{k: by_id[cid][k] for k in ("problem_type", "error_summary", "status")}})
    names = ["candidates.json", "chatgpt_first_screen.json", f"{track}_second_screen.json",
        "r2_remaining_errors.json", "r2_remaining_contexts.csv"]
    if track != "chatgpt":
        names.append(f"{track}_first_screen.json")
    manifest = original.sealed({"schema_version": 1, "created_at": s.utc_now(), **audit,
        "coverage": "partial_accepted_r2_contexts", "full_campaign_complete": False,
        "source_r2_complete": not pending, "publication_authorized": False,
        "accepted_context_ids_sha256": s.stable_json_digest(sorted(ids)),
        "unresolved_context_ids_sha256": s.stable_json_digest(sorted(pending)),
        "gated_r3_contexts": sum(s.is_full_text_candidate(r) for r in result_rows),
        "source_candidates_sha256": original.file_sha(campaign / "candidates.json"),
        "source_first_sha256": original.file_sha(campaign / "chatgpt_first_screen.json"),
        "new_r1_calls": 0, "new_r2_calls": 0,
        "files_sha256": {name: original.file_sha(destination / name) for name in names}})
    s.save_json(destination / MANIFEST, manifest)
    return manifest


@contextmanager
def retry_environment():
    name = "SECOND_SCREEN_RETRY_DEFERRED_ONCE"
    previous = os.environ.get(name)
    os.environ[name] = "1"
    try:
        yield
    finally:
        if previous is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = previous


def run_recovery(campaign: Path, recovery_dir: Path, outputs_dir: Path, *, batch_size=8, validate_only=False):
    campaign, recovery_dir, outputs_dir = campaign.resolve(), recovery_dir.resolve(), outputs_dir.resolve()
    recovery_dir.mkdir(parents=True, exist_ok=True)
    state_path = recovery_dir / "recovery_status.json"
    state = validation._json_object(state_path) if state_path.exists() else {
        "schema_version": 1, "source_directory": str(campaign), "created_at": s.utc_now(), "tracks": {}}
    if state.get("source_directory") != str(campaign):
        raise s.ScreeningValidationError("Recovery state belongs to a different campaign")
    state.update(full_campaign_complete=False, publication_authorized=False,
        coverage="separate_partial_accepted_r2_contexts_per_track", retry_policy="one_retry_then_record_and_proceed")
    def persist():
        state["updated_at"] = s.utc_now()
        s.save_json(state_path, state)
    with s._exclusive_screening_stage_lock(campaign, "validation_pipeline", "orchestrator"):
        with s._exclusive_screening_stage_lock(campaign, "completed_r1", "orchestrator"):
            candidates, first = source_inputs(campaign)
            # Prepare shared input locally; its decisions must match the paid R1.
            validation.share_first_screen(campaign, candidates, s.CHATGPT_FIRST_MODEL)
            if validate_only:
                for track in TRACKS:
                    _expected, _rows, _usage, _problems, audit = read_source_r2(campaign, track, candidates, first, allow_untouched=True)
                    print(json.dumps({"status": "validated", **audit}), flush=True)
                return 0
            runner = validation.ValidationRunner(campaign, outputs_dir, recovery_dir / "reports", batch_size=batch_size)
            for track in TRACKS:
                track_state = state["tracks"].setdefault(track, {})
                if track_state.get("retry_finished_at"):
                    continue
                backup = recovery_dir / "before_retry" / track
                backup.mkdir(parents=True, exist_ok=True)
                for name in (f"{track}_second_screen_progress.json", f"{track}_second_screen_pass_report.json", "screening_problem_ledger.json"):
                    if (campaign / name).exists() and not (backup / name).exists():
                        shutil.copy2(campaign / name, backup / name)
                track_state.update(status="retrying_r2", retry_started_at=s.utc_now())
                persist()
                try:
                    with retry_environment():
                        runner.run_stage("r2" if track == "chatgpt" else "validation-r2")
                except s.DeferredScreeningPassComplete as exc:
                    track_state["retry_report"] = {k: v for k, v in exc.report.items() if k != "errors"}
                    track_state["status"] = "retry_complete_with_recorded_errors"
                except Exception as exc:
                    track_state.update(status="retry_blocked_with_recorded_error", retry_error=validation.safe_error(exc))
                    state["status"] = "retry_blocked_with_recorded_error"
                    persist()
                    # Corrupt lineage, failed persistence and unavailable dependencies
                    # do not seal an unfinished retry as complete on the next resume.
                    raise
                else:
                    track_state["status"] = "r2_complete"
                track_state["retry_finished_at"] = s.utc_now()
                persist()
            # Both retries finish before either independent conditional R3 stage.
            for track in TRACKS:
                track_state = state["tracks"][track]
                destination = recovery_dir / f"{track}_accepted_r2"
                try:
                    manifest = prepare_projection(campaign, destination, track)
                    track_state.update(projection_directory=str(destination),
                        accepted_contexts=manifest["accepted_contexts"], unresolved_contexts=manifest["unresolved_contexts"],
                        gated_r3_contexts=manifest["gated_r3_contexts"], status="running_r3")
                    persist()
                    r3_runner = validation.ValidationRunner(destination, destination / "outputs", destination / "reports", batch_size=batch_size)
                    r3_runner.run_stage("r3" if track == "chatgpt" else "validation-r3")
                    track_state.update(status="partial_r3_complete", r3_completed_at=s.utc_now())
                    track_state.pop("r3_error", None)
                except Exception as exc:
                    track_state.update(status="r3_blocked_with_recorded_error", r3_error=validation.safe_error(exc))
                persist()
            state["status"] = ("partial_r3_complete" if all(row["status"] == "partial_r3_complete"
                for row in state["tracks"].values()) else "partial_r3_incomplete_with_recorded_errors")
            state["next_action"] = "Reconcile unequal track coverage and remaining R1/R2 operational holds before campaign finalization"
            persist()
    return 0 if state["status"] == "partial_r3_complete" else 2


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--campaign-dir", type=Path, default=REPO_ROOT / "data/monthly_updates/completed_r1_through_2026-09-02_2026-09-09")
    parser.add_argument("--recovery-dir", type=Path, default=REPO_ROOT / "data/monthly_updates/r2_retry_then_r3_2026-09-10")
    parser.add_argument("--outputs-dir", type=Path, default=REPO_ROOT / "outputs/r2_retry_then_r3_2026-09-10")
    parser.add_argument("--batch-size", type=int, default=8)
    parser.add_argument("--validate-only", action="store_true")
    args = parser.parse_args(argv)
    if args.batch_size < 1:
        parser.error("--batch-size must be positive")
    try:
        return run_recovery(args.campaign_dir, args.recovery_dir, args.outputs_dir,
            batch_size=args.batch_size, validate_only=args.validate_only)
    except Exception as exc:
        print(json.dumps({"status": "blocked", "error": validation.safe_error(exc)}), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
