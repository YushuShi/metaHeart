"""Durable GPT token-usage accounting for MetaHeart screening runs.

The Cornell gateway returns token counts on each successful model response.
Screening packets retain those counts, including an allocation to exposures
when one API call contains contexts for more than one exposure.  This module
turns the retained counts into a human-readable, resumable ``cost.txt``.

The dollar values are list-price estimates, not Cornell invoices.  In
particular, a gateway may apply institutional pricing that differs from the
rates supplied for this project.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable


from automation import monthly_profile


MODEL_RATES_USD_PER_MILLION: dict[str, dict[str, float]] = {
    # Cornell gateway model catalog, November 2026 (USD per million tokens).
    "gpt-6-luna": {"input": 0.10, "cached_input": 0.01, "output": 0.50},
    "gpt-6.1-sol": {"input": 2.00, "cached_input": 0.10, "output": 10.00},
    "gpt-5.6-luna": {
        "input": 0.20,
        "cached_input": 0.02,
        "output": 1.20,
    },
    "gpt-5.6-sol": {
        "input": 5.00,
        "cached_input": 0.50,
        "output": 30.00,
    },
}

STAGES = (
    ("first_screen", "First title/abstract/MeSH screen"),
    ("second_screen", "Detailed title/abstract/MeSH screen"),
    ("full_text_review", "PMC full-text review"),
)


class _StreamingJSONError(ValueError):
    """A JSON file could not be decoded incrementally."""


class _IncrementalJSONReader:
    """Decode or discard one JSON value at a time without loading the file."""

    def __init__(self, path: Path, chunk_size: int = 1024 * 1024) -> None:
        if not path.is_file() or path.stat().st_size <= 0:
            raise _StreamingJSONError(f"Missing or empty JSON file: {path}")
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
            raise _StreamingJSONError(f"Unexpected end of JSON in {self.path}")
        return self.buffer[self.position]

    def expect(self, token: str) -> None:
        actual = self.peek()
        if actual != token:
            raise _StreamingJSONError(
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
                raise _StreamingJSONError(
                    f"Invalid JSON in {self.path}: {exc}"
                ) from exc

            # A scalar ending exactly at a chunk boundary may only be a prefix
            # of a longer number or literal. Read once more before accepting it.
            if end == len(self.buffer) and not self.eof and self._fill():
                continue
            self.position = end
            self._compact()
            return value

    def finish(self) -> None:
        self._skip_whitespace()
        if self.position < len(self.buffer):
            raise _StreamingJSONError(
                f"Invalid JSON in {self.path}: trailing content"
            )
        if not self.eof:
            self._fill()
            self._skip_whitespace()
            if self.position < len(self.buffer):
                raise _StreamingJSONError(
                    f"Invalid JSON in {self.path}: trailing content"
                )


def _discard_json_value(reader: _IncrementalJSONReader) -> None:
    """Validate and discard one value while retaining only parser-sized state."""
    token = reader.peek()
    if token == "[":
        reader.expect("[")
        if reader.peek() != "]":
            while True:
                _discard_json_value(reader)
                if reader.peek() == "]":
                    break
                reader.expect(",")
        reader.expect("]")
        return
    if token == "{":
        reader.expect("{")
        if reader.peek() != "}":
            while True:
                key = reader.decode()
                if not isinstance(key, str):
                    raise _StreamingJSONError(
                        f"Invalid JSON object key in {reader.path}"
                    )
                reader.expect(":")
                _discard_json_value(reader)
                if reader.peek() == "}":
                    break
                reader.expect(",")
        reader.expect("}")
        return
    reader.decode()


def _candidate_summary(
    path: Path,
    *,
    chunk_size: int = 1024 * 1024,
) -> tuple[dict[str, Any], set[str]]:
    """Stream candidate window metadata and exposure names in one traversal."""
    metadata: dict[str, Any] = {}
    exposures: set[str] = set()
    try:
        reader = _IncrementalJSONReader(path, chunk_size=chunk_size)
    except (OSError, _StreamingJSONError):
        return metadata, exposures
    try:
        reader.expect("{")
        if reader.peek() != "}":
            while True:
                key = reader.decode()
                if not isinstance(key, str):
                    raise _StreamingJSONError(f"Invalid JSON object key in {path}")
                reader.expect(":")
                if key in {"publication_date_start", "publication_date_end"}:
                    metadata[key] = reader.decode()
                elif key == "articles":
                    reader.expect("[")
                    if reader.peek() != "]":
                        while True:
                            article = reader.decode()
                            if isinstance(article, dict):
                                contexts = article.get("candidate_contexts") or []
                                if isinstance(contexts, list):
                                    exposures.update(
                                        str(context.get("exposure") or "").strip()
                                        for context in contexts
                                        if isinstance(context, dict)
                                        and str(context.get("exposure") or "").strip()
                                    )
                            if reader.peek() == "]":
                                break
                            reader.expect(",")
                    reader.expect("]")
                else:
                    _discard_json_value(reader)
                if reader.peek() == "}":
                    break
                reader.expect(",")
        reader.expect("}")
        reader.finish()
    except (OSError, _StreamingJSONError):
        return {}, set()
    finally:
        reader.close()
    return metadata, exposures


def _top_level_dict_field(path: Path, field: str) -> dict[str, Any]:
    """Read a small top-level mapping without materializing adjacent arrays.

    Completed screening packets serialize ``usage`` before ``results``. Returning
    as soon as that field is decoded keeps stage-boundary accounting independent
    of the potentially enormous result array. Artifact integrity is enforced by
    the screening/finalization validators, not by this human-readable reporter.
    """
    try:
        reader = _IncrementalJSONReader(path)
    except (OSError, _StreamingJSONError):
        return {}
    try:
        reader.expect("{")
        if reader.peek() == "}":
            return {}
        while True:
            key = reader.decode()
            if not isinstance(key, str):
                raise _StreamingJSONError(f"Invalid JSON object key in {path}")
            reader.expect(":")
            if key == field:
                value = reader.decode()
                return value if isinstance(value, dict) else {}
            _discard_json_value(reader)
            if reader.peek() == "}":
                return {}
            reader.expect(",")
    except (OSError, _StreamingJSONError):
        return {}
    finally:
        reader.close()


def load_json(path: Path, default: Any) -> Any:
    try:
        with path.open(encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, json.JSONDecodeError):
        return default


def canonical_model(model: Any) -> str | None:
    """Resolve gateway-qualified model names to a supported priced model."""
    value = str(model or "").strip().casefold()
    for priced_model in MODEL_RATES_USD_PER_MILLION:
        if value == priced_model or value.endswith("/" + priced_model):
            return priced_model
    return None


def report_rates(rows):
    used = {row["model"] for row in rows}
    if not used:
        used = (
            {monthly_profile.MODELS["r1"], monthly_profile.MODELS["sol"]}
            if monthly_profile.enabled() else {"gpt-5.6-luna", "gpt-5.6-sol"}
        )
    for model, rates in MODEL_RATES_USD_PER_MILLION.items():
        if model in used:
            yield f"{model} | ${rates['input']:.2f} | ${rates['cached_input']:.2f} | ${rates['output']:.2f}"


def estimated_cost_usd(usage: dict[str, Any], model: Any = None) -> float:
    """Estimate list-price cost from actual response usage-token counts.

    ``cached_input_tokens`` is treated as a subset of ``input_tokens``, which
    matches the OpenAI/LiteLLM usage schema.  Reasoning tokens are already part
    of output tokens and are therefore not charged a second time.
    """
    priced_model = canonical_model(model or usage.get("model"))
    if priced_model is None:
        return 0.0
    rates = MODEL_RATES_USD_PER_MILLION[priced_model]
    input_tokens = max(0, int(usage.get("input_tokens") or 0))
    cached_tokens = min(
        input_tokens,
        max(0, int(usage.get("cached_input_tokens") or 0)),
    )
    uncached_tokens = input_tokens - cached_tokens
    output_tokens = max(0, int(usage.get("output_tokens") or 0))
    return (
        uncached_tokens * rates["input"]
        + cached_tokens * rates["cached_input"]
        + output_tokens * rates["output"]
    ) / 1_000_000


def configured_exposures(repo_root: Path) -> list[str]:
    """Return the union of the primary and both additional catalogs."""
    primary = load_json(repo_root / "static" / "exposures.json", [])
    if not isinstance(primary, list):
        primary = []
    additional = additional_configured_exposures(repo_root)
    manifest = load_json(repo_root / "data" / "exposure_revision_manifest.json", {})
    removed = {
        str(value).strip().casefold()
        for value in manifest.get("removed_exposures", [])
        if str(value).strip()
    } if isinstance(manifest, dict) else set()
    return sorted(
        {
            str(value).strip()
            for value in [*primary, *additional]
            if str(value).strip() and str(value).strip().casefold() not in removed
        },
        key=str.casefold,
    )


def additional_configured_exposures(repo_root: Path) -> list[str]:
    """Return atomics from additionalExposure.json and additionalExposureV2.json."""
    names: set[str] = set()
    for filename in ("additionalExposure.json", "additionalExposureV2.json"):
        values = load_json(repo_root / "data" / filename, {})
        if isinstance(values, dict):
            names.update(str(value).strip() for value in values)
        elif isinstance(values, list):
            names.update(
                str(item.get("exposure") or item.get("name") or "").strip()
                for item in values
                if isinstance(item, dict)
            )
    return sorted(
        {str(value).strip() for value in names if str(value).strip()},
        key=str.casefold,
    )


def candidate_exposures(output_dir: Path) -> list[str]:
    _, values = _candidate_summary(output_dir / "candidates.json")
    return sorted(values, key=str.casefold)


def _stage_usage(output_dir: Path, stage: str) -> dict[str, Any]:
    """Read usage without loading a completed packet's giant result array."""
    progress = output_dir / f"chatgpt_{stage}_progress.json"
    completed = output_dir / f"chatgpt_{stage}.json"
    if ((stage == "first_screen" and _top_level_dict_field(completed, "r1_reuse"))
            or (stage == "second_screen" and _top_level_dict_field(completed, "r2_reuse"))):
        # The source checkpoint already accounts for these historical calls.
        return {}
    if progress.is_file():
        return _top_level_dict_field(progress, "usage")
    return _top_level_dict_field(completed, "usage")


def collect_usage_rows(output_dir: Path) -> list[dict[str, Any]]:
    """Collect stage/model/exposure usage from durable screening checkpoints."""
    rows: list[dict[str, Any]] = []
    for stage, stage_label in STAGES:
        usage = _stage_usage(output_dir, stage)
        model = canonical_model(usage.get("model"))
        if model is None:
            continue
        by_exposure = usage.get("by_exposure") or {}
        if not isinstance(by_exposure, dict):
            continue
        for exposure, raw in by_exposure.items():
            if not isinstance(raw, dict):
                continue
            row = {
                "exposure": str(exposure),
                "stage": stage,
                "stage_label": stage_label,
                "model": model,
                "calls_touching_exposure": int(raw.get("calls") or 0),
                "input_tokens": int(raw.get("input_tokens") or 0),
                "cached_input_tokens": int(raw.get("cached_input_tokens") or 0),
                "output_tokens": int(raw.get("output_tokens") or 0),
                "reasoning_tokens": int(raw.get("reasoning_tokens") or 0),
            }
            row["estimated_cost_usd"] = estimated_cost_usd(row, model)
            rows.append(row)
    return sorted(
        rows,
        key=lambda row: (
            row["exposure"].casefold(),
            row["model"],
            row["stage"],
        ),
    )


def _fmt_usd(value: float) -> str:
    return f"${value:.6f}"


def _publication_window_label(candidates: dict[str, Any]) -> str:
    """Describe bounded and all-history candidate-packet windows clearly."""
    if "publication_date_start" not in candidates:
        start = "not started"
    else:
        raw_start = candidates.get("publication_date_start")
        start = (
            str(raw_start).strip()
            if raw_start is not None and str(raw_start).strip()
            else "no lower publication-date limit"
        )
    end = str(candidates.get("publication_date_end") or "not started").strip()
    return f"{start} through {end}"


def _cost_report_inputs(
    output_dir: Path,
) -> tuple[dict[str, Any], set[str], list[dict[str, Any]]]:
    candidates, candidate_set = _candidate_summary(output_dir / "candidates.json")
    return candidates, candidate_set, collect_usage_rows(output_dir)


def _render_cost_report_from_inputs(
    output_dir: Path,
    repo_root: Path,
    candidates: dict[str, Any],
    candidate_set: set[str],
    rows: list[dict[str, Any]],
    *,
    updated_at: str | None = None,
) -> str:
    exposures = configured_exposures(repo_root)
    exposures = sorted(
        set(exposures) | candidate_set | {row["exposure"] for row in rows},
        key=str.casefold,
    )

    costs: dict[tuple[str, str], float] = {}
    for row in rows:
        key = (row["exposure"], row["model"].rsplit("-", 1)[-1])
        costs[key] = costs.get(key, 0.0) + row["estimated_cost_usd"]

    timestamp = updated_at or datetime.now().astimezone().isoformat()
    complete = (output_dir / "final_screening.json").is_file() and (
        output_dir / "applied_changes.json"
    ).is_file()
    lines = [
        "MetaHeart GPT screening cost by exposure",
        "=======================================",
        f"Run: {_publication_window_label(candidates)}",
        f"Updated: {timestamp}",
        (
            "Status: complete; final screening and cache application are recorded."
            if complete
            else "Status: in progress; refreshed at completed or resumed stage "
            "boundaries and by the cost-report command."
        ),
        "",
        "ESTIMATE CAVEAT: Dollar amounts use the supplied public list prices and may "
        "differ from the amount billed by the Cornell gateway. Token counts come from "
        "successful API response usage metadata. For a shared multi-exposure call, "
        "tokens are allocated by the number of contexts for each exposure; allocations "
        "preserve the call's exact total tokens.",
        "",
        "Rates (USD per 1 million tokens)",
        "--------------------------------",
        "Model | Input | Cached input | Output",
        *report_rates(rows),
        "",
        "Per-exposure estimated cost",
        "---------------------------",
        "Exposure | Candidate this run | Luna | Sol | Total",
    ]
    for exposure in exposures:
        luna = costs.get((exposure, "luna"), 0.0)
        sol = costs.get((exposure, "sol"), 0.0)
        lines.append(
            f"{exposure} | {'yes' if exposure in candidate_set else 'no'} | "
            f"{_fmt_usd(luna)} | {_fmt_usd(sol)} | {_fmt_usd(luna + sol)}"
        )

    total_luna = sum(
        value for (exposure, model), value in costs.items() if model == "luna"
    )
    total_sol = sum(
        value for (exposure, model), value in costs.items() if model == "sol"
    )
    lines.extend(
        [
            "",
            "Run totals",
            "----------",
            f"Luna: {_fmt_usd(total_luna)}",
            f"Sol: {_fmt_usd(total_sol)}",
            f"Combined: {_fmt_usd(total_luna + total_sol)}",
            "",
            "Detailed actual-token allocation",
            "--------------------------------",
            "Exposure | Stage | Model | Calls touching exposure | Input tokens | "
            "Cached input tokens | Output tokens | Reasoning tokens | Estimated cost",
        ]
    )
    if rows:
        for row in rows:
            lines.append(
                f"{row['exposure']} | {row['stage_label']} | {row['model']} | "
                f"{row['calls_touching_exposure']} | {row['input_tokens']} | "
                f"{row['cached_input_tokens']} | {row['output_tokens']} | "
                f"{row['reasoning_tokens']} | {_fmt_usd(row['estimated_cost_usd'])}"
            )
    else:
        lines.append("No GPT API responses have been recorded for this run yet.")

    lines.extend(
        [
            "",
            "Cached input tokens are a subset of input tokens and are charged at the "
            "cached-input rate; reasoning tokens are included in output tokens and are "
            "not charged twice.",
            "No API keys or secret values are written to this file.",
        ]
    )
    return "\n".join(lines) + "\n"


def render_cost_report(
    output_dir: Path,
    repo_root: Path,
    *,
    updated_at: str | None = None,
) -> str:
    """Render all configured exposures, including zero-cost/no-candidate rows."""
    candidates, candidate_set, rows = _cost_report_inputs(output_dir)
    return _render_cost_report_from_inputs(
        output_dir,
        repo_root,
        candidates,
        candidate_set,
        rows,
        updated_at=updated_at,
    )


def _render_additional_exposure_cost_report_from_inputs(
    repo_root: Path,
    candidates: dict[str, Any],
    rows: list[dict[str, Any]],
    *,
    updated_at: str | None = None,
) -> str:
    """Render the additional-exposure view from an already bounded snapshot."""
    exposures = additional_configured_exposures(repo_root)
    costs: dict[tuple[str, str], float] = {}
    for row in rows:
        key = (row["exposure"], row["model"].rsplit("-", 1)[-1])
        costs[key] = costs.get(key, 0.0) + row["estimated_cost_usd"]
    timestamp = updated_at or datetime.now().astimezone().isoformat()
    lines = [
        "MetaHeart additional-exposure GPT cost",
        "====================================",
        f"Run: {_publication_window_label(candidates)}",
        f"Updated: {timestamp}",
        "Exposure | Luna | Sol | Total",
    ]
    for exposure in exposures:
        luna = costs.get((exposure, "luna"), 0.0)
        sol = costs.get((exposure, "sol"), 0.0)
        lines.append(
            f"{exposure} | {_fmt_usd(luna)} | {_fmt_usd(sol)} | "
            f"{_fmt_usd(luna + sol)}"
        )
    return "\n".join(lines) + "\n"


def render_additional_exposure_cost_report(
    output_dir: Path,
    repo_root: Path,
    *,
    updated_at: str | None = None,
) -> str:
    """Render exactly one cost row for every additional atomic exposure."""
    candidates, _, rows = _cost_report_inputs(output_dir)
    return _render_additional_exposure_cost_report_from_inputs(
        repo_root,
        candidates,
        rows,
        updated_at=updated_at,
    )


def _write_text_atomically(path: Path, content: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(content, encoding="utf-8")
    temporary.replace(path)
    return path


def write_additional_exposure_cost_report(
    output_dir: Path,
    repo_root: Path,
    report_path: Path | None = None,
) -> Path:
    """Atomically rewrite the dedicated additional-exposure ledger."""
    path = report_path or repo_root / "additionalExposureCost.txt"
    return _write_text_atomically(
        path,
        render_additional_exposure_cost_report(output_dir, repo_root),
    )


def write_cost_report(
    output_dir: Path,
    repo_root: Path,
    report_path: Path | None = None,
) -> Path:
    """Atomically rewrite a run's cost report and return its path."""
    path = report_path or repo_root / "cost.txt"
    return _write_text_atomically(path, render_cost_report(output_dir, repo_root))


def write_all_cost_reports(
    output_dir: Path,
    repo_root: Path,
    report_path: Path | None = None,
) -> Path:
    """Write root, additional, and optional mirrored reports from one snapshot."""
    candidates, candidate_set, rows = _cost_report_inputs(output_dir)
    timestamp = datetime.now().astimezone().isoformat()
    root_path = repo_root / "cost.txt"
    root_content = _render_cost_report_from_inputs(
        output_dir,
        repo_root,
        candidates,
        candidate_set,
        rows,
        updated_at=timestamp,
    )
    _write_text_atomically(root_path, root_content)
    _write_text_atomically(
        repo_root / "additionalExposureCost.txt",
        _render_additional_exposure_cost_report_from_inputs(
            repo_root,
            candidates,
            rows,
            updated_at=timestamp,
        ),
    )
    if report_path is not None and report_path.resolve() != root_path.resolve():
        _write_text_atomically(report_path, root_content)
    return root_path


def find_repo_root(output_dir: Path) -> Path | None:
    """Find MetaHeart's root without making temp-directory tests modify the repo."""
    for candidate in (output_dir, *output_dir.parents):
        if (candidate / "static" / "exposures.json").is_file() and (
            candidate / "scripts" / "dual_screening.py"
        ).is_file():
            return candidate
    return None


def update_cost_report_for_run(output_dir: Path) -> Path:
    """Update root ``cost.txt`` in production or a local report in test runs."""
    repo_root = find_repo_root(output_dir)
    if (output_dir / "completed_r1_manifest.json").is_file():
        # Keep this partial campaign's new spending separate from the original.
        return write_cost_report(output_dir, output_dir, output_dir / "cost.txt")
    if repo_root is None:
        # A standalone run still receives a durable report beside its packets.
        return write_cost_report(output_dir, output_dir, output_dir / "cost.txt")
    return write_all_cost_reports(output_dir, repo_root)
