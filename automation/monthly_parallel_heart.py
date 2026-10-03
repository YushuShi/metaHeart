"""Bridge the monthly comparison to Heart's source-bound native reviewers.

The complete paid GPT R1 packet is shared without another R1 call. Claude R2
and conditional Gemini R3 run in an isolated directory using the native schema,
quality gate, source verification, usage receipts and resumable checkpoints.
This module never finalizes, adjudicates or applies scientific results.
"""
from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path

from scripts import dual_screening as screening
from scripts import run_screening_validation as validation

CLAUDE_R2_MODEL = screening.CLAUDE_SECOND_MODEL
GEMINI_R3_MODEL = screening.GEMINI_FULL_TEXT_MODEL
VERSION = "monthly-heart-native-v1"


def _read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def _save_immutable(path, packet):
    if path.exists():
        if _read(path) != packet:
            raise screening.ScreeningValidationError("Monthly Heart native input changed")
        return
    screening.save_json(path, packet)


def _export(path, native_path, packet, *, second=False):
    rows = copy.deepcopy(packet["results"])
    if second:
        for row in rows:
            row["full_text_eligible"] = screening.is_full_text_candidate(row)
    screening.save_json(path, {
        "version": VERSION, "model": packet["model"],
        "native_packet": str(native_path.relative_to(path.parent)),
        "native_packet_sha256": hashlib.sha256(native_path.read_bytes()).hexdigest(),
        "input_digest": packet["input_digest"], "usage": packet["usage"],
        "results": rows,
    })


def run_native(root, run_dir, output, gateway):
    """Run real Heart review APIs; propagate failures with checkpoints intact."""
    root, run_dir, output = Path(root), Path(run_dir), Path(output)
    if root.resolve() != Path(__file__).resolve().parents[1]:
        raise RuntimeError("Heart native bridge must use its own repository")
    if output.resolve() != (run_dir / "monthly_parallel").resolve():
        raise RuntimeError("Heart validation output must remain in the current monthly run")
    candidates_path = run_dir / "candidates.json"
    primary_path = run_dir / "chatgpt_first_screen.json"
    candidates, primary = _read(candidates_path), _read(primary_path)
    expected = screening.expected_contexts(candidates)
    first_model = screening.CHATGPT_FIRST_MODEL
    # Authenticate the original full paid packet, not the common adapter's
    # PASS-only convenience packet (whose digest deliberately has another role).
    screening._validated_completed_screening_output(
        primary, track="chatgpt", stage="first", model=first_model,
        input_digest=screening.first_input_digest(candidates, first_model),
        expected=expected, candidates=candidates,
    )
    canonical_path = run_dir / "first_screen.json"
    if canonical_path.exists() and _read(canonical_path) != primary:
        raise screening.ScreeningValidationError("Canonical Heart R1 differs from paid GPT R1")
    passed = {row["context_id"] for row in primary["results"] if row["decision"] == "PASS"}
    seeded = _read(output / "r1_pass_packet.json")
    screening._require_exact_context_ids(seeded, passed, track="monthly", stage="first")
    if seeded["results"] != [row for row in primary["results"] if row["decision"] == "PASS"]:
        raise screening.ScreeningValidationError("Monthly Heart shared decisions changed")
    hashes = {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
              for p in (candidates_path, primary_path)}
    native = output / "native_heart"
    _save_immutable(native / "source_receipt.json", {
        "version": VERSION, "source_sha256": hashes,
        "models": {"r1": first_model, "r2": CLAUDE_R2_MODEL, "r3": GEMINI_R3_MODEL},
        "applies_to_app": False,
    })
    _save_immutable(native / "candidates.json", candidates)
    _save_immutable(native / "chatgpt_first_screen.json", primary)
    # Normalized files represent this successful invocation only; native shards
    # remain untouched and own resumability after any failure.
    r2_path, r3_path = output / "claude_r2_results.json", output / "gemini_r3_results.json"
    r2_path.unlink(missing_ok=True)
    r3_path.unlink(missing_ok=True)
    runtime = screening.TrackRuntime(
        name=validation.VALIDATION_TRACK, client=gateway, first_model=first_model,
        second_model=CLAUDE_R2_MODEL, full_text_model=GEMINI_R3_MODEL,
        api_style="chat_completions",
    )
    validation.require_requested_model("validation-r2", runtime.second_model)
    validation.require_requested_model("validation-r3", runtime.full_text_model)
    try:
        first = validation.share_first_screen(native, candidates, first_model)
        second = screening.run_second_track(native, candidates, first, runtime)
        screening._require_exact_context_ids(second, passed, track=runtime.name, stage="second")
        _export(r2_path, native / "claude_gemini_second_screen.json", second, second=True)
        full = validation.validation_full_text(native, runtime)
        screening.validate_full_text_packet_lineage(second, full, runtime.name, runtime.full_text_model)
        _export(r3_path, native / "claude_gemini_full_text_review.json", full)
    finally:
        for name, checksum in hashes.items():
            if hashlib.sha256((run_dir / name).read_bytes()).hexdigest() != checksum:
                raise screening.ScreeningValidationError("Primary Heart source changed during independent review")
    return {"version": VERSION, "native_output": str(native), "completed_r2": len(second["results"]),
            "completed_r3": len(full["results"]), "applies_to_app": False}
