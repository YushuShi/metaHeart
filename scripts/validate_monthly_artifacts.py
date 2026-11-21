#!/usr/bin/env python3
"""Validate one exact MetaHeart screening run before it is committed."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from collections import Counter
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Callable

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))
from scripts import dual_screening as screening  # noqa: E402
from scripts import monthly_evidence_update as monthly  # noqa: E402


# Follow the screening implementation's release contract instead of duplicating a
# version literal that can silently drift when prompts or packet lineage change.
EXPECTED_PROTOCOL_VERSION = screening.SCREENING_PROTOCOL_VERSION
EXPECTED_MODELS = {
    "chatgpt": {
        "first": screening.CHATGPT_FIRST_MODEL,
        "second": screening.CHATGPT_SECOND_MODEL,
        "full_text": screening.CHATGPT_FULL_TEXT_MODEL,
    },
}
REQUIRED_REPORTS = (
    "summary.txt",
    "newStudies.txt",
    "newStudyExclusions.txt",
    "modelDiscrepancies.txt",
    "cost.txt",
)
SHA256_PATTERN = re.compile(r"[0-9a-f]{64}")


class ArtifactValidationError(ValueError):
    """A durable monthly artifact violated the release contract."""


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise ArtifactValidationError(message)


def _load_object(path: Path) -> dict[str, Any]:
    _require(path.is_file() and path.stat().st_size > 0, f"Missing artifact: {path}")
    try:
        with path.open(encoding="utf-8") as handle:
            value = json.load(handle)
    except json.JSONDecodeError as exc:
        raise ArtifactValidationError(f"Invalid JSON in {path}: {exc}") from exc
    _require(isinstance(value, dict), f"Artifact must contain a JSON object: {path}")
    return value


class _IncrementalJSONReader:
    """Decode one JSON value at a time without retaining the complete file."""

    def __init__(self, path: Path, chunk_size: int = 1024 * 1024) -> None:
        _require(path.is_file() and path.stat().st_size > 0, f"Missing artifact: {path}")
        self.path = path
        self.handle = path.open(encoding="utf-8")
        self.chunk_size = chunk_size
        self.decoder = json.JSONDecoder()
        self.buffer = ""
        self.position = 0
        self.eof = False

    def close(self) -> None:
        self.handle.close()

    def _fill(self) -> bool:
        chunk = self.handle.read(self.chunk_size)
        if chunk:
            self.buffer += chunk
            return True
        self.eof = True
        return False

    def _compact(self) -> None:
        if self.position >= self.chunk_size:
            self.buffer = self.buffer[self.position :]
            self.position = 0

    def _skip_whitespace(self) -> None:
        while True:
            while self.position < len(self.buffer) and self.buffer[
                self.position
            ].isspace():
                self.position += 1
            if self.position < len(self.buffer) or self.eof:
                self._compact()
                return
            self._fill()

    def peek(self) -> str:
        self._skip_whitespace()
        if self.position >= len(self.buffer):
            raise ArtifactValidationError(f"Unexpected end of JSON in {self.path}")
        return self.buffer[self.position]

    def expect(self, token: str) -> None:
        actual = self.peek()
        if actual != token:
            raise ArtifactValidationError(
                f"Invalid JSON in {self.path}: expected {token!r}, found {actual!r}"
            )
        self.position += 1
        self._compact()

    def decode(self) -> Any:
        self._skip_whitespace()
        start = self.position
        while True:
            try:
                value, end = self.decoder.raw_decode(self.buffer, start)
            except json.JSONDecodeError as exc:
                if not self.eof and self._fill():
                    continue
                raise ArtifactValidationError(
                    f"Invalid JSON in {self.path}: {exc}"
                ) from exc

            # A scalar ending exactly at a chunk boundary may only be a prefix
            # of a longer number/literal. Read once more before accepting it.
            if end == len(self.buffer) and not self.eof and self._fill():
                continue
            self.position = end
            self._compact()
            return value

    def finish(self) -> None:
        self._skip_whitespace()
        if self.position < len(self.buffer):
            raise ArtifactValidationError(
                f"Invalid JSON in {self.path}: trailing content"
            )
        if not self.eof:
            self._fill()
            self._skip_whitespace()
            if self.position < len(self.buffer):
                raise ArtifactValidationError(
                    f"Invalid JSON in {self.path}: trailing content"
                )


def _visit_packet_results(
    path: Path,
    visitor: Callable[[dict[str, Any], int], None],
    *,
    array_key: str = "results",
) -> tuple[dict[str, Any], int]:
    """Visit one top-level object array while retaining only other metadata."""
    reader = _IncrementalJSONReader(path)
    metadata: dict[str, Any] = {}
    result_count = 0
    saw_results = False
    seen_keys: set[str] = set()
    try:
        reader.expect("{")
        if reader.peek() == "}":
            reader.expect("}")
        else:
            while True:
                key = reader.decode()
                _require(isinstance(key, str), f"Artifact key must be a string: {path}")
                _require(key not in seen_keys, f"Artifact duplicates top-level key {key!r}: {path}")
                seen_keys.add(key)
                reader.expect(":")
                if key == array_key:
                    saw_results = True
                    reader.expect("[")
                    if reader.peek() != "]":
                        while True:
                            row = reader.decode()
                            _require(
                                isinstance(row, dict),
                                f"Every result in {path} must be an object",
                            )
                            visitor(row, result_count)
                            result_count += 1
                            delimiter = reader.peek()
                            if delimiter == "]":
                                break
                            reader.expect(",")
                    reader.expect("]")
                else:
                    metadata[key] = reader.decode()
                delimiter = reader.peek()
                if delimiter == "}":
                    reader.expect("}")
                    break
                reader.expect(",")
        reader.finish()
    finally:
        reader.close()
    _require(saw_results, f"Artifact {array_key} must be an array: {path}")
    return metadata, result_count


def _streaming_json_digest(payload: Any) -> str:
    """Hash canonical JSON without first allocating one giant encoded string."""
    digest = hashlib.sha256()
    encoder = json.JSONEncoder(
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    for chunk in encoder.iterencode(payload):
        digest.update(chunk.encode("utf-8"))
    return digest.hexdigest()


def _first_input_digest(candidates: dict[str, Any], model: str) -> str:
    return screening.first_input_digest(candidates, model)


def _second_input_digest(
    candidates: dict[str, Any], first_packet: dict[str, Any], model: str
) -> str:
    return screening.second_input_digest(candidates, first_packet, model)


def _full_text_input_digest(
    second_packet: dict[str, Any],
    model: str,
    source_manifest: dict[str, dict[str, Any]],
    manual_adjudications: dict[str, dict[str, Any]] | None,
) -> str:
    return screening.full_text_input_digest(
        second_packet,
        model,
        source_manifest,
        manual_adjudications,
    )


def _results(packet: dict[str, Any], label: str) -> dict[str, dict[str, Any]]:
    rows = packet.get("results")
    _require(isinstance(rows, list), f"{label}.results must be an array")
    indexed: dict[str, dict[str, Any]] = {}
    for row in rows:
        _require(isinstance(row, dict), f"Every {label} result must be an object")
        context_id = str(row.get("context_id") or "")
        _require(bool(context_id), f"{label} contains a blank context_id")
        _require(context_id not in indexed, f"{label} duplicates context_id {context_id}")
        indexed[context_id] = row
    return indexed


def _require_contexts(
    actual: dict[str, dict[str, Any]], expected: set[str], label: str
) -> None:
    actual_ids = set(actual)
    missing = sorted(expected - actual_ids)
    unexpected = sorted(actual_ids - expected)
    _require(
        not missing and not unexpected,
        f"{label} context mismatch; missing={missing}, unexpected={unexpected}",
    )


def _require_count(packet: dict[str, Any], key: str, expected: int, label: str) -> None:
    _require(packet.get(key) == expected, f"{label}.{key} must equal {expected}")


def _validate_usage(packet: dict[str, Any], model: str, label: str) -> None:
    usage = packet.get("usage")
    _require(isinstance(usage, dict), f"{label}.usage must be an object")
    _require(usage.get("model") == model, f"{label}.usage.model must be {model}")
    for key in ("calls", "input_tokens", "output_tokens", "reasoning_tokens"):
        value = usage.get(key)
        _require(
            isinstance(value, int) and not isinstance(value, bool) and value >= 0,
            f"{label}.usage.{key} must be a non-negative integer",
        )


def _validate_stage_header(
    packet: dict[str, Any], track: str, stage: str, label: str
) -> str:
    model = EXPECTED_MODELS[track][stage]
    _require(packet.get("schema_version") == 2, f"{label}.schema_version must be 2")
    _require(packet.get("track") == track, f"{label}.track must be {track}")
    _require(packet.get("model") == model, f"{label}.model must be {model}")
    protocol_version = screening.FIRST_SCREEN_PROTOCOL_VERSION if stage == "first" else EXPECTED_PROTOCOL_VERSION
    _require(
        packet.get("protocol_version") == protocol_version,
        f"{label}.protocol_version must be {protocol_version}",
    )
    digest = packet.get("input_digest")
    _require(
        isinstance(digest, str) and SHA256_PATTERN.fullmatch(digest) is not None,
        f"{label}.input_digest must be a lowercase SHA-256 digest",
    )
    _validate_usage(packet, model, label)
    if "packet_seal_version" in packet or "packet_sha256" in packet:
        seal_payload = dict(packet)
        recorded_seal = seal_payload.pop("packet_sha256", None)
        _require(
            packet.get("packet_seal_version") == 1
            and isinstance(recorded_seal, str)
            and SHA256_PATTERN.fullmatch(recorded_seal) is not None
            and recorded_seal == _streaming_json_digest(seal_payload),
            f"{label} packet seal is invalid",
        )
    return model


def _validate_first(
    packet: dict[str, Any], candidates: dict[str, Any], expected: set[str], track: str
) -> dict[str, dict[str, Any]]:
    label = f"{track}_first_screen"
    model = _validate_stage_header(packet, track, "first", label)
    expected_digest = _first_input_digest(candidates, model)
    _require(packet["input_digest"] == expected_digest, f"{label} input digest is stale")
    rows = _results(packet, label)
    _require_contexts(rows, expected, label)
    decisions = Counter(row.get("decision") for row in rows.values())
    _require(set(decisions) <= {"PASS", "FAIL"}, f"{label} has an invalid decision")
    _require_count(packet, "source_candidates", len(candidates["articles"]), label)
    _require_count(packet, "source_contexts", len(expected), label)
    _require_count(packet, "pass", decisions["PASS"], label)
    _require_count(packet, "fail", decisions["FAIL"], label)
    return rows


def _validate_second(
    packet: dict[str, Any],
    candidates: dict[str, Any] | None,
    first_packet: dict[str, Any],
    first_rows: dict[str, dict[str, Any]] | set[str],
    track: str,
    *,
    expected_input_digest: str | None = None,
) -> dict[str, dict[str, Any]]:
    label = f"{track}_second_screen"
    model = _validate_stage_header(packet, track, "second", label)
    _require(
        packet.get("source_first_model") == first_packet.get("model"),
        f"{label} is not linked to the current first-screen model",
    )
    _require(
        packet.get("source_first_input_digest") == first_packet.get("input_digest"),
        f"{label} is not linked to the current first-screen digest",
    )
    expected_digest = expected_input_digest
    if expected_digest is None:
        _require(candidates is not None, f"{label} needs candidates for digest validation")
        expected_digest = _second_input_digest(candidates, first_packet, model)
    _require(packet["input_digest"] == expected_digest, f"{label} input digest is stale")
    expected = (
        set(first_rows)
        if isinstance(first_rows, set)
        else {
            context_id
            for context_id, row in first_rows.items()
            if row.get("decision") == "PASS"
        }
    )
    rows = _results(packet, label)
    _require_contexts(rows, expected, label)
    eligibility = Counter(row.get("eligibility") for row in rows.values())
    _require(
        set(eligibility) <= {"INCLUDE", "EXCLUDE"},
        f"{label} has an invalid eligibility value",
    )
    _require_count(packet, "source_first_screen_pass", len(expected), label)
    _require_count(packet, "include", eligibility["INCLUDE"], label)
    _require_count(packet, "exclude", eligibility["EXCLUDE"], label)
    _require_count(
        packet,
        "needs_full_text",
        sum(bool(row.get("needs_full_text")) for row in rows.values()),
        label,
    )
    _require_count(
        packet,
        "pmcid_full_text_candidates",
        sum(bool(row.get("full_text_eligible")) for row in rows.values()),
        label,
    )
    return {
        context_id: row
        for context_id, row in rows.items()
        if screening.is_full_text_candidate(row)
    }


def _validate_full_text(
    packet: dict[str, Any], second_rows: dict[str, dict[str, Any]], track: str
) -> dict[str, dict[str, Any]]:
    label = f"{track}_full_text_review"
    _validate_stage_header(packet, track, "full_text", label)
    expected = {
        context_id
        for context_id, row in second_rows.items()
        if screening.is_full_text_candidate(row)
    }
    rows = _results(packet, label)
    _require_contexts(rows, expected, label)
    _require_count(packet, "contexts", len(expected), label)
    statuses = Counter(row.get("full_text_status") for row in rows.values())
    _require(
        all(isinstance(status, str) and status for status in statuses),
        f"{label} has an invalid full_text_status",
    )
    _require(packet.get("status_counts") == dict(statuses), f"{label}.status_counts is stale")
    return rows


def _validate_full_text_lineage(
    second_packet: dict[str, Any],
    full_text_packet: dict[str, Any],
    expected_contexts: dict[str, dict[str, Any]],
    track: str,
    expected_model: str,
) -> dict[str, Any]:
    """Validate R3 lineage with a streaming-compatible input digest.

    This mirrors ``screening.validate_full_text_packet_lineage`` but avoids its
    single giant ``json.dumps`` allocation for every R2 result.
    """
    label = f"{track}_full_text_review"
    _require(
        full_text_packet.get("source_second_model") == second_packet.get("model"),
        f"{label} is not linked to the current second-screen model",
    )
    _require(
        full_text_packet.get("source_second_input_digest")
        == second_packet.get("input_digest"),
        f"{label} is not linked to the current second-screen digest",
    )

    manifest = full_text_packet.get("source_manifest")
    _require(isinstance(manifest, dict), f"{label}.source_manifest must be an object")
    expected_pmcids = {
        str(item.get("pmcid") or "") for item in expected_contexts.values()
    }
    _require(
        set(manifest) == expected_pmcids,
        f"{label} source manifest does not match the expected PMCIDs",
    )
    for pmcid, entry in manifest.items():
        _require(isinstance(entry, dict), f"{label} manifest entry {pmcid!r} must be an object")
        status = entry.get("status")
        characters = entry.get("characters")
        sha256 = entry.get("sha256")
        _require(
            status == "full_text",
            f"{label} gated PMCID {pmcid} lacks complete verified full text (status={status!r})",
        )
        _require(
            isinstance(characters, int)
            and not isinstance(characters, bool)
            and characters >= 2000,
            f"{label} source manifest has invalid character count",
        )
        _require(
            isinstance(sha256, str) and SHA256_PATTERN.fullmatch(sha256) is not None,
            f"{label} source manifest has invalid SHA-256",
        )
        _require(isinstance(entry.get("error"), str), f"{label} source manifest has invalid error field")
        _require(not entry.get("error"), f"{label} complete PMC source {pmcid} cannot retain a retrieval error")

    _require(
        full_text_packet.get("source_manifest_digest")
        == _streaming_json_digest(manifest),
        f"{label}.source_manifest_digest is stale",
    )
    try:
        packet_adjudications = screening._manual_full_text_adjudications_from_packet(  # noqa: SLF001
            full_text_packet,
            track=track,
        )
    except screening.ScreeningValidationError as exc:
        raise ArtifactValidationError(str(exc)) from exc
    packet_manual_digest = screening.manual_full_text_adjudications_digest(
        packet_adjudications
    )
    _require(
        "manual_full_text_adjudications_digest" in full_text_packet,
        f"{label} lacks a manual-adjudication digest",
    )
    stored_manual_digest = full_text_packet.get(
        "manual_full_text_adjudications_digest"
    )
    _require(
        stored_manual_digest is None
        or (
            isinstance(stored_manual_digest, str)
            and SHA256_PATTERN.fullmatch(stored_manual_digest) is not None
        ),
        f"{label} has an invalid manual-adjudication digest",
    )
    _require(
        stored_manual_digest == packet_manual_digest,
        f"{label} manual-adjudication digest is inconsistent",
    )
    expected_digest = _full_text_input_digest(
        second_packet,
        expected_model,
        manifest,
        packet_adjudications,
    )
    _require(
        full_text_packet.get("input_digest") == expected_digest,
        f"{label}.input_digest does not match its second-screen/source lineage",
    )

    usage = full_text_packet.get("usage")
    _require(
        not expected_contexts
        or (
            isinstance(usage, dict)
            and usage.get("model") == expected_model
            and isinstance(usage.get("calls"), int)
            and not isinstance(usage.get("calls"), bool)
            and usage.get("calls", 0) >= len(expected_pmcids)
        ),
        f"{label} lacks an actual {expected_model} call for every gated PMCID",
    )
    for item in full_text_packet.get("results", []):
        context_id = str(item.get("context_id") or "")
        expected_context = expected_contexts[context_id]
        pmcid = str(item.get("pmcid") or "")
        _require(
            pmcid == str(expected_context.get("pmcid") or ""),
            f"{label} result {context_id} changed its gated PMCID",
        )
        source = manifest[pmcid]
        _require(
            item.get("pmc_source_status") == source["status"],
            f"{label} result {context_id} has inconsistent source status",
        )
        _require(
            item.get("pmc_source_sha256") == source["sha256"],
            f"{label} result {context_id} has inconsistent source digest",
        )
        _require(
            item.get("full_text_characters_reviewed") == source["characters"],
            f"{label} result {context_id} has inconsistent source length",
        )
        _require(
            item.get("third_round_status") == "COMPLETED"
            and item.get("third_round_model") == expected_model,
            f"{label} result {context_id} lacks a completed {expected_model} third-round result",
        )
    return {
        "model": full_text_packet["model"],
        "input_digest": full_text_packet["input_digest"],
    }


def _expected_canonical_final(packet: dict[str, Any]) -> dict[str, Any]:
    """Recreate the canonical packet's deterministic hierarchy enrichment."""
    enriched = dict(packet)
    enriched["results"] = [
        {
            **row,
            "direct_exposure": row.get("exposure"),
            "inherited_exposures": monthly.inherited_exposures(
                str(row.get("exposure") or "")
            ),
            "direct_disease": row.get("cancer"),
            "inherited_diseases": monthly.inherited_diseases(
                str(row.get("cancer") or "")
            ),
        }
        for row in packet.get("results", [])
    ]
    return enriched


def _validate_canonical_provider(
    canonical_without_marker: dict[str, Any], provider: dict[str, Any]
) -> None:
    _require(
        canonical_without_marker == _expected_canonical_final(provider),
        "final_screening differs from the ChatGPT final packet",
    )


def _validate_packet_alias(
    path: Path,
    provider: dict[str, Any],
    label: str,
) -> dict[str, Any]:
    """Compare a convenience alias row-by-row without loading a second packet."""
    expected_rows = provider.get("results")
    _require(isinstance(expected_rows, list), f"{label} provider results must be an array")

    def compare(row: dict[str, Any], index: int) -> None:
        _require(index < len(expected_rows), f"{label} has unexpected result {index}")
        _require(row == expected_rows[index], f"{label} result {index} differs from provider")

    metadata, count = _visit_packet_results(path, compare)
    _require(count == len(expected_rows), f"{label} result count differs from provider")
    return metadata


_CANONICAL_HIERARCHY_FIELDS = {
    "direct_exposure",
    "inherited_exposures",
    "direct_disease",
    "inherited_diseases",
}


def _canonical_row_matches(row: dict[str, Any], provider: dict[str, Any]) -> bool:
    expected_keys = set(provider) | _CANONICAL_HIERARCHY_FIELDS
    if set(row) != expected_keys:
        return False
    for key, value in provider.items():
        if key not in _CANONICAL_HIERARCHY_FIELDS and row.get(key) != value:
            return False
    return (
        row.get("direct_exposure") == provider.get("exposure")
        and row.get("inherited_exposures")
        == monthly.inherited_exposures(str(provider.get("exposure") or ""))
        and row.get("direct_disease") == provider.get("cancer")
        and row.get("inherited_diseases")
        == monthly.inherited_diseases(str(provider.get("cancer") or ""))
    )


def _validate_canonical_file(path: Path, provider: dict[str, Any]) -> None:
    """Validate the hierarchy-enriched canonical alias with bounded extra memory."""
    expected_rows = provider.get("results")
    _require(isinstance(expected_rows, list), "ChatGPT final results must be an array")

    def compare(row: dict[str, Any], index: int) -> None:
        _require(
            index < len(expected_rows)
            and _canonical_row_matches(row, expected_rows[index]),
            f"final_screening result {index} differs from the ChatGPT final packet",
        )

    metadata, count = _visit_packet_results(path, compare)
    _require(
        count == len(expected_rows),
        "final_screening result count differs from the ChatGPT final packet",
    )
    _require(
        metadata.pop("canonical_track", None) == "chatgpt",
        "final_screening must be ChatGPT-canonical",
    )
    _require(
        metadata.pop("validation_status", None)
        == screening.DEEPSEEK_VALIDATION_STATUS,
        "final_screening must record pending DeepSeek validation",
    )
    expected_metadata = {
        key: value for key, value in provider.items() if key != "results"
    }
    _require(
        metadata == expected_metadata,
        "final_screening metadata differs from the ChatGPT final packet",
    )


def _validate_exclusion_ledger(
    packet: dict[str, Any],
    final_rows: dict[str, dict[str, Any]],
) -> None:
    """Require a complete per-context ledger with the canonical simple reason."""
    _require(packet.get("schema_version") == 2, "exclusions.schema_version must be 2")
    _require(
        packet.get("canonical_track") == "chatgpt",
        "exclusions must be ChatGPT-canonical",
    )
    records = packet.get("records")
    _require(isinstance(records, list), "exclusions.records must be an array")
    _require_count(packet, "count", len(records), "exclusions")

    expected = {
        context_id: row
        for context_id, row in final_rows.items()
        if row.get("final_status") == "EXCLUDE"
    }
    indexed: dict[str, dict[str, Any]] = {}
    for record in records:
        _require(isinstance(record, dict), "Every exclusion record must be an object")
        context_id = str(record.get("context_id") or "")
        _require(bool(context_id), "Every exclusion record needs a context_id")
        _require(context_id not in indexed, f"Duplicate exclusion context: {context_id}")
        _require(context_id in expected, f"Unexpected exclusion context: {context_id}")
        indexed[context_id] = record

        final = expected[context_id]
        pmid = str(record.get("pmid") or "").strip()
        expected_pmid = str(
            final.get("pmid") or context_id.split("|", 1)[0]
        ).strip()
        _require(bool(pmid), f"Exclusion {context_id} needs a PMID")
        _require(pmid == expected_pmid, f"Exclusion {context_id} PMID differs from final")
        for field in (
            "exposure",
            "cancer",
            "screen_layer",
            "exclusion_code",
        ):
            _require(
                record.get(field) == final.get(field),
                f"Exclusion {context_id} {field} differs from final",
            )

        reason = record.get("reason")
        try:
            normalized_reason = screening.one_sentence(reason)
            normalized_final_reason = screening.one_sentence(final.get("reason"))
        except screening.ScreeningValidationError as exc:
            raise ArtifactValidationError(
                f"Exclusion {context_id} needs one simple sentence: {exc}"
            ) from exc
        _require(
            reason == normalized_reason,
            f"Exclusion {context_id} reason is not normalized",
        )
        _require(
            reason == normalized_final_reason,
            f"Exclusion {context_id} reason differs from final",
        )

    _require(
        set(indexed) == set(expected),
        "Exclusion ledger does not match the canonical final packet",
    )


def _validate_exclusion_ledger_file(
    path: Path,
    final_rows: dict[str, dict[str, Any]],
) -> None:
    """Validate the exclusion ledger one record at a time."""
    seen: set[str] = set()
    expected_count = sum(
        row.get("final_status") == "EXCLUDE" for row in final_rows.values()
    )

    def validate_record(record: dict[str, Any], _index: int) -> None:
        context_id = str(record.get("context_id") or "")
        _require(bool(context_id), "Every exclusion record needs a context_id")
        _require(context_id not in seen, f"Duplicate exclusion context: {context_id}")
        final = final_rows.get(context_id)
        _require(
            final is not None and final.get("final_status") == "EXCLUDE",
            f"Unexpected exclusion context: {context_id}",
        )
        seen.add(context_id)
        pmid = str(record.get("pmid") or "").strip()
        expected_pmid = str(
            final.get("pmid") or context_id.split("|", 1)[0]
        ).strip()
        _require(bool(pmid), f"Exclusion {context_id} needs a PMID")
        _require(pmid == expected_pmid, f"Exclusion {context_id} PMID differs from final")
        for field in ("exposure", "cancer", "screen_layer", "exclusion_code"):
            _require(
                record.get(field) == final.get(field),
                f"Exclusion {context_id} {field} differs from final",
            )
        reason = record.get("reason")
        try:
            normalized_reason = screening.one_sentence(reason)
            normalized_final_reason = screening.one_sentence(final.get("reason"))
        except screening.ScreeningValidationError as exc:
            raise ArtifactValidationError(
                f"Exclusion {context_id} needs one simple sentence: {exc}"
            ) from exc
        _require(
            reason == normalized_reason,
            f"Exclusion {context_id} reason is not normalized",
        )
        _require(
            reason == normalized_final_reason,
            f"Exclusion {context_id} reason differs from final",
        )

    metadata, count = _visit_packet_results(
        path,
        validate_record,
        array_key="records",
    )
    _require(metadata.get("schema_version") == 2, "exclusions.schema_version must be 2")
    _require(
        metadata.get("canonical_track") == "chatgpt",
        "exclusions must be ChatGPT-canonical",
    )
    _require_count(metadata, "count", count, "exclusions")
    _require(
        count == expected_count and len(seen) == expected_count,
        "Exclusion ledger does not match the canonical final packet",
    )


def _validate_lineage(
    candidates: dict[str, Any],
    first_packet: dict[str, Any],
    second_packet: dict[str, Any],
    full_text_packet: dict[str, Any],
    track: str,
) -> dict[str, Any]:
    """Delegate the content-bound chain validation to the screening contract."""
    try:
        return screening.validate_track_lineage(
            candidates,
            first_packet,
            second_packet,
            full_text_packet,
            track,
            EXPECTED_MODELS[track],
        )
    except screening.ScreeningValidationError as exc:
        raise ArtifactValidationError(str(exc)) from exc


def _validate_final(
    packet: dict[str, Any],
    expected: set[str],
    track: str,
    start: str | None,
    end: str,
    expected_lineage: dict[str, Any],
) -> dict[str, dict[str, Any]]:
    label = f"{track}_final_screening"
    _require(packet.get("schema_version") == 2, f"{label}.schema_version must be 2")
    _require(packet.get("track") == track, f"{label}.track must be {track}")
    _require(
        "publication_date_start" in packet,
        f"{label} must explicitly record its publication-date start",
    )
    _require(packet.get("publication_date_start") == start, f"{label} start date mismatch")
    _require(packet.get("publication_date_end") == end, f"{label} end date mismatch")
    _require(
        packet.get("protocol_version") == expected_lineage["protocol_version"],
        f"{label}.protocol_version does not match its screening lineage",
    )
    _require(
        packet.get("screening_models") == expected_lineage["screening_models"],
        f"{label}.screening_models does not match its screening lineage",
    )
    _require(
        packet.get("screening_input_digests")
        == expected_lineage["screening_input_digests"],
        f"{label}.screening_input_digests does not match its screening lineage",
    )
    rows = _results(packet, label)
    _require_contexts(rows, expected, label)
    statuses = Counter(row.get("final_status") for row in rows.values())
    _require(
        all(isinstance(status, str) and status for status in statuses),
        f"{label} has an invalid final_status",
    )
    _require(packet.get("counts") == dict(statuses), f"{label}.counts is stale")
    return rows


def _validate_validation_status(
    packet: dict[str, Any], start: str | None, end: str
) -> None:
    _require(packet.get("schema_version") == 1, "validation_status.schema_version must be 1")
    _require(
        "publication_date_start" in packet,
        "Validation status must explicitly record its publication-date start",
    )
    _require(packet.get("publication_date_start") == start, "Validation status start date mismatch")
    _require(packet.get("publication_date_end") == end, "Validation status end date mismatch")
    _require(packet.get("screening_mode") == "chatgpt_only", "Screening mode must be chatgpt_only")
    _require(packet.get("canonical_track") == "chatgpt", "Validation status must be ChatGPT-canonical")
    _require(packet.get("active_tracks") == ["chatgpt"], "Only ChatGPT may be active")
    validation = packet.get("validation")
    _require(isinstance(validation, dict), "validation_status.validation must be an object")
    _require(validation.get("track") == "deepseek", "Validation track must be DeepSeek")
    _require(validation.get("role") == "validation_only", "DeepSeek must be validation-only")
    _require(
        validation.get("status") == screening.DEEPSEEK_VALIDATION_STATUS,
        "DeepSeek validation must be pending gateway enablement",
    )
    _require(validation.get("results_available") is False, "DeepSeek results must be unavailable")
    _require(
        validation.get("required_models")
        == {
            "first": screening.DEEPSEEK_FIRST_MODEL,
            "second": screening.DEEPSEEK_SECOND_MODEL,
            "full_text": screening.DEEPSEEK_FULL_TEXT_MODEL,
        },
        "Pending DeepSeek model contract is incorrect",
    )
    _require(bool(validation.get("reason")), "Pending DeepSeek validation needs a reason")


def previous_month_window(today: date | None = None) -> tuple[str, str]:
    today = today or date.today()
    first_this_month = today.replace(day=1)
    end = first_this_month - timedelta(days=1)
    start = end.replace(day=1)
    return start.isoformat(), end.isoformat()


def _candidate_context_ids(
    candidates: dict[str, Any],
) -> tuple[set[str], int, int]:
    """Return only the candidate IDs needed downstream, not copied article data."""
    articles = candidates.get("articles")
    _require(isinstance(articles, list), "candidates.articles must be an array")
    identifiers: set[str] = set()
    raw_context_count = 0
    for article in articles:
        _require(isinstance(article, dict), "Every candidate article must be an object")
        pmid = str(article.get("pmid") or "")
        contexts = article.get("candidate_contexts")
        _require(isinstance(contexts, list), "candidate_contexts must be an array")
        raw_context_count += len(contexts)
        for context in contexts:
            _require(isinstance(context, dict), "Every candidate context must be an object")
            exposure = str(context.get("exposure") or "")
            disease = str(context.get("cancer") or "")
            _require(bool(pmid and exposure and disease), "Candidate context identifiers cannot be blank")
            context_id = screening.context_id(pmid, exposure, disease)
            _require(
                context_id not in identifiers,
                f"Candidate packet duplicates context identifier {context_id}",
            )
            identifiers.add(context_id)
    return identifiers, raw_context_count, len(articles)


def validate_run(
    updates_root: Path,
    reports_root: Path,
    start: str | None,
    end: str,
) -> dict[str, Any]:
    """Validate one bounded or all-history directory and its artifact graph."""
    if start is not None:
        date.fromisoformat(start)
    date.fromisoformat(end)
    run_name = (
        f"all_history_through_{end}"
        if start is None
        else f"{start}_{end}"
    )
    update_dir = updates_root / run_name
    report_dir = reports_root / run_name
    _require(update_dir.is_dir(), f"Missing exact update directory: {update_dir}")
    _require(report_dir.is_dir(), f"Missing exact report directory: {report_dir}")

    candidates = _load_object(update_dir / "candidates.json")
    _require(candidates.get("schema_version") == 1, "candidates.schema_version must be 1")
    _require(
        "publication_date_start" in candidates,
        "Candidates must explicitly record their publication-date start",
    )
    _require(candidates.get("publication_date_start") == start, "Candidate start date mismatch")
    _require(candidates.get("publication_date_end") == end, "Candidate end date mismatch")
    try:
        monthly.validate_current_discovery_scope(candidates)
    except RuntimeError as exc:
        raise ArtifactValidationError(str(exc)) from exc
    expected, raw_context_count, candidate_pmids = _candidate_context_ids(candidates)
    _require_count(candidates, "candidate_pmids", candidate_pmids, "candidates")
    _require_count(candidates, "candidate_contexts", raw_context_count, "candidates")

    validation_status = _load_object(update_dir / "validation_status.json")
    _validate_validation_status(validation_status, start, end)
    del validation_status
    for stage in ("first_screen", "second_screen", "full_text_review", "final_screening"):
        _require(
            not (update_dir / f"deepseek_{stage}.json").exists(),
            f"DeepSeek {stage} artifact must not exist while validation is pending",
        )

    # validation_status above pins this workflow to one canonical track. Validate
    # and release each giant stage before loading the next one.
    track = "chatgpt"
    models = EXPECTED_MODELS[track]
    first = _load_object(update_dir / f"{track}_first_screen.json")
    first_rows = _validate_first(first, candidates, expected, track)
    first_alias_metadata = _validate_packet_alias(
        update_dir / "first_screen.json", first, "first_screen alias"
    )
    _require(
        first_alias_metadata
        == {key: value for key, value in first.items() if key != "results"},
        "first_screen alias is not ChatGPT",
    )
    first_pass = {
        context_id
        for context_id, row in first_rows.items()
        if row.get("decision") == "PASS"
    }
    expected_second_digest = _second_input_digest(candidates, first, models["second"])
    first_link = {
        "model": first.get("model"),
        "input_digest": first.get("input_digest"),
    }
    del first_rows, first, candidates, first_alias_metadata

    second = _load_object(update_dir / f"{track}_second_screen.json")
    second_full_text_contexts = _validate_second(
        second,
        None,
        first_link,
        first_pass,
        track,
        expected_input_digest=expected_second_digest,
    )
    second_alias_metadata = _validate_packet_alias(
        update_dir / "second_screen.json", second, "second_screen alias"
    )
    _require(
        second_alias_metadata
        == {key: value for key, value in second.items() if key != "results"},
        "second_screen alias is not ChatGPT",
    )
    del first_pass, expected_second_digest, second_alias_metadata

    full_text = _load_object(update_dir / f"{track}_full_text_review.json")
    _validate_full_text(full_text, second_full_text_contexts, track)
    _validate_full_text_lineage(
        second,
        full_text,
        second_full_text_contexts,
        track,
        models["full_text"],
    )
    full_alias_metadata = _validate_packet_alias(
        update_dir / "full_text_review.json",
        full_text,
        "full_text_review alias",
    )

    pmc_status = _load_object(update_dir / "pmc_source_status.json")
    _require(pmc_status.get("schema_version") == 1, "pmc_source_status.schema_version must be 1")
    _require(
        isinstance(pmc_status.get("ncbi_requests"), int)
        and not isinstance(pmc_status.get("ncbi_requests"), bool)
        and pmc_status["ncbi_requests"] >= 0,
        "pmc_source_status.ncbi_requests must be a non-negative integer",
    )
    _require(isinstance(pmc_status.get("sources"), dict), "pmc_source_status.sources must be an object")
    reused_tracks = full_alias_metadata.get("reused_tracks")
    _require(
        isinstance(reused_tracks, list)
        and reused_tracks
        == [track for track in EXPECTED_MODELS if track in reused_tracks],
        "full_text_review.reused_tracks must be an ordered subset of the screening tracks",
    )
    alias_ncbi_requests = full_alias_metadata.get("ncbi_requests")
    _require(
        isinstance(alias_ncbi_requests, int)
        and not isinstance(alias_ncbi_requests, bool)
        and alias_ncbi_requests >= 0,
        "full_text_review.ncbi_requests must be a non-negative integer",
    )
    if reused_tracks == list(EXPECTED_MODELS):
        _require(
            alias_ncbi_requests == 0,
            "A fully reused full-text run must make zero NCBI requests",
        )
    else:
        _require(
            alias_ncbi_requests == pmc_status["ncbi_requests"],
            "full_text_review.ncbi_requests differs from pmc_source_status",
        )
    full_alias_metadata.pop("ncbi_requests", None)
    full_alias_metadata.pop("reused_tracks", None)
    _require(
        full_alias_metadata
        == {key: value for key, value in full_text.items() if key != "results"},
        "full_text_review alias is not ChatGPT",
    )
    lineage = {
        "protocol_version": EXPECTED_PROTOCOL_VERSION,
        "screening_models": {
            "first": first_link["model"],
            "second": second["model"],
            "full_text": full_text["model"],
        },
        "screening_input_digests": {
            "first": first_link["input_digest"],
            "second": second["input_digest"],
            "full_text": full_text["input_digest"],
        },
    }
    del second, second_full_text_contexts, full_text, full_alias_metadata, pmc_status

    final = _load_object(update_dir / f"{track}_final_screening.json")
    final_rows = _validate_final(final, expected, track, start, end, lineage)
    _validate_canonical_file(update_dir / "final_screening.json", final)

    _validate_exclusion_ledger_file(update_dir / "exclusions.json", final_rows)
    del final_rows, final

    discrepancies = _load_object(update_dir / "discrepancies.json")
    _require(
        discrepancies.get("canonical_track") == "chatgpt",
        "discrepancies must resolve to ChatGPT",
    )
    _require(
        discrepancies.get("validation_track") == "deepseek"
        and discrepancies.get("validation_status")
        == screening.DEEPSEEK_VALIDATION_STATUS,
        "discrepancies must record pending DeepSeek validation",
    )
    discrepancy_records = discrepancies.get("records")
    _require(isinstance(discrepancy_records, list), "discrepancies.records must be an array")
    _require_count(discrepancies, "compared_contexts", 0, "discrepancies")
    _require_count(discrepancies, "pending_contexts", len(expected), "discrepancies")
    _require_count(discrepancies, "discrepancy_count", len(discrepancy_records), "discrepancies")
    discrepancy_ids = []
    for row in discrepancy_records:
        _require(isinstance(row, dict), "Every discrepancy must be an object")
        context_id = str(row.get("context_id") or "")
        _require(context_id in expected, f"Unexpected discrepancy context: {context_id}")
        _require(row.get("canonical_resolution") == "chatgpt", "Discrepancy resolution must be ChatGPT")
        _require(isinstance(row.get("different_fields"), list) and row["different_fields"], "Discrepancy must list changed fields")
        discrepancy_ids.append(context_id)
    _require(len(discrepancy_ids) == len(set(discrepancy_ids)), "Duplicate discrepancy context")

    out_of_window = _load_object(update_dir / "out_of_window_records.json")
    _require(isinstance(out_of_window.get("records"), list), "out_of_window_records.records must be an array")
    _require_count(out_of_window, "count", len(out_of_window["records"]), "out_of_window_records")
    subtype_review = _load_object(update_dir / "exposure_subtype_review.json")
    _require(isinstance(subtype_review.get("records"), list), "exposure_subtype_review.records must be an array")
    applied = _load_object(update_dir / "applied_changes.json")
    _require(isinstance(applied.get("changes"), list), "applied_changes.changes must be an array")

    for filename in REQUIRED_REPORTS:
        path = report_dir / filename
        _require(path.is_file() and path.stat().st_size > 0, f"Missing report: {path}")

    return {
        "run": run_name,
        "update_dir": str(update_dir),
        "report_dir": str(report_dir),
        "candidate_pmids": candidate_pmids,
        "candidate_contexts": len(expected),
        "models": EXPECTED_MODELS,
        "protocol_version": EXPECTED_PROTOCOL_VERSION,
    }


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--updates-root", type=Path, default=Path("data/monthly_updates"))
    parser.add_argument("--reports-root", type=Path, default=Path("data/monthly_reports"))
    parser.add_argument("--start-date")
    parser.add_argument("--end-date")
    parser.add_argument(
        "--all-history-through",
        metavar="YYYY-MM-DD",
        help=(
            "validate the all_history_through_YYYY-MM-DD run whose durable "
            "publication-date start is null"
        ),
    )
    args = parser.parse_args()
    if args.all_history_through and (args.start_date or args.end_date):
        parser.error(
            "--all-history-through cannot be combined with --start-date or --end-date"
        )
    if bool(args.start_date) != bool(args.end_date):
        parser.error("--start-date and --end-date must be provided together")
    if args.all_history_through:
        try:
            date.fromisoformat(args.all_history_through)
        except ValueError:
            parser.error("--all-history-through must be an ISO date (YYYY-MM-DD)")
        args.start_date = None
        args.end_date = args.all_history_through
    elif not args.start_date:
        args.start_date, args.end_date = previous_month_window()
    return args


def main() -> int:
    args = parse_args()
    summary = validate_run(
        args.updates_root,
        args.reports_root,
        args.start_date,
        args.end_date,
    )
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except ArtifactValidationError as exc:
        raise SystemExit(f"Monthly artifact validation failed: {exc}") from exc
