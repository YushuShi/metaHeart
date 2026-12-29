#!/usr/bin/env python3
"""Discover and audit newly published MetaHeart evidence.

The workflow is deliberately resumable. Discovery writes an immutable candidate
packet before any relevance screening or saved-result mutation takes place.
"""

from __future__ import annotations

import argparse
import calendar
import concurrent.futures
import fcntl
import glob
import hashlib
import heapq
import http.client
import json
import math
import os
import re
import shutil
import sys
import tempfile
import time
import threading
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Iterable

from Bio import Entrez
from Bio.Entrez import Parser as EntrezParser
from dotenv import load_dotenv


REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))
import meta_analysis  # noqa: E402
from effect_measure import (  # noqa: E402
    baseline_risk_details,
    disease_ancestors,
    disease_hierarchy_digest,
    load_disease_registry,
)
from scripts import ncbi_resilience
from scripts import cost_accounting, dual_screening  # noqa: E402

DATA_DIR = REPO_ROOT / "data"
CACHE_DIR = REPO_ROOT / "Cached_results"
EXPOSURES_FILE = REPO_ROOT / "static" / "exposures.json"
SYNONYMS_FILE = DATA_DIR / "synonyms_cache.json"
ADDITIONAL_EXPOSURES_FILE = DATA_DIR / "additionalExposure.json"
ADDITIONAL_EXPOSURES_V2_FILE = DATA_DIR / "additionalExposureV2.json"
ADDITIONAL_EXPOSURE_FILES = (
    ADDITIONAL_EXPOSURES_FILE,
    ADDITIONAL_EXPOSURES_V2_FILE,
)
EXPOSURE_HIERARCHY_FILE = DATA_DIR / "exposure_hierarchy.json"
EXPOSURE_REVISION_FILE = DATA_DIR / "exposure_revision_manifest.json"
CANDIDATE_GENERATION_STATE_NAME = "candidate_generation_state.json"
DISCOVERY_PROGRESS_NAME = "discovery_progress.json"
DISCOVERY_EFETCH_PROGRESS_DIR_NAME = "efetch_progress"
DISCOVERY_LOCK_NAME = "discovery.lock"
DISCOVERY_CHECKPOINT_INTERVAL = 25
DISCOVERY_SEARCH_WORKERS = 1
DISCOVERY_EFETCH_BATCH_SIZE = 100

# Narrowed/reclassified current exposures are deliberately absent here: their
# already-included records receive a local classification review and must not
# trigger a fresh PubMed search.  The separate manifest field remains the
# durable audit list for that review.
REVISION_NCBI_SCOPE_FIELDS = (
    "alias_expanded_existing",
    "new_in_modified_synonyms",
    "modified_synonyms",
)

DISEASE_QUERIES = {
    "Cardiovascular disease": (
        '"total cardiovascular disease"[Title/Abstract] OR '
        '"total cardiovascular diseases"[Title/Abstract] OR '
        '"overall cardiovascular disease"[Title/Abstract] OR '
        '"overall cardiovascular diseases"[Title/Abstract] OR '
        '"cardiovascular disease"[Title/Abstract] OR '
        '"cardiovascular diseases"[Title/Abstract] OR '
        '("CVD"[Title/Abstract] AND ("cardiovascular"[Title/Abstract] OR '
        '"cardiac"[Title/Abstract] OR "vascular"[Title/Abstract]))'
    ),
    "Atherosclerotic cardiovascular disease": (
        '"atherosclerotic cardiovascular disease"[Title/Abstract] OR '
        '"atherosclerotic cardiovascular diseases"[Title/Abstract] OR '
        '"ASCVD"[Title/Abstract]'
    ),
    "Coronary heart disease": (
        '"Coronary Disease"[MeSH Terms] OR '
        '"coronary heart disease"[Title/Abstract] OR '
        '"coronary artery disease"[Title/Abstract] OR '
        '"ischemic heart disease"[Title/Abstract] OR '
        '"ischaemic heart disease"[Title/Abstract] OR '
        '(("CHD"[Title/Abstract] OR "CAD"[Title/Abstract] OR '
        '"IHD"[Title/Abstract]) AND ("coronary"[Title/Abstract] OR '
        '"ischemic heart"[Title/Abstract] OR "ischaemic heart"[Title/Abstract] OR '
        '"atherosclerotic"[Title/Abstract]))'
    ),
    "Myocardial infarction": (
        '"Myocardial Infarction"[MeSH Terms] OR '
        '"myocardial infarction"[Title/Abstract] OR '
        '"myocardial infarctions"[Title/Abstract] OR '
        '"heart attack"[Title/Abstract] OR "heart attacks"[Title/Abstract] OR '
        '(("MI"[Title/Abstract] OR "AMI"[Title/Abstract]) AND '
        '(myocardial[Title/Abstract] OR infarct*[Title/Abstract] OR '
        '"acute coronary syndrome"[Title/Abstract]))'
    ),
    "Non-ST elevation myocardial infarction": (
        '"non-ST elevation myocardial infarction"[Title/Abstract] OR '
        '"non-ST-elevation myocardial infarction"[Title/Abstract] OR '
        '"non-ST segment elevation myocardial infarction"[Title/Abstract] OR '
        '"non-ST-segment elevation myocardial infarction"[Title/Abstract] OR '
        '"non-ST elevation MI"[Title/Abstract] OR '
        '"non-ST-elevation MI"[Title/Abstract] OR "NSTEMI"[Title/Abstract]'
    ),
    "ST-elevation myocardial infarction": (
        '"ST elevation myocardial infarction"[Title/Abstract] OR '
        '"ST-elevation myocardial infarction"[Title/Abstract] OR '
        '"ST segment elevation myocardial infarction"[Title/Abstract] OR '
        '"ST-segment elevation myocardial infarction"[Title/Abstract] OR '
        '"ST elevation MI"[Title/Abstract] OR '
        '"ST-elevation MI"[Title/Abstract] OR "STEMI"[Title/Abstract]'
    ),
    "Stroke": (
        '"Stroke"[MeSH Terms] OR "stroke"[Title/Abstract] OR '
        '"strokes"[Title/Abstract] OR "cerebrovascular accident"[Title/Abstract] OR '
        '("CVA"[Title/Abstract] AND ("cerebrovascular"[Title/Abstract] OR '
        '"stroke"[Title/Abstract]))'
    ),
    "Ischemic stroke": (
        '"Brain Ischemia"[MeSH Terms] OR "Cerebral Infarction"[MeSH Terms] OR '
        '"ischemic stroke"[Title/Abstract] OR "ischaemic stroke"[Title/Abstract] OR '
        '"cerebral infarction"[Title/Abstract] OR '
        '"ischemic cerebrovascular accident"[Title/Abstract] OR '
        '"ischemic CVA"[Title/Abstract]'
    ),
    "Hemorrhagic stroke": (
        '"Cerebral Hemorrhage"[MeSH Terms] OR '
        '"Subarachnoid Hemorrhage"[MeSH Terms] OR '
        '"hemorrhagic stroke"[Title/Abstract] OR '
        '"haemorrhagic stroke"[Title/Abstract] OR '
        '"intracerebral hemorrhage"[Title/Abstract] OR '
        '"intracerebral haemorrhage"[Title/Abstract] OR '
        '"hemorrhagic cerebrovascular accident"[Title/Abstract] OR '
        '"hemorrhagic CVA"[Title/Abstract]'
    ),
    "Heart failure": (
        '"Heart Failure"[MeSH Terms] OR "heart failure"[Title/Abstract] OR '
        '"congestive heart failure"[Title/Abstract] OR '
        '(("HF"[Title/Abstract] OR "CHF"[Title/Abstract]) AND '
        '("heart"[Title/Abstract] OR "cardiac"[Title/Abstract] OR '
        '"ventricular"[Title/Abstract]))'
    ),
    "Heart failure with reduced ejection fraction": (
        '"heart failure with reduced ejection fraction"[Title/Abstract] OR '
        '"HF with reduced ejection fraction"[Title/Abstract] OR '
        '"HF with reduced EF"[Title/Abstract] OR '
        '"HFrEF"[Title/Abstract] OR "systolic heart failure"[Title/Abstract]'
    ),
    "Heart failure with preserved ejection fraction": (
        '"heart failure with preserved ejection fraction"[Title/Abstract] OR '
        '"HF with preserved ejection fraction"[Title/Abstract] OR '
        '"HF with preserved EF"[Title/Abstract] OR '
        '"HFpEF"[Title/Abstract] OR "diastolic heart failure"[Title/Abstract]'
    ),
    "Atrial fibrillation": (
        '"Atrial Fibrillation"[MeSH Terms] OR '
        '"atrial fibrillation"[Title/Abstract] OR "AFib"[Title/Abstract] OR '
        '("AF"[Title/Abstract] AND ("atrial"[Title/Abstract] OR '
        '"fibrillation"[Title/Abstract] OR "cardiac arrhythmia"[Title/Abstract]))'
    ),
    "Peripheral artery disease": (
        '"Peripheral Arterial Disease"[MeSH Terms] OR '
        '"peripheral artery disease"[Title/Abstract] OR '
        '"peripheral arterial disease"[Title/Abstract] OR '
        '"lower-extremity peripheral artery disease"[Title/Abstract] OR '
        '"lower-extremity PAD"[Title/Abstract] OR '
        '("PAD"[Title/Abstract] AND ("peripheral"[Title/Abstract] OR '
        '"arterial"[Title/Abstract] OR "vascular"[Title/Abstract] OR '
        '"lower extremity"[Title/Abstract]))'
    ),
    "Aortic stenosis": (
        '"Aortic Valve Stenosis"[MeSH Terms] OR '
        '"aortic stenosis"[Title/Abstract] OR '
        '"aortic valve stenosis"[Title/Abstract] OR '
        '"calcific aortic stenosis"[Title/Abstract] OR '
        '"calcific aortic valve stenosis"[Title/Abstract]'
    ),
    "Venous thromboembolism": (
        '"Venous Thromboembolism"[MeSH Terms] OR '
        '"Venous Thrombosis"[MeSH Terms] OR "Pulmonary Embolism"[MeSH Terms] OR '
        '"venous thromboembolism"[Title/Abstract] OR '
        '"deep vein thrombosis"[Title/Abstract] OR '
        '"deep venous thrombosis"[Title/Abstract] OR '
        '"pulmonary embolism"[Title/Abstract] OR '
        '(("VTE"[Title/Abstract] OR "DVT"[Title/Abstract] OR "PE"[Title/Abstract]) '
        'AND ("venous"[Title/Abstract] OR thromb*[Title/Abstract] OR '
        '"pulmonary"[Title/Abstract] OR embol*[Title/Abstract]))'
    ),
}

_REGISTERED_DISEASE_NAMES = tuple(
    str(record["canonical_name"]) for record in load_disease_registry()
)
if tuple(DISEASE_QUERIES) != _REGISTERED_DISEASE_NAMES:
    raise RuntimeError(
        "DISEASE_QUERIES must exactly match the ordered cardiovascular CSV registry; "
        f"queries={tuple(DISEASE_QUERIES)!r}, registry={_REGISTERED_DISEASE_NAMES!r}"
    )


def load_json(path: Path, default: Any) -> Any:
    try:
        with path.open(encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, json.JSONDecodeError):
        return default


def save_json(path: Path, data: Any, indent: int = 2, ensure_ascii: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    with temporary.open("w", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=ensure_ascii, indent=indent)
    temporary.replace(path)


def file_sha256(path: Path) -> str:
    """Return a byte-exact artifact digest."""
    return hashlib.sha256(path.read_bytes()).hexdigest()


@contextmanager
def _exclusive_discovery_lock(output_dir: Path):
    """Serialize discovery while allowing an unlocked stale lock file to resume."""
    output_dir.mkdir(parents=True, exist_ok=True)
    lock_path = output_dir / DISCOVERY_LOCK_NAME
    handle = lock_path.open("a+", encoding="utf-8")
    locked = False
    try:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError(
                "NCBI discovery is already running for this output directory"
            ) from exc
        locked = True
        handle.seek(0)
        handle.truncate()
        json.dump(
            {
                "pid": os.getpid(),
                "acquired_at": datetime.now().astimezone().isoformat(),
            },
            handle,
        )
        handle.flush()
        yield
    finally:
        if locked:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        handle.close()


def _discovery_lock_is_active(output_dir: Path) -> bool:
    """Return whether another live process currently owns the discovery lock."""
    lock_path = output_dir / DISCOVERY_LOCK_NAME
    if not lock_path.exists():
        return False
    with lock_path.open("a+", encoding="utf-8") as handle:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    return False


def require_candidate_generation_ready(
    output_dir: Path,
    *,
    allow_discovery_progress: bool = False,
) -> dict[str, Any] | None:
    """Fail closed while candidate discovery or replacement is incomplete."""
    if _discovery_lock_is_active(output_dir) and not allow_discovery_progress:
        raise RuntimeError(
            "NCBI discovery is running; wait for the discover stage before running "
            "downstream stages"
        )
    progress_path = output_dir / DISCOVERY_PROGRESS_NAME
    if progress_path.exists() and not allow_discovery_progress:
        raise RuntimeError(
            "NCBI discovery is incomplete; resume the discover stage before running "
            "downstream stages"
        )
    state_path = output_dir / CANDIDATE_GENERATION_STATE_NAME
    if not state_path.exists():
        return None
    state = load_json(state_path, {})
    if not isinstance(state, dict) or state.get("schema_version") != 1:
        raise RuntimeError("Candidate-generation state is missing or malformed")
    if state.get("status") != "resealed":
        raise RuntimeError(
            "Candidate generation is superseded and its corrective migration is incomplete"
        )
    candidate_path = output_dir / "candidates.json"
    expected_sha = str(state.get("candidate_sha256") or "")
    if (
        not re.fullmatch(r"[0-9a-f]{64}", expected_sha)
        or not candidate_path.is_file()
        or file_sha256(candidate_path) != expected_sha
    ):
        raise RuntimeError("Resealed candidate generation does not match its audit digest")
    candidates = load_json(candidate_path, {})
    if candidates.get("vocabulary_digest") != state.get("vocabulary_digest"):
        raise RuntimeError("Resealed candidate vocabulary does not match its migration state")
    return state


def previous_month(today: date | None = None) -> tuple[str, str]:
    today = today or date.today()
    first_this_month = today.replace(day=1)
    last_previous = first_this_month - timedelta(days=1)
    first_previous = last_previous.replace(day=1)
    return first_previous.isoformat(), last_previous.isoformat()


_ENTREZ_CONFIGURATION_LOCK = threading.RLock()
_ENTREZ_REJECTED_KEY_DIGEST: str | None = None


def _ncbi_error_is_http_400(error: BaseException) -> bool:
    seen = set()
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        if getattr(error, "code", None) == 400 or re.search(
            r"\b(?:HTTP(?:\s+Error)?|status(?:\s+code)?)\s*[:=]?\s*400\b",
            str(error), re.IGNORECASE,
        ):
            return True
        error = error.__cause__ or error.__context__
    return False


def reject_invalid_ncbi_api_key(error: BaseException, attempted_api_key: str | None) -> bool:
    """Retry a keyed HTTP 400 publicly; an unkeyed failure still propagates."""
    global _ENTREZ_REJECTED_KEY_DIGEST
    if ncbi_resilience.handle_throttle(error, attempted_api_key, Entrez):
        return True
    if not attempted_api_key or not _ncbi_error_is_http_400(error):
        return False
    digest = hashlib.sha256(attempted_api_key.encode("utf-8")).hexdigest()
    with _ENTREZ_CONFIGURATION_LOCK:
        first = _ENTREZ_REJECTED_KEY_DIGEST != digest
        _ENTREZ_REJECTED_KEY_DIGEST = digest
        if Entrez.api_key == attempted_api_key:
            Entrez.api_key = None
    if first:
        print("WARNING: NCBI_API_KEY was rejected (HTTP 400). Continuing through "
              "NCBI's public rate-limited endpoint.", flush=True)
    return True


_NCBI_RATE_LOCK = threading.Lock()
_NCBI_LAST_REQUEST_AT: float | None = None
_NCBI_RATE_SLEEP = time.sleep


def wait_for_ncbi_request_slot() -> None:
    """Serialize request starts below the public/keyed E-utilities limits."""
    global _NCBI_LAST_REQUEST_AT
    with _NCBI_RATE_LOCK:
        ncbi_resilience.wait_for_cooldown()
        interval = ncbi_resilience.request_interval(0.11 if Entrez.api_key else 0.37, keyed=bool(Entrez.api_key))
        now = time.monotonic()
        if _NCBI_LAST_REQUEST_AT is not None:
            delay = _NCBI_LAST_REQUEST_AT + interval - now
            if delay > 0:
                _NCBI_RATE_SLEEP(delay)
                now = time.monotonic()
        if ncbi_resilience.wait_for_cooldown():
            now = time.monotonic()
        _NCBI_LAST_REQUEST_AT = now


def configure_entrez(*, validate_api_key: bool = True) -> str:
    """Configure optional NCBI credentials with bounded, paced public fallback."""
    with _ENTREZ_CONFIGURATION_LOCK:
        load_dotenv(REPO_ROOT / "mykey.env", override=True)
        Entrez.email = (os.getenv("NCBI_EMAIL") or "").strip() or (os.getenv("PUBMED_EMAIL") or "").strip()
        requested_key = (os.getenv("NCBI_API_KEY") or "").strip() or (os.getenv("PUBMED_API_KEY") or "").strip() or None
        Entrez.max_tries = 1
        if not Entrez.email:
            raise RuntimeError("NCBI_EMAIL (or PUBMED_EMAIL) is not configured")
        if not requested_key or ncbi_resilience.is_throttled(requested_key):
            Entrez.api_key = None
            return "throttled_http_429" if requested_key else "not_configured"
        key_digest = hashlib.sha256(requested_key.encode("utf-8")).hexdigest()
        if _ENTREZ_REJECTED_KEY_DIGEST == key_digest:
            Entrez.api_key = None
            return "rejected_http_400"
        if ncbi_resilience.configure_key(Entrez, requested_key) is None:
            return "throttled_http_429"
        if not validate_api_key:
            # Included-only metadata refresh must never issue ESearch.
            return "configured_not_validated"
        status = ncbi_resilience.validate_key(
            Entrez, term="cardiovascular disease", wait=wait_for_ncbi_request_slot,
            key_error=reject_invalid_ncbi_api_key, retryable=retryable_entrez_error,
        )
        return status


def safe_context_part(value: Any) -> str:
    return re.sub(r"[^a-zA-Z0-9]+", "_", str(value or "").casefold()).strip("_")


def saved_contexts() -> set[tuple[str, str, str]]:
    """Return saved PMID/exposure/disease contexts, never PMID-only exclusions.

    One article may report several requested exposures. Saving one context must
    not prevent a later search from screening another context from the same
    PMID.
    """
    values: set[tuple[str, str, str]] = set()
    for filename in glob.glob(str(CACHE_DIR / "**" / "*.json"), recursive=True):
        path = Path(filename)
        cached = load_json(path, {})
        if not isinstance(cached, dict):
            continue
        displayed_exposure = str(cached.get("exposure") or path.parent.name)
        displayed_disease = str(
            cached.get("disease") or cached.get("cancer") or "unknown_disease"
        )
        for study in cached.get("studies", []):
            pmid = str(study.get("PMID") or "").strip()
            if pmid and pmid.lower() not in {"none", "nan"}:
                direct_exposure = safe_context_part(
                    study.get("Direct Exposure") or displayed_exposure
                )
                direct_disease = safe_context_part(
                    study.get("Direct Disease") or displayed_disease
                )
                values.add((pmid, direct_exposure, direct_disease))
    return values


def clean_search_term(term: str) -> str:
    return re.sub(r"\s+", " ", str(term or "")).strip().strip('"')


def bacterial_genus_initial_aliases(
    exposure: str,
    entry: dict[str, Any] | None,
) -> list[str]:
    """Generate reviewed shorthand only for opt-in bacterial species entries."""
    if not isinstance(entry, dict) or entry.get("taxonomy") != "bacterial_species":
        return []
    match = re.fullmatch(r"([A-Z][A-Za-z-]+)\s+(.+)", str(exposure).strip())
    if not match:
        # A genus-only exposure has no species epithet to abbreviate safely.
        return []
    genus, remainder = match.groups()
    initial = genus[0].upper()
    return [f"{initial}. {remainder}", f"{initial}.{remainder}"]


def _split_catalog_scalar(value: Any, exposure: str, field: str) -> list[str]:
    """Split legacy comma-delimited aliases, rejecting atomic comma syntax.

    Chemical locants such as ``1,4-`` and ``N,N-`` use an unspaced comma.
    Treating those values as a legacy scalar alias list silently fragments the
    reviewed term.  Such aliases must be represented by a list-valued field
    (preferably ``search_terms``), where commas are preserved verbatim.
    """
    text = str(value or "")
    if re.search(r",(?=\S)", text):
        raise ValueError(
            f"Exposure {exposure!r} field {field!r} contains an atomic "
            "comma-bearing term in a scalar value; move the exact term to a "
            "list-valued search_terms field"
        )
    return [part for part in text.split(",") if part.strip()]


def current_exposure_names() -> list[str]:
    values = load_json(EXPOSURES_FILE, [])
    if not isinstance(values, list):
        raise ValueError("static/exposures.json must be a JSON array")
    return [str(value) for value in values if str(value).strip()]


def additional_exposure_catalog() -> dict[str, dict[str, Any]]:
    """Return both additional catalogs in stable V1-then-V2 order."""
    merged: dict[str, dict[str, Any]] = {}
    owner_by_key: dict[str, Path] = {}
    for path in ADDITIONAL_EXPOSURE_FILES:
        raw = load_json(path, {})
        if not isinstance(raw, dict):
            raise ValueError(f"data/{path.name} must be a JSON object")
        for raw_name, entry in raw.items():
            name = str(raw_name).strip()
            if not name:
                continue
            key = name.casefold()
            if key in owner_by_key:
                raise ValueError(
                    f"Additional exposure {name!r} is duplicated between "
                    f"data/{owner_by_key[key].name} and data/{path.name}"
                )
            owner_by_key[key] = path
            merged[name] = (
                dict(entry) if isinstance(entry, dict) else {"core": entry}
            )
    return merged


def revision_manifest() -> dict[str, Any]:
    raw = load_json(EXPOSURE_REVISION_FILE, {})
    if not isinstance(raw, dict):
        raise ValueError("data/exposure_revision_manifest.json must be a JSON object")
    return raw


def removed_exposure_names() -> set[str]:
    """Return canonical exposure names explicitly retired by the protocol."""
    values = revision_manifest().get("removed_exposures", [])
    if not isinstance(values, list) or not all(
        isinstance(value, str) for value in values
    ):
        raise ValueError("Revision manifest removed_exposures must be a string list")
    return {value.strip().casefold() for value in values if value.strip()}


def _revision_group_names(field_names: tuple[str, ...]) -> set[str]:
    raw = revision_manifest()
    groups = raw.get("sets") if isinstance(raw.get("sets"), dict) else raw
    selected: set[str] = set()
    for field in field_names:
        values = groups.get(field, [])
        if values is None:
            continue
        if not isinstance(values, list) or not all(isinstance(value, str) for value in values):
            raise ValueError(f"Revision manifest field {field!r} must be a string list")
        selected.update(value.strip().casefold() for value in values if value.strip())
    return selected


def revision_ncbi_scope_names() -> set[str]:
    """Return only changed current exposures authorized for a new NCBI search."""
    selected = _revision_group_names(REVISION_NCBI_SCOPE_FIELDS)
    if not selected:
        raise ValueError("Revision manifest selects no current exposures for NCBI search")
    return selected


def reclassification_scope_names() -> set[str]:
    """Return narrowed/reclassified current exposures for included-only review."""
    return _revision_group_names(("alias_narrowed_or_reclassified",))


def reclassification_targets() -> dict[str, list[str]]:
    """Return the approved source-to-target classification map."""
    raw = revision_manifest().get("reclassification_targets", {})
    if not isinstance(raw, dict):
        raise ValueError("Revision manifest reclassification_targets must be an object")
    current_by_key = {name.casefold(): name for name in current_exposure_names()}
    additional_by_key = {
        name.casefold(): name for name in additional_exposure_catalog()
    }
    searchable_by_key = {**current_by_key, **additional_by_key}
    scope = reclassification_scope_names()
    targets: dict[str, list[str]] = {}
    for source_key in sorted(scope):
        source = current_by_key.get(source_key)
        if not source:
            raise ValueError(
                f"Reclassification source {source_key!r} is not a current exposure"
            )
        values = raw.get(source)
        if not isinstance(values, list) or not values:
            raise ValueError(
                f"Reclassification source {source!r} requires at least one target"
            )
        resolved: list[str] = []
        for value in values:
            target = searchable_by_key.get(str(value).strip().casefold())
            if not target:
                raise ValueError(
                    f"Reclassification target {value!r} for {source!r} is not searchable"
                )
            if target.casefold() == source.casefold():
                raise ValueError(f"Reclassification source {source!r} cannot target itself")
            if target not in resolved:
                resolved.append(target)
        targets[source] = resolved
    return targets


def _canonical_cache_paths(exposure: str, cancer: str) -> list[Path]:
    safe_exposure = re.sub(r"[^a-zA-Z0-9]+", "_", exposure.lower()).strip("_")
    safe_cancer = re.sub(r"[^a-zA-Z0-9]+", "_", cancer.lower()).strip("_")
    return [
        CACHE_DIR / safe_exposure / f"{safe_cancer}_incidence_true_{suffix}.json"
        for suffix in ("all", "core")
    ]


def _load_required_json_object(path: Path, label: str = "JSON file") -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"{label} {path} is unreadable or invalid JSON: {exc}") from exc
    if not isinstance(value, dict):
        raise ValueError(f"{label} {path} must be a JSON object")
    return value


def _normalised_comparison(value: Any) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(value or "").casefold()).strip()


def _source_record_id(source: str, cancer: str, study: dict[str, Any]) -> str:
    """Identify one already-included direct effect in both all/core caches."""
    payload = {
        "source": source,
        "cancer": cancer,
        "pmid": str(study.get("PMID") or ""),
        "direct_exposure": str(study.get("Direct Exposure") or source),
        "direct_disease": str(study.get("Direct Disease") or cancer),
        "effect_type": str(study.get("Effect Type") or "").upper(),
        "effect_size": study.get("Effect Size"),
        "ci_lower": study.get("Lower CI"),
        "ci_upper": study.get("Upper CI"),
        "comparison": _normalised_comparison(
            study.get("comparison_type")
            or (study.get("extraction_supporting_text") or {}).get("exposure_definition")
        ),
    }
    material = json.dumps(
        payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str
    )
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def _canonical_digest(value: Any) -> str:
    """Return a stable digest for durable scope and lineage comparisons."""
    encoder = json.JSONEncoder(
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
        default=str,
    )
    digest = hashlib.sha256()
    for chunk in encoder.iterencode(value):
        digest.update(chunk.encode("utf-8"))
    return digest.hexdigest()


def _reclassification_source_digest(
    records: list[dict[str, Any]],
    targets: dict[str, list[str]],
) -> str:
    return _canonical_digest({"records": records, "targets": targets})


def included_reclassification_records() -> list[dict[str, Any]]:
    """Load the validated union of direct effects in both all/core caches.

    The two canonical variants occasionally diverge after an interrupted legacy
    run.  Choosing the first file would silently omit a source effect from the
    included-only review, so membership is unioned by the same-effect record ID
    and the contributing cache variants are retained in the immutable packet.
    """
    records: dict[str, dict[str, Any]] = {}
    for source in reclassification_targets():
        for cancer in DISEASE_QUERIES:
            for cache_path in _canonical_cache_paths(source, cancer):
                if not cache_path.exists():
                    continue
                cached = _load_required_json_object(cache_path, "Included cache")
                variant = cache_path.stem.rsplit("_", 1)[-1]
                for study in cached.get("studies", []):
                    if not isinstance(study, dict):
                        continue
                    pmid = str(study.get("PMID") or "").strip()
                    if not pmid or pmid.casefold() in {"none", "nan"}:
                        continue
                    direct = str(study.get("Direct Exposure") or source).strip()
                    direct_disease = str(
                        study.get("Direct Disease") or cancer
                    ).strip()
                    # Child evidence already rolled into a parent is not a direct
                    # source record and must never be reclassified a second time.
                    if (
                        direct.casefold() != source.casefold()
                        or direct_disease.casefold() != cancer.casefold()
                    ):
                        continue
                    record_id = _source_record_id(source, cancer, study)
                    if record_id not in records:
                        records[record_id] = {
                            "source_record_id": record_id,
                            "source_exposure": source,
                            "cancer": cancer,
                            "outcome": "Incidence",
                            "pmid": pmid,
                            "source_study": study,
                            "source_cache_variants": [],
                        }
                    variants = records[record_id]["source_cache_variants"]
                    if variant not in variants:
                        variants.append(variant)
                        variants.sort()
    return sorted(
        records.values(),
        key=lambda item: (
            item["source_exposure"].casefold(),
            item["cancer"].casefold(),
            not item["pmid"].isdigit(),
            int(item["pmid"]) if item["pmid"].isdigit() else item["pmid"],
            item["source_record_id"],
        ),
    )


def _reclassification_context_roles(
    source_records: list[dict[str, Any]],
    targets: dict[str, list[str]],
) -> dict[str, dict[tuple[str, str], dict[str, set[str]]]]:
    """Describe why each included PMID/exposure context is being screened."""
    roles: dict[str, dict[tuple[str, str], dict[str, set[str]]]] = defaultdict(dict)

    def add(
        pmid: str,
        exposure: str,
        cancer: str,
        role: str,
        source: str,
    ) -> None:
        detail = roles[pmid].setdefault(
            (exposure, cancer),
            {"roles": set(), "sources": set()},
        )
        detail["roles"].add(role)
        detail["sources"].add(source)

    for record in source_records:
        source = str(record["source_exposure"])
        cancer = str(record["cancer"])
        pmid = str(record["pmid"])
        add(pmid, source, cancer, "source", source)
        for target in targets[source]:
            add(pmid, target, cancer, "approved_target", source)
    return roles


def _serialise_reclassification_context(
    exposure: str,
    cancer: str,
    detail: dict[str, set[str]],
) -> dict[str, Any]:
    role_order = {"source": 0, "approved_target": 1}
    return {
        "exposure": exposure,
        "cancer": cancer,
        "outcome": "Incidence",
        "reclassification_roles": sorted(
            detail["roles"], key=lambda role: (role_order.get(role, 99), role)
        ),
        "reclassification_sources": sorted(detail["sources"], key=str.casefold),
    }


def exposure_terms(
    catalog: str = "combined",
    *,
    revision_aware: bool = False,
) -> dict[str, list[str]]:
    if catalog not in {"current", "additional", "combined"}:
        raise ValueError(f"Unsupported exposure catalog: {catalog!r}")
    current = current_exposure_names()
    synonyms = load_json(SYNONYMS_FILE, {})
    additional = (
        additional_exposure_catalog()
        if catalog in {"additional", "combined"} or revision_aware
        else {}
    )
    current_casefold = {name.casefold(): name for name in current}
    collisions = sorted(name for name in additional if name.casefold() in current_casefold)
    if collisions:
        raise ValueError(
            "Additional exposure catalogs duplicate current canonical exposures: "
            + ", ".join(collisions)
        )
    exposures = []
    if catalog in {"current", "combined"}:
        exposures.extend(current)
    if catalog in {"additional", "combined"}:
        exposures.extend(additional)
    if revision_aware:
        selected_current = revision_ncbi_scope_names()
        unknown = sorted(selected_current.difference(current_casefold))
        if unknown:
            raise ValueError(
                "Revision manifest names are not current canonical exposures: "
                + ", ".join(unknown)
            )
        # A revision run searches expanded/new current entries plus both complete
        # additional catalogs. Narrowed entries are intentionally local.
        exposures = [
            name for name in current if name.casefold() in selected_current
        ] + list(additional)
    synonyms_by_name = {
        str(name).casefold(): value for name, value in synonyms.items()
    }
    additional_by_name = {
        str(name).casefold(): value for name, value in additional.items()
    }
    removed = removed_exposure_names()
    prohibited = [name for name in exposures if name.casefold() in removed]
    if prohibited:
        raise ValueError(
            "Removed exposure(s) cannot enter discovery: "
            + ", ".join(prohibited)
        )
    result: dict[str, list[str]] = {}
    for exposure in exposures:
        key = str(exposure).casefold()
        cache_entry = additional_by_name.get(key, synonyms_by_name.get(key, {}))
        terms = (
            [str(exposure)]
            if not isinstance(cache_entry, dict)
            or cache_entry.get("include_canonical_in_search", True)
            else []
        )
        if isinstance(cache_entry, dict):
            terms.extend(bacterial_genus_initial_aliases(str(exposure), cache_entry))
            # ``guarded`` terms are deliberately broad discovery hooks that
            # must survive Luna/Sol classification; they are not promoted to
            # interchangeable UI aliases. ``downstream``/``related`` remain
            # explicit discovery terms rather than canonical aliases.
            fields = ["core", "downstream", "related", "search_terms"]
            if cache_entry.get("include_guarded_in_search", True):
                fields.insert(1, "guarded")
            for field in fields:
                value = cache_entry.get(field, "")
                if isinstance(value, list):
                    terms.extend(value)
                else:
                    terms.extend(_split_catalog_scalar(value, str(exposure), field))
            approved_short = cache_entry.get("approved_short_search_terms", [])
            if not isinstance(approved_short, list) or not all(
                isinstance(value, str) for value in approved_short
            ):
                raise ValueError(
                    f"Exposure {exposure!r} approved_short_search_terms must be a string list"
                )
            terms.extend(approved_short)
            approved_short_keys = {
                clean_search_term(value).casefold()
                for value in approved_short
                if clean_search_term(value)
            }
        else:
            terms.extend(
                _split_catalog_scalar(cache_entry, str(exposure), "<entry>")
            )
            approved_short_keys = set()
        seen: set[str] = set()
        cleaned: list[str] = []
        for raw_term in terms:
            term = clean_search_term(raw_term)
            key = term.casefold()
            if (len(term) >= 3 or key in approved_short_keys) and key not in seen:
                cleaned.append(term)
                seen.add(key)
        # Keep the explicitly reviewed vocabulary intact. The longest current
        # lists remain comfortably within PubMed's query-size limits.
        result[str(exposure)] = cleaned[:60]
    return result


def exposure_vocabulary_digest(terms: dict[str, list[str]]) -> str:
    """Bind reusable discovery packets to the exact reviewed vocabulary."""
    payload = json.dumps(terms, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def disease_query_digest() -> str:
    """Bind reusable discovery packets to the ordered endpoint query registry."""
    payload = json.dumps(
        list(DISEASE_QUERIES.items()),
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def discovery_context_manifest(exposures: Iterable[str]) -> list[dict[str, str]]:
    """Return the ordered exposure/disease incidence scope for discovery."""
    return [
        {"exposure": exposure, "cancer": disease, "outcome": "Incidence"}
        for exposure in exposures
        for disease in DISEASE_QUERIES
    ]


def discovery_search_context_id(exposure: str, disease: str) -> str:
    """Return a stable checkpoint key for one direct NCBI search context."""
    material = json.dumps(
        [str(exposure), str(disease)],
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def discovery_progress_input_digest(
    *,
    start_date: str | None,
    end_date: str,
    catalog: str,
    revision_aware: bool,
    rescreen_saved_contexts: bool,
    selected_exposures: list[str] | None,
    searched_exposures: list[str],
    vocabulary_digest: str,
) -> str:
    """Bind resumable NCBI progress to the exact immutable search contract."""
    payload = {
        "publication_date_start": start_date,
        "publication_date_end": end_date,
        "catalog": catalog,
        "revision_aware": bool(revision_aware),
        "rescreen_saved_contexts": bool(rescreen_saved_contexts),
        "selected_exposures": selected_exposures,
        "searched_exposures": searched_exposures,
        "vocabulary_digest": vocabulary_digest,
        "disease_query_digest": disease_query_digest(),
    }
    material = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def _load_discovery_progress(path: Path) -> dict[str, Any]:
    """Load an existing checkpoint strictly so interrupted work is never erased."""
    if not path.exists():
        return {}
    try:
        with path.open(encoding="utf-8") as handle:
            checkpoint = json.load(handle)
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(
            "Discovery checkpoint is unreadable; preserve it for audit or remove it "
            f"explicitly to restart discovery: {path}"
        ) from exc
    if not isinstance(checkpoint, dict):
        raise RuntimeError(
            "Discovery checkpoint must contain a JSON object; preserve it for audit "
            f"or remove it explicitly to restart discovery: {path}"
        )
    return checkpoint


def _normalise_esearch_overlap_audit(audit: dict[str, Any]) -> dict[str, Any]:
    """Validate overlap accounting and upgrade pre-overlap checkpoint rows.

    PubMed's ``pdat`` matching can place one PMID in two adjacent, nominally
    disjoint date leaves. The complete result is therefore the union of leaf
    PMIDs, not necessarily the sum of leaf Counts. Older checkpoint rows were
    only sealable when those values were equal, so they can be upgraded with a
    zero-overlap audit without repeating their NCBI searches.
    """
    if not isinstance(audit, dict):
        raise ValueError("ESearch audit must be an object")
    normalised = dict(audit)
    reported_count = normalised.get("reported_count")
    leaves = normalised.get("leaf_intervals")
    if (
        isinstance(reported_count, bool)
        or not isinstance(reported_count, int)
        or reported_count < 0
        or not isinstance(leaves, list)
    ):
        raise ValueError("ESearch root or leaf count is malformed")

    leaf_reported_count_sum = 0
    for leaf in leaves:
        if not isinstance(leaf, dict):
            raise ValueError("ESearch leaf audit must be an object")
        leaf_count = leaf.get("reported_count")
        if (
            isinstance(leaf_count, bool)
            or not isinstance(leaf_count, int)
            or leaf_count < 0
            or leaf.get("returned_unique_pmids") != leaf_count
        ):
            raise ValueError("ESearch leaf Count/unique PMID audit is malformed")
        leaf_reported_count_sum += leaf_count

    overlap_pmids_deduplicated = leaf_reported_count_sum - reported_count
    if overlap_pmids_deduplicated < 0:
        raise ValueError("ESearch leaf Counts do not cover the root Count")

    recorded_leaf_sum = normalised.get("leaf_reported_count_sum")
    recorded_overlap = normalised.get("overlap_pmids_deduplicated")
    if recorded_leaf_sum is None and recorded_overlap is None:
        # Before overlap-aware traversal, a row with a nonzero difference could
        # not pass the parent/child invariant and therefore cannot be legacy.
        if overlap_pmids_deduplicated != 0:
            raise ValueError("ESearch overlap accounting is missing")
        recorded_leaf_sum = leaf_reported_count_sum
        recorded_overlap = 0
    if (
        isinstance(recorded_leaf_sum, bool)
        or not isinstance(recorded_leaf_sum, int)
        or recorded_leaf_sum != leaf_reported_count_sum
        or isinstance(recorded_overlap, bool)
        or not isinstance(recorded_overlap, int)
        or recorded_overlap != overlap_pmids_deduplicated
    ):
        raise ValueError("ESearch overlap accounting is inconsistent")

    split_intervals = normalised.get("split_intervals")
    if split_intervals is None:
        # Legacy successful split traversals necessarily had zero overlap.
        if overlap_pmids_deduplicated != 0:
            raise ValueError("ESearch split overlap audit is missing")
        split_intervals = []
    if not isinstance(split_intervals, list):
        raise ValueError("ESearch split interval audit is malformed")
    split_overlap_sum = 0
    for split in split_intervals:
        if not isinstance(split, dict):
            raise ValueError("ESearch split interval audit is malformed")
        parent_count = split.get("parent_reported_count")
        left_count = split.get("left_reported_count")
        right_count = split.get("right_reported_count")
        child_sum = split.get("child_reported_count_sum")
        child_unique = split.get("returned_unique_pmids")
        split_overlap = split.get("overlap_pmids_deduplicated")
        values = (
            parent_count,
            left_count,
            right_count,
            child_sum,
            child_unique,
            split_overlap,
        )
        if (
            any(isinstance(value, bool) or not isinstance(value, int) for value in values)
            or any(value < 0 for value in values)
            or child_sum != left_count + right_count
            or child_unique != parent_count
            or split_overlap != child_sum - child_unique
            or split.get("complete") is not True
        ):
            raise ValueError("ESearch split overlap accounting is inconsistent")
        split_overlap_sum += split_overlap
    if split_overlap_sum != overlap_pmids_deduplicated:
        raise ValueError("ESearch split and root overlap accounting disagree")

    normalised["leaf_reported_count_sum"] = leaf_reported_count_sum
    normalised["overlap_pmids_deduplicated"] = overlap_pmids_deduplicated
    normalised["split_intervals"] = split_intervals
    return normalised


def _validated_discovery_progress_rows(
    checkpoint: dict[str, Any],
    *,
    input_digest: str,
    jobs_by_context: dict[str, tuple[str, str, str]],
) -> tuple[dict[str, dict[str, Any]], float]:
    """Load only exact, complete NCBI query rows from a matching checkpoint."""
    if not checkpoint:
        return {}, 0.0
    if checkpoint.get("schema_version") != 1:
        raise RuntimeError("Discovery checkpoint schema_version is malformed")
    raw_results = checkpoint.get("results_by_context")
    if not isinstance(raw_results, dict):
        raise RuntimeError("Discovery checkpoint results_by_context is malformed")
    if checkpoint.get("input_digest") != input_digest:
        # A readable checkpoint for another complete search contract is stale
        # for this invocation and may be replaced. Matching generations below
        # remain strict so damaged resumable work is never silently erased.
        return {}, 0.0
    validated: dict[str, dict[str, Any]] = {}
    for context_key, row in raw_results.items():
        expected = jobs_by_context.get(str(context_key))
        if expected is None or not isinstance(row, dict):
            raise RuntimeError("Discovery checkpoint contains an unknown search context")
        exposure, disease, query = expected
        pmids = row.get("pmids")
        audit = row.get("audit")
        expected_query_sha = hashlib.sha256(query.encode("utf-8")).hexdigest()
        if not isinstance(audit, dict):
            raise RuntimeError(
                f"Discovery checkpoint audit is malformed for {exposure}/{disease}"
            )
        try:
            audit = _normalise_esearch_overlap_audit(audit)
        except ValueError as exc:
            raise RuntimeError(
                f"Discovery checkpoint row is incomplete or stale for {exposure}/{disease}"
            ) from exc
        reported_count = audit.get("reported_count")
        returned_count = audit.get("returned_unique_pmids")
        request_count = audit.get("request_count")
        if (
            row.get("exposure") != exposure
            or row.get("cancer") != disease
            or row.get("query_sha256") != expected_query_sha
            or not isinstance(pmids, list)
            or not all(
                isinstance(pmid, str)
                and re.fullmatch(r"[1-9][0-9]*", pmid) is not None
                for pmid in pmids
            )
            or len(pmids) != len(set(pmids))
            or audit.get("complete") is not True
            or isinstance(reported_count, bool)
            or not isinstance(reported_count, int)
            or reported_count < 0
            or isinstance(returned_count, bool)
            or not isinstance(returned_count, int)
            or returned_count < 0
            or reported_count != len(pmids)
            or returned_count != len(pmids)
            or isinstance(request_count, bool)
            or not isinstance(request_count, int)
            or request_count < 0
            or not isinstance(audit.get("leaf_intervals"), list)
        ):
            raise RuntimeError(
                f"Discovery checkpoint row is incomplete or stale for {exposure}/{disease}"
            )
        validated_row = dict(row)
        validated_row["audit"] = audit
        validated[str(context_key)] = validated_row
    try:
        elapsed = max(0.0, float(checkpoint.get("elapsed_seconds") or 0.0))
    except (TypeError, ValueError):
        elapsed = 0.0
    return validated, elapsed


def validate_current_discovery_scope(candidates: dict[str, Any]) -> list[str]:
    """Reject incomplete or stale ordinary PubMed discovery scope metadata."""
    if candidates.get("disease_types") != list(DISEASE_QUERIES):
        raise RuntimeError(
            "Candidate disease_types do not match the current ordered registry"
        )
    if candidates.get("disease_query_digest") != disease_query_digest():
        raise RuntimeError("Candidate disease-query registry digest is stale")
    searched_exposures = candidates.get("searched_exposures")
    if not isinstance(searched_exposures, list) or not searched_exposures:
        raise RuntimeError("Candidate searched_exposures must be a non-empty array")
    if len(searched_exposures) != len(set(searched_exposures)):
        raise RuntimeError("Candidate searched_exposures must be unique")
    if candidates.get("searched_contexts") != discovery_context_manifest(
        searched_exposures
    ):
        raise RuntimeError(
            "Candidate searched exposure/disease manifest is stale or incomplete"
        )
    if candidates.get("discovery_complete") is not True:
        raise RuntimeError("Candidate discovery is not marked complete")
    if candidates.get("listed_exposures") != len(searched_exposures):
        raise RuntimeError("Candidate listed exposure count is inconsistent")
    return searched_exposures


def exposure_hierarchy() -> dict[str, list[str]]:
    """Return direct child-to-parent memberships without transitive expansion."""
    expected_digest = str(
        revision_manifest().get("exposure_hierarchy_sha256") or ""
    )
    actual_digest = hashlib.sha256(EXPOSURE_HIERARCHY_FILE.read_bytes()).hexdigest()
    if not re.fullmatch(r"[0-9a-f]{64}", expected_digest) or (
        actual_digest != expected_digest
    ):
        raise ValueError(
            "data/exposure_hierarchy.json does not match the reviewed hierarchy "
            "checksum in data/exposure_revision_manifest.json"
        )
    raw = load_json(EXPOSURE_HIERARCHY_FILE, {})
    if not isinstance(raw, dict):
        raise ValueError("data/exposure_hierarchy.json must be a JSON object")
    return {
        str(child): [str(parent) for parent in parents if str(parent).strip()]
        for child, parents in raw.items()
        if isinstance(parents, list)
    }


def inherited_exposures(exposure: str) -> list[str]:
    """Compute acyclic transitive parent membership for final UI roll-up."""
    hierarchy = exposure_hierarchy()
    inherited: list[str] = []
    visiting: set[str] = set()
    lipid_classes = {"Monounsaturated fat (MUFA)", "Polyunsaturated fat (PUFA)"}
    explicit_root_classes = set(hierarchy.get(exposure, [])).intersection(lipid_classes)

    def visit(child: str) -> None:
        if child in visiting:
            raise ValueError(f"Cycle in exposure hierarchy at {child!r}")
        visiting.add(child)
        for parent in hierarchy.get(child, []):
            # A chemically explicit leaf classification overrides a generic
            # family-to-class edge. Mead acid is omega-9 but polyunsaturated;
            # it must not inherit MUFA merely through the omega-9 parent.
            if (
                parent in lipid_classes
                and explicit_root_classes
                and parent not in explicit_root_classes
            ):
                continue
            if parent not in inherited:
                inherited.append(parent)
                visit(parent)
        visiting.remove(child)

    visit(exposure)
    return inherited


def inherited_diseases(disease: str) -> list[str]:
    """Return explicit disease ancestors; legacy non-CVD fixtures have none."""
    try:
        return list(disease_ancestors(disease))
    except ValueError:
        return []


def evidence_hierarchy_projections(item: dict[str, Any]) -> list[dict[str, Any]]:
    """Project one direct screened effect into exposure and disease ancestors."""
    direct_exposure = str(
        item.get("direct_exposure") or item.get("exposure") or ""
    )
    direct_disease = str(
        item.get("direct_disease") or item.get("cancer") or ""
    )
    exposure_targets = [
        direct_exposure,
        *[
            str(value)
            for value in (
                item.get("inherited_exposures")
                or inherited_exposures(direct_exposure)
            )
        ],
    ]
    disease_targets = [
        direct_disease,
        *[
            str(value)
            for value in (
                item.get("inherited_diseases")
                or inherited_diseases(direct_disease)
            )
        ],
    ]
    projected: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for target_exposure in exposure_targets:
        for target_disease in disease_targets:
            target = (target_exposure, target_disease)
            if not all(target) or target in seen:
                continue
            seen.add(target)
            exposure_inherited = target_exposure != direct_exposure
            disease_inherited = target_disease != direct_disease
            projected.append(
                {
                    **item,
                    "exposure": target_exposure,
                    "cancer": target_disease,
                    "direct_exposure": direct_exposure,
                    "direct_disease": direct_disease,
                    "hierarchy_inherited": exposure_inherited,
                    "disease_hierarchy_inherited": disease_inherited,
                    "pool_in_exposure_parent_meta_analysis": (
                        not exposure_inherited
                    ),
                    "pool_in_disease_parent_meta_analysis": (
                        not disease_inherited
                    ),
                    "pool_in_parent_meta_analysis": (
                        not exposure_inherited and not disease_inherited
                    ),
                }
            )
    return projected


def dedupe_parent_search_contexts(
    contexts_by_pmid: dict[str, set[tuple[str, str]]],
) -> list[dict[str, Any]]:
    """Drop a parent context when a directly found child will roll up to it."""
    removed: list[dict[str, Any]] = []
    for pmid, contexts in contexts_by_pmid.items():
        exposures_by_cancer: dict[str, set[str]] = defaultdict(set)
        for exposure, cancer in contexts:
            exposures_by_cancer[cancer].add(exposure)
        redundant: set[tuple[str, str]] = set()
        for cancer, exposures in exposures_by_cancer.items():
            for child in exposures:
                for parent in inherited_exposures(child):
                    if parent in exposures:
                        redundant.add((parent, cancer))
        if redundant:
            contexts.difference_update(redundant)
            for parent, cancer in sorted(redundant):
                children = sorted(
                    child
                    for child in exposures_by_cancer[cancer]
                    if child != parent and parent in inherited_exposures(child)
                )
                removed.append(
                    {
                        "pmid": str(pmid),
                        "exposure": parent,
                        "cancer": cancer,
                        "child_contexts": children,
                        "reason": (
                            "The directly discovered child context(s) will be screened "
                            "once and rolled up after screening, so this duplicate parent "
                            "model context was omitted."
                        ),
                    }
                )
    return removed


def selected_exposure_terms(
    selected_exposures: list[str] | None = None,
    *,
    catalog: str = "combined",
    revision_aware: bool = False,
) -> dict[str, list[str]]:
    """Return the exact requested exposure subset in canonical catalog order."""
    terms = exposure_terms(catalog, revision_aware=revision_aware)
    if not selected_exposures:
        return terms
    requested = set(selected_exposures)
    unknown = sorted(requested.difference(terms))
    if unknown:
        raise ValueError(
            "Unknown --exposure value(s): "
            + ", ".join(repr(value) for value in unknown)
            + ". Values must exactly match the selected exposure catalog."
        )
    return {name: values for name, values in terms.items() if name in requested}


def quote_term(term: str) -> str:
    escaped = term.replace('"', "")
    return f'"{escaped}"[Title/Abstract]'


def build_query(terms: list[str], cancer_query: str) -> str:
    exposure_query = " OR ".join(quote_term(term) for term in terms)
    return f"(({exposure_query}) AND ({cancer_query}))"


class EntrezSearchIds(list[str]):
    """PMID list with a durable completeness audit for its ESearch query."""

    def __init__(self, values: list[str], audit: dict[str, Any]):
        super().__init__(values)
        self.audit = audit


class EntrezSnapshotChangedError(RuntimeError):
    """A cross-request ESearch count invariant changed during one traversal."""


def entrez_http_status_codes(error: BaseException) -> list[int]:
    """Extract HTTP statuses even when Bio.Entrez wraps them in RuntimeError."""
    statuses: list[int] = []
    seen: set[int] = set()
    current: BaseException | None = error
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        code = getattr(current, "code", None)
        if isinstance(code, int):
            statuses.append(code)
        statuses.extend(
            int(value)
            for value in re.findall(r"(?<!\d)([45]\d{2})(?!\d)", str(current))
        )
        current = current.__cause__ or current.__context__
    return statuses


def retryable_entrez_error(error: Exception) -> bool:
    """Classify transient NCBI failures without retrying deterministic invariants."""
    # Check the concrete type before parsing status-like numbers from messages:
    # ``IncompleteRead(499 bytes read)`` contains 499, but that is a byte count,
    # not an HTTP client-error status.
    shared_status = ncbi_resilience.http_status(error)
    if shared_status is not None:
        return shared_status in {408, 425, 429} or 500 <= shared_status <= 599
    if isinstance(
        error,
        (
            http.client.IncompleteRead,
            EntrezParser.CorruptedXMLError,
            EntrezParser.NotXMLError,
        ),
    ):
        return True
    # NCBI intermittently returns its small ``eFetchResult`` error envelope
    # instead of a PubMedArticleSet. Bio.Entrez's validating parser reports the
    # envelope as a ValidationError before callers can inspect its ERROR field.
    # A repeat of the identical production batch has been observed to return the
    # normal article XML, so treat only this precise parser symptom as transient.
    if isinstance(error, EntrezParser.ValidationError) and str(
        getattr(error, "name", "")
    ).casefold() == "efetchresult":
        return True
    statuses = entrez_http_status_codes(error)
    if statuses:
        # 400-series request errors are deterministic except for explicit rate
        # limiting. Bio.Entrez may wrap 429/5xx HTTP errors as RuntimeError.
        return any(code == 429 or 500 <= code <= 599 for code in statuses)
    if isinstance(error, RuntimeError):
        return False
    message = str(error).casefold()
    return isinstance(error, (TimeoutError, ConnectionError, OSError)) or any(
        marker in message
        for marker in (
            "timed out",
            "connection reset",
            "temporarily unavailable",
            "remote end closed",
            "incomplete read",
        )
    )


def retryable_entrez_fetch_error(error: Exception) -> bool:
    """Classify EFetch failures after its PMID request has been validated.

    PubMed has returned an intermittent HTTP 400 for a fixed batch of unique
    numeric PMIDs and then returned all requested records for the identical
    request on repetition. Keep ordinary key validation and ESearch strict, but
    permit bounded retries here where the request shape is deterministic and an
    exact PMID-set check still gates every durable checkpoint.
    """
    return retryable_entrez_error(error) or 400 in entrez_http_status_codes(error)


def entrez_search(query: str, start_date: str | None, end_date: str) -> EntrezSearchIds:
    """Retrieve a complete PubMed set without relying on >10k pagination.

    PubMed cannot reliably page arbitrary ESearch sets beyond 10,000 records.
    Large intervals are therefore split into disjoint publication-date ranges
    until every leaf Count is at most 10,000. A single day above the limit is a
    hard failure because there is no date-only split that can prove completeness.
    """
    page_size = 10000
    try:
        lower = date.fromisoformat(start_date) if start_date else date.min
        upper = date.fromisoformat(end_date)
    except ValueError as exc:
        raise ValueError("ESearch dates must be ISO YYYY-MM-DD values") from exc
    if lower > upper:
        raise ValueError("ESearch start_date cannot be after end_date")

    def date_parameter(value: date) -> str:
        return f"{value.year:04d}/{value.month:02d}/{value.day:02d}"

    request_count = 0

    def fetch_interval(interval_start: date, interval_end: date) -> dict[str, Any]:
        nonlocal request_count
        parameters = {
            "db": "pubmed",
            "term": query,
            "retmax": page_size,
            "retstart": 0,
            "datetype": "pdat",
            "mindate": date_parameter(interval_start),
            "maxdate": date_parameter(interval_end),
        }
        last_error: Exception | None = None
        for attempt in range(4):
            attempted_api_key = Entrez.api_key
            try:
                wait_for_ncbi_request_slot()
                request_count += 1
                ncbi_resilience.wait_for_cooldown()
                attempted_api_key = ncbi_resilience.request_key(Entrez)
                with Entrez.esearch(api_key=attempted_api_key, **parameters) as handle:
                    record = Entrez.read(handle)
                if not isinstance(record, dict):
                    raise RuntimeError("NCBI ESearch returned a non-object record")
                return record
            except Exception as exc:  # pragma: no cover - network retry path
                last_error = exc
                if reject_invalid_ncbi_api_key(exc, attempted_api_key):
                    continue
                if not retryable_entrez_error(exc) or attempt == 3:
                    break
                time.sleep(2 ** attempt)
        raise RuntimeError(
            "NCBI ESearch failed for publication interval "
            f"{interval_start.isoformat()} through {interval_end.isoformat()}: {last_error}"
        )

    def exact_count(record: dict[str, Any], interval_start: date, interval_end: date) -> int:
        if "Count" not in record:
            raise RuntimeError(
                "NCBI ESearch omitted Count for publication interval "
                f"{interval_start.isoformat()} through {interval_end.isoformat()}"
            )
        try:
            count = int(str(record["Count"]))
        except (TypeError, ValueError) as exc:
            raise RuntimeError("NCBI ESearch returned an invalid Count") from exc
        if count < 0:
            raise RuntimeError("NCBI ESearch returned a negative Count")
        return count

    def collect(
        interval_start: date,
        interval_end: date,
        leaves: list[dict[str, Any]],
        splits: list[dict[str, Any]],
        record: dict[str, Any] | None = None,
    ) -> tuple[list[str], int]:
        if record is None:
            record = fetch_interval(interval_start, interval_end)
        count = exact_count(record, interval_start, interval_end)
        if count > page_size:
            if interval_start == interval_end:
                raise RuntimeError(
                    "NCBI ESearch returned more than 10,000 records for the single "
                    f"publication day {interval_start.isoformat()}; completeness "
                    "cannot be established by date splitting."
                )
            midpoint = interval_start + (interval_end - interval_start) // 2
            left_ids, left_count = collect(interval_start, midpoint, leaves, splits)
            right_ids, right_count = collect(
                midpoint + timedelta(days=1), interval_end, leaves, splits
            )
            combined_identifiers = left_ids + right_ids
            unique_identifiers = list(dict.fromkeys(combined_identifiers))
            overlap_pmids_deduplicated = (
                len(combined_identifiers) - len(unique_identifiers)
            )
            split_audit = {
                "publication_date_start": interval_start.isoformat(),
                "publication_date_end": interval_end.isoformat(),
                "parent_reported_count": count,
                "left_reported_count": left_count,
                "right_reported_count": right_count,
                "child_reported_count_sum": left_count + right_count,
                "returned_unique_pmids": len(unique_identifiers),
                "overlap_pmids_deduplicated": overlap_pmids_deduplicated,
                "complete": len(unique_identifiers) == count,
            }
            splits.append(split_audit)
            if len(unique_identifiers) != count:
                raise EntrezSnapshotChangedError(
                    "NCBI ESearch deduplicated child PMID union does not equal its "
                    f"parent Count ({len(unique_identifiers)} != {count}; child "
                    f"Counts={left_count}+{right_count}; "
                    f"overlap_deduplicated={overlap_pmids_deduplicated})."
                )
            return unique_identifiers, count

        raw_ids = record.get("IdList")
        if not isinstance(raw_ids, (list, tuple)):
            raise RuntimeError("NCBI ESearch leaf omitted IdList")
        identifiers = [str(value) for value in raw_ids]
        unique_identifiers = list(dict.fromkeys(identifiers))
        if len(identifiers) != count or len(unique_identifiers) != count:
            raise RuntimeError(
                "NCBI ESearch leaf Count/IdList mismatch for publication interval "
                f"{interval_start.isoformat()} through {interval_end.isoformat()}: "
                f"Count={count}, returned={len(identifiers)}, unique={len(unique_identifiers)}."
            )
        leaves.append(
            {
                "publication_date_start": interval_start.isoformat(),
                "publication_date_end": interval_end.isoformat(),
                "reported_count": count,
                "returned_unique_pmids": len(unique_identifiers),
                "complete": True,
            }
        )
        return unique_identifiers, count

    # PubMed is a live database, so independently fetched parent and child
    # interval Counts can legitimately straddle an index update. Retry the
    # complete traversal, never just the mismatching branch: only one wholly
    # self-consistent query snapshot may enter the durable discovery checkpoint.
    snapshot_attempt_limit = 3
    last_snapshot_error: EntrezSnapshotChangedError | None = None
    for snapshot_attempt in range(1, snapshot_attempt_limit + 1):
        leaves: list[dict[str, Any]] = []
        splits: list[dict[str, Any]] = []
        try:
            root_record = fetch_interval(lower, upper)
            identifiers, reported_count = collect(
                lower, upper, leaves, splits, root_record
            )
            unique_identifiers = list(dict.fromkeys(identifiers))
            if (
                len(identifiers) != reported_count
                or len(unique_identifiers) != reported_count
            ):
                raise EntrezSnapshotChangedError(
                    "NCBI ESearch root Count/unique PMID mismatch after date "
                    f"splitting: Count={reported_count}, "
                    f"returned={len(identifiers)}, "
                    f"unique={len(unique_identifiers)}."
                )
        except EntrezSnapshotChangedError as exc:
            last_snapshot_error = exc
            if snapshot_attempt == snapshot_attempt_limit:
                break
            time.sleep(2 ** (snapshot_attempt - 1))
            continue
        leaf_reported_count_sum = sum(
            int(leaf["reported_count"]) for leaf in leaves
        )
        audit = {
            "complete": True,
            "reported_count": reported_count,
            "returned_unique_pmids": len(unique_identifiers),
            "leaf_reported_count_sum": leaf_reported_count_sum,
            "overlap_pmids_deduplicated": (
                leaf_reported_count_sum - len(unique_identifiers)
            ),
            "request_count": request_count,
            "snapshot_attempts": snapshot_attempt,
            "leaf_intervals": leaves,
            "split_intervals": splits,
        }
        return EntrezSearchIds(unique_identifiers, audit)

    raise RuntimeError(
        "NCBI ESearch could not establish a stable complete-query snapshot after "
        f"{snapshot_attempt_limit} attempts: {last_snapshot_error}"
    ) from last_snapshot_error


def scalar_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (list, tuple)):
        return " ".join(scalar_text(item) for item in value).strip()
    return str(value).strip()


def journal_publication_date(article: dict[str, Any]) -> str:
    citation = article.get("MedlineCitation", {})
    article_data = citation.get("Article", {})
    # PubMed's PDAT filter follows the issue/publication date. Prefer that over
    # ArticleDate, which is commonly the earlier electronic-publication date.
    pub_date = article_data.get("Journal", {}).get("JournalIssue", {}).get("PubDate", {})
    year = scalar_text(pub_date.get("Year"))
    month_raw = scalar_text(pub_date.get("Month"))
    day = scalar_text(pub_date.get("Day")) or "01"
    if year:
        if not month_raw:
            return year
        try:
            month = str(list(calendar.month_abbr).index(month_raw[:3].title())).zfill(2)
        except ValueError:
            month = month_raw.zfill(2) if month_raw.isdigit() else "01"
        return f"{year}-{month}-{day.zfill(2)}"
    if scalar_text(pub_date.get("MedlineDate")):
        match = re.search(r"\b(19|20)\d{2}\b", scalar_text(pub_date.get("MedlineDate")))
        return match.group(0) if match else "Unknown"

    return "Unknown"


def electronic_publication_date(article: dict[str, Any]) -> str:
    article_data = article.get("MedlineCitation", {}).get("Article", {})
    article_dates = article_data.get("ArticleDate", [])
    if article_dates:
        value = article_dates[0]
        year = scalar_text(value.get("Year"))
        month = scalar_text(value.get("Month")) or "01"
        day = scalar_text(value.get("Day")) or "01"
        if year:
            return f"{year}-{month.zfill(2)}-{day.zfill(2)}"
    return "Unknown"


def article_record(article: dict[str, Any]) -> dict[str, Any]:
    citation = article.get("MedlineCitation", {})
    article_data = citation.get("Article", {})
    pmid = scalar_text(citation.get("PMID"))
    abstract_parts = article_data.get("Abstract", {}).get("AbstractText", [])
    abstract = " ".join(scalar_text(part) for part in abstract_parts).strip()
    mesh = []
    for heading in citation.get("MeshHeadingList", []):
        descriptor = scalar_text(heading.get("DescriptorName"))
        qualifiers = [scalar_text(value) for value in heading.get("QualifierName", [])]
        mesh.append(descriptor + (" / " + ", ".join(qualifiers) if qualifiers else ""))
    identifiers = {}
    for item in article.get("PubmedData", {}).get("ArticleIdList", []):
        id_type = str(getattr(item, "attributes", {}).get("IdType", "")).lower()
        identifiers[id_type] = scalar_text(item)
    authors = []
    for author in article_data.get("AuthorList", []):
        collective = scalar_text(author.get("CollectiveName"))
        if collective:
            authors.append(collective)
        else:
            name = " ".join(filter(None, [scalar_text(author.get("LastName")), scalar_text(author.get("Initials"))]))
            if name:
                authors.append(name)
    return {
        "pmid": pmid,
        "pmcid": identifiers.get("pmc", ""),
        "doi": identifiers.get("doi", ""),
        "published_date": journal_publication_date(article),
        "journal_publication_date": journal_publication_date(article),
        "electronic_publication_date": electronic_publication_date(article),
        "title": scalar_text(article_data.get("ArticleTitle")),
        "abstract": abstract,
        "mesh": mesh,
        "publication_types": [scalar_text(value) for value in article_data.get("PublicationTypeList", [])],
        "authors": authors,
        "journal": scalar_text(article_data.get("Journal", {}).get("Title")),
        "pubmed_url": f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/" if pmid else "",
    }


def book_article_record(article: dict[str, Any]) -> dict[str, Any]:
    """Parse PubmedBookArticle records, which are absent from PubmedArticle."""
    document = article.get("BookDocument", {})
    book = document.get("Book", {})
    pmid = scalar_text(document.get("PMID"))
    abstract = " ".join(
        scalar_text(part) for part in document.get("Abstract", {}).get("AbstractText", [])
    ).strip()
    authors = []
    for author_group in document.get("AuthorList", []):
        for author in author_group if isinstance(author_group, (list, tuple)) else [author_group]:
            collective = scalar_text(author.get("CollectiveName"))
            name = collective or " ".join(
                filter(None, [scalar_text(author.get("LastName")), scalar_text(author.get("Initials"))])
            )
            if name:
                authors.append(name)
    identifiers = {}
    for item in article.get("PubmedBookData", {}).get("ArticleIdList", []):
        id_type = str(getattr(item, "attributes", {}).get("IdType", "")).lower()
        identifiers[id_type] = scalar_text(item)
    pub_date = book.get("PubDate", {})
    year = scalar_text(pub_date.get("Year"))
    month = scalar_text(pub_date.get("Month"))
    day = scalar_text(pub_date.get("Day"))
    published = year or "Unknown"
    if year and month:
        published = f"{year}-{month.zfill(2)}-{(day or '01').zfill(2)}"
    return {
        "pmid": pmid,
        "pmcid": identifiers.get("pmc", ""),
        "doi": identifiers.get("doi", ""),
        "published_date": published,
        "title": scalar_text(document.get("ArticleTitle")),
        "abstract": abstract,
        "mesh": [],
        "publication_types": [scalar_text(value) for value in document.get("PublicationType", [])],
        "authors": authors,
        "journal": scalar_text(book.get("BookTitle")),
        "pubmed_url": f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/" if pmid else "",
    }


def date_overlaps_window(value: str, start_date: str | None, end_date: str) -> bool:
    """Return whether a PubMed date, including year/month precision, overlaps."""
    match = re.fullmatch(r"(\d{4})(?:-(\d{2})(?:-(\d{2}))?)?", str(value or ""))
    if not match:
        # Preserve records with unknown dates for sensitive downstream screening.
        return True
    year = int(match.group(1))
    month = int(match.group(2) or 1)
    first = date(year, month, int(match.group(3) or 1))
    if match.group(3):
        last = first
    elif match.group(2):
        last = date(year, month, calendar.monthrange(year, month)[1])
    else:
        last = date(year, 12, 31)
    lower_bound_matches = start_date is None or last >= date.fromisoformat(start_date)
    return lower_bound_matches and first <= date.fromisoformat(end_date)


def publication_window_text(start_date: str | None, end_date: str) -> str:
    if start_date is None:
        return f"no lower publication-date limit through {end_date}"
    return f"{start_date} through {end_date}"


def select_in_window_publication_date(
    record: dict[str, Any],
    start_date: str | None,
    end_date: str,
) -> str | None:
    """Select the PubMed online or issue publication date falling in-window."""
    issue_date = record.get("journal_publication_date") or record.get("published_date")
    electronic_date = record.get("electronic_publication_date")
    if issue_date and issue_date != "Unknown" and date_overlaps_window(str(issue_date), start_date, end_date):
        return str(issue_date)
    if electronic_date and electronic_date != "Unknown" and date_overlaps_window(str(electronic_date), start_date, end_date):
        return str(electronic_date)
    # Unknown dates remain eligible for sensitive screening; known out-of-range
    # dates do not. PubmedBookArticle has no ArticleDate, preventing a 2026
    # contribution/update date from turning a 2012 book chapter into a new paper.
    if str(issue_date or "Unknown") == "Unknown" and str(electronic_date or "Unknown") == "Unknown":
        return "Unknown"
    return None


def entrez_fetch(pmids: list[str]) -> tuple[dict[str, dict[str, Any]], int]:
    records: dict[str, dict[str, Any]] = {}
    request_count = 0
    for offset in range(0, len(pmids), 200):
        batch = pmids[offset : offset + 200]
        last_error: Exception | None = None
        for attempt in range(6):
            attempted_api_key = Entrez.api_key
            try:
                # Count logical HTTP attempts, including transient failures that
                # precede a successful response checkpoint.
                wait_for_ncbi_request_slot()
                request_count += 1
                ncbi_resilience.wait_for_cooldown()
                attempted_api_key = ncbi_resilience.request_key(Entrez)
                with Entrez.efetch(api_key=attempted_api_key, db="pubmed", id=",".join(batch), retmode="xml") as handle:
                    payload = Entrez.read(handle)
                batch_records: dict[str, dict[str, Any]] = {}
                response_pmids: list[str] = []
                for article in payload.get("PubmedArticle", []):
                    parsed = article_record(article)
                    if parsed["pmid"]:
                        response_pmids.append(parsed["pmid"])
                        batch_records[parsed["pmid"]] = parsed
                for article in payload.get("PubmedBookArticle", []):
                    parsed = book_article_record(article)
                    if parsed["pmid"]:
                        response_pmids.append(parsed["pmid"])
                        batch_records[parsed["pmid"]] = parsed
                duplicate_pmids = sorted(
                    pmid
                    for pmid, count in Counter(response_pmids).items()
                    if count > 1
                )
                unexpected_pmids = sorted(set(response_pmids).difference(batch))
                if duplicate_pmids or unexpected_pmids:
                    details = []
                    if duplicate_pmids:
                        details.append(
                            "duplicate PMIDs: " + ", ".join(duplicate_pmids)
                        )
                    if unexpected_pmids:
                        details.append(
                            "unexpected PMIDs: " + ", ".join(unexpected_pmids)
                        )
                    raise RuntimeError(
                        "NCBI EFetch returned invalid identifiers ("
                        + "; ".join(details)
                        + ")"
                    )
                records.update(batch_records)
                last_error = None
                break
            except Exception as exc:  # pragma: no cover - network retry path
                last_error = exc
                if reject_invalid_ncbi_api_key(exc, attempted_api_key):
                    continue
                if not retryable_entrez_fetch_error(exc) or attempt == 5:
                    break
                time.sleep(min(2 ** attempt, 30))
        if last_error:
            raise RuntimeError(f"NCBI EFetch failed after retries: {last_error}")
    return records, request_count


def discovery_efetch_input_digest(
    pmids: list[str],
    discovery_input_digest: str,
) -> str:
    """Bind EFetch checkpoints to the exact ordered discovery PMID universe."""
    payload = {
        "schema_version": 1,
        "discovery_input_digest": str(discovery_input_digest),
        "batch_size": DISCOVERY_EFETCH_BATCH_SIZE,
        "pmids": [str(pmid) for pmid in pmids],
    }
    material = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def _discovery_efetch_batch_digest(
    input_digest: str,
    batch_index: int,
    requested_pmids: list[str],
) -> str:
    material = json.dumps(
        [input_digest, batch_index, requested_pmids],
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def _discovery_efetch_records_digest(records: list[dict[str, Any]]) -> str:
    material = json.dumps(
        records,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def _discovery_efetch_checkpoint_path(
    output_dir: Path,
    input_digest: str,
    batch_index: int,
) -> Path:
    return (
        output_dir
        / DISCOVERY_EFETCH_PROGRESS_DIR_NAME
        / input_digest
        / f"batch_{batch_index:06d}.json"
    )


def _load_discovery_efetch_batch(
    path: Path,
    *,
    input_digest: str,
    batch_index: int,
    requested_pmids: list[str],
) -> tuple[dict[str, dict[str, Any]], int] | None:
    """Load one exact complete EFetch batch, ignoring another generation."""
    if not path.exists():
        return None
    try:
        with path.open(encoding="utf-8") as handle:
            checkpoint = json.load(handle)
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(
            "NCBI EFetch checkpoint is unreadable; preserve it for audit or "
            f"remove it explicitly to refetch this batch: {path}"
        ) from exc
    if not isinstance(checkpoint, dict):
        raise RuntimeError(f"NCBI EFetch checkpoint is malformed: {path}")
    if checkpoint.get("input_digest") != input_digest:
        # The parent directory is already named for this exact digest. A
        # contradictory payload here is corruption; genuinely stale generations
        # live in other digest-named directories and are never opened.
        raise RuntimeError(
            "NCBI EFetch checkpoint is incomplete or corrupt for batch "
            f"{batch_index + 1}: {path}"
        )

    records = checkpoint.get("records")
    returned_pmids = checkpoint.get("returned_pmids")
    request_count = checkpoint.get("request_count")
    expected_batch_digest = _discovery_efetch_batch_digest(
        input_digest,
        batch_index,
        requested_pmids,
    )
    if (
        checkpoint.get("schema_version") != 1
        or checkpoint.get("status") != "complete"
        or checkpoint.get("batch_index") != batch_index
        or checkpoint.get("batch_digest") != expected_batch_digest
        or checkpoint.get("requested_pmids") != requested_pmids
        or returned_pmids != requested_pmids
        or not isinstance(records, list)
        or len(records) != len(requested_pmids)
        or not all(isinstance(record, dict) for record in records)
        or [str(record.get("pmid") or "") for record in records]
        != requested_pmids
        or checkpoint.get("records_sha256")
        != _discovery_efetch_records_digest(records)
        or isinstance(request_count, bool)
        or not isinstance(request_count, int)
        or request_count < 1
    ):
        raise RuntimeError(
            "NCBI EFetch checkpoint is incomplete or corrupt for batch "
            f"{batch_index + 1}: {path}"
        )
    return {
        pmid: record for pmid, record in zip(requested_pmids, records, strict=True)
    }, request_count


def resumable_discovery_efetch(
    pmids: list[str],
    output_dir: Path,
    discovery_input_digest: str,
) -> tuple[dict[str, dict[str, Any]], int]:
    """Fetch ordinary-discovery metadata with one atomic file per 100 PMIDs."""
    requested_pmids = [str(pmid) for pmid in pmids]
    if (
        any(re.fullmatch(r"[1-9][0-9]*", pmid) is None for pmid in requested_pmids)
        or len(requested_pmids) != len(set(requested_pmids))
    ):
        raise ValueError("Discovery EFetch PMIDs must be unique positive integers")
    # Preserve the existing observable behavior for empty candidate universes.
    if not requested_pmids:
        return entrez_fetch([])

    input_digest = discovery_efetch_input_digest(
        requested_pmids,
        discovery_input_digest,
    )
    records: dict[str, dict[str, Any]] = {}
    request_count = 0
    resumed_batches = 0
    total_batches = math.ceil(len(requested_pmids) / DISCOVERY_EFETCH_BATCH_SIZE)
    for batch_index, offset in enumerate(
        range(0, len(requested_pmids), DISCOVERY_EFETCH_BATCH_SIZE)
    ):
        batch = requested_pmids[offset : offset + DISCOVERY_EFETCH_BATCH_SIZE]
        checkpoint_path = _discovery_efetch_checkpoint_path(
            output_dir,
            input_digest,
            batch_index,
        )
        completed = _load_discovery_efetch_batch(
            checkpoint_path,
            input_digest=input_digest,
            batch_index=batch_index,
            requested_pmids=batch,
        )
        if completed is not None:
            batch_records, batch_requests = completed
            resumed_batches += 1
        else:
            batch_records, batch_requests = entrez_fetch(batch)
            if (
                isinstance(batch_requests, bool)
                or not isinstance(batch_requests, int)
                or batch_requests < 1
            ):
                raise RuntimeError(
                    "NCBI EFetch returned an invalid request-attempt count for "
                    f"batch {batch_index + 1}/{total_batches}"
                )
            returned_pmids = set(batch_records)
            expected_pmids = set(batch)
            missing_pmids = sorted(expected_pmids.difference(returned_pmids), key=int)
            unexpected_pmids = sorted(returned_pmids.difference(expected_pmids))
            malformed_pmids = sorted(
                pmid
                for pmid, record in batch_records.items()
                if not isinstance(record, dict)
                or str(record.get("pmid") or "") != pmid
            )
            if missing_pmids or unexpected_pmids or malformed_pmids:
                details = []
                if missing_pmids:
                    details.append("omitted requested PMIDs: " + ", ".join(missing_pmids))
                if unexpected_pmids:
                    details.append(
                        "returned unexpected PMIDs: " + ", ".join(unexpected_pmids)
                    )
                if malformed_pmids:
                    details.append(
                        "returned mismatched record PMIDs: " + ", ".join(malformed_pmids)
                    )
                raise RuntimeError(
                    "NCBI EFetch "
                    + "; ".join(details)
                    + f" (batch {batch_index + 1}/{total_batches})"
                )
            ordered_records = [batch_records[pmid] for pmid in batch]
            save_json(
                checkpoint_path,
                {
                    "schema_version": 1,
                    "status": "complete",
                    "input_digest": input_digest,
                    "batch_index": batch_index,
                    "batch_digest": _discovery_efetch_batch_digest(
                        input_digest,
                        batch_index,
                        batch,
                    ),
                    "requested_pmids": batch,
                    "returned_pmids": batch,
                    "request_count": batch_requests,
                    "records_sha256": _discovery_efetch_records_digest(
                        ordered_records
                    ),
                    "records": ordered_records,
                },
            )
        records.update(batch_records)
        request_count += batch_requests
        completed_batches = batch_index + 1
        if completed_batches % 25 == 0 or completed_batches == total_batches:
            print(
                f"EFetch progress: {completed_batches}/{total_batches} batches; "
                f"{len(records)}/{len(requested_pmids)} PMID records durable",
                flush=True,
            )
    if resumed_batches:
        print(
            f"Resumed {resumed_batches}/{total_batches} completed NCBI EFetch batches.",
            flush=True,
        )
    return records, request_count


def cleanup_discovery_efetch_progress(output_dir: Path) -> None:
    """Remove disposable metadata batches once candidates.json is durable."""
    shutil.rmtree(
        output_dir / DISCOVERY_EFETCH_PROGRESS_DIR_NAME,
        ignore_errors=True,
    )


def discover_reclassification(
    output_dir: Path,
    force: bool = False,
) -> dict[str, Any]:
    """Build an immutable packet from included source records without ESearch.

    Each PubMed article is fetched only because its PMID is already present in
    a narrowed/reclassified source cache.  Source and approved target contexts
    are screened together, so this path can never expand the article universe.
    """
    source_records = included_reclassification_records()
    targets = reclassification_targets()
    source_digest = _reclassification_source_digest(source_records, targets)
    candidate_path = output_dir / "candidates.json"
    existing = load_json(candidate_path, {})
    if (
        not force
        and existing.get("run_mode") == "included_reclassification"
        and existing.get("source_records_digest") == source_digest
        and isinstance(existing.get("articles"), list)
    ):
        print(
            "Reusing immutable included-only reclassification packet; "
            "use --force to refetch metadata.",
            flush=True,
        )
        return existing

    contexts_by_pmid = _reclassification_context_roles(source_records, targets)
    pmids = sorted(
        contexts_by_pmid,
        key=lambda value: (
            not value.isdigit(),
            int(value) if value.isdigit() else value,
        ),
    )
    started = time.time()
    if pmids:
        api_key_status = configure_entrez(validate_api_key=False)
        articles, fetch_requests = entrez_fetch(pmids)
        missing_pmids = sorted(set(pmids).difference(articles))
        if missing_pmids:
            raise RuntimeError(
                "NCBI EFetch omitted included PMIDs; no reclassification screening "
                "packet was written: " + ", ".join(missing_pmids)
            )
    else:
        api_key_status = "not_required"
        articles = {}
        fetch_requests = 0

    candidate_records = []
    for pmid in pmids:
        record = dict(articles[pmid])
        record["published_date"] = (
            record.get("journal_publication_date")
            or record.get("electronic_publication_date")
            or record.get("published_date")
            or "Unknown"
        )
        record["candidate_contexts"] = [
            _serialise_reclassification_context(exposure, cancer, detail)
            for (exposure, cancer), detail in sorted(
                contexts_by_pmid[pmid].items(),
                key=lambda item: (
                    item[0][0].casefold(),
                    item[0][1].casefold(),
                ),
            )
        ]
        candidate_records.append(record)

    revision_date = str(revision_manifest().get("revision_date") or date.today())
    listed_exposures = sorted(
        {
            context["exposure"]
            for article in candidate_records
            for context in article["candidate_contexts"]
        },
        key=str.casefold,
    )
    packet = {
        "schema_version": 1,
        "created_at": datetime.now().astimezone().isoformat(),
        "run_mode": "included_reclassification",
        "publication_date_start": None,
        "publication_date_end": revision_date,
        "selected_exposures": listed_exposures,
        "catalog": "combined",
        "revision_aware": True,
        "rescreen_saved_contexts": True,
        "source_records_digest": source_digest,
        "listed_exposures": len(listed_exposures),
        "disease_types": list(DISEASE_QUERIES),
        "saved_contexts_omitted": 0,
        "redundant_parent_contexts_omitted": 0,
        "redundant_parent_contexts": [],
        "ncbi_api_key_status": api_key_status,
        "ncbi_requests": {
            "esearch": 0,
            "efetch": fetch_requests,
            "total": fetch_requests,
        },
        "candidate_pmids": len(candidate_records),
        "candidate_contexts": sum(
            len(item["candidate_contexts"]) for item in candidate_records
        ),
        "included_source_effects": len(source_records),
        "elapsed_seconds": round(time.time() - started, 1),
        "reclassification_targets": targets,
        "reclassification_source_records": source_records,
        "articles": candidate_records,
    }
    save_json(candidate_path, packet)
    print(json.dumps({key: value for key, value in packet.items() if key not in {
        "articles", "reclassification_source_records"
    }}, indent=2))
    return packet


def discover(
    start_date: str | None,
    end_date: str,
    output_dir: Path,
    force: bool = False,
    selected_exposures: list[str] | None = None,
    rescreen_saved_contexts: bool = False,
    catalog: str = "combined",
    revision_aware: bool = False,
) -> dict[str, Any]:
    """Run or resume one serialized NCBI candidate-discovery generation."""
    with _exclusive_discovery_lock(output_dir):
        return _discover_locked(
            start_date,
            end_date,
            output_dir,
            force=force,
            selected_exposures=selected_exposures,
            rescreen_saved_contexts=rescreen_saved_contexts,
            catalog=catalog,
            revision_aware=revision_aware,
        )


def _discover_locked(
    start_date: str | None,
    end_date: str,
    output_dir: Path,
    force: bool = False,
    selected_exposures: list[str] | None = None,
    rescreen_saved_contexts: bool = False,
    catalog: str = "combined",
    revision_aware: bool = False,
) -> dict[str, Any]:
    require_candidate_generation_ready(output_dir, allow_discovery_progress=True)
    terms_by_exposure = selected_exposure_terms(
        selected_exposures,
        catalog=catalog,
        revision_aware=revision_aware,
    )
    if revision_aware:
        # Expanded aliases and new atomic exposures require an all-history
        # rescreen even when the PMID/exposure context was saved previously.
        rescreen_saved_contexts = True
    vocabulary_digest = exposure_vocabulary_digest(terms_by_exposure)
    exposure_filter = list(terms_by_exposure) if selected_exposures else None
    searched_exposures = list(terms_by_exposure)
    searched_context_manifest = discovery_context_manifest(searched_exposures)
    current_disease_types = list(DISEASE_QUERIES)
    current_disease_query_digest = disease_query_digest()
    progress_path = output_dir / DISCOVERY_PROGRESS_NAME
    progress_input_digest = discovery_progress_input_digest(
        start_date=start_date,
        end_date=end_date,
        catalog=catalog,
        revision_aware=revision_aware,
        rescreen_saved_contexts=rescreen_saved_contexts,
        selected_exposures=exposure_filter,
        searched_exposures=searched_exposures,
        vocabulary_digest=vocabulary_digest,
    )
    candidate_path = output_dir / "candidates.json"
    existing = load_json(candidate_path, {})
    if force:
        cleanup_discovery_efetch_progress(output_dir)
    if (
        not force
        and not progress_path.exists()
        and isinstance(existing.get("articles"), list)
        and "publication_date_start" in existing
        and existing.get("publication_date_start") == start_date
        and existing.get("publication_date_end") == end_date
        and existing.get("selected_exposures") == exposure_filter
        and existing.get("catalog", "combined") == catalog
        and bool(existing.get("revision_aware", False)) == bool(revision_aware)
        and existing.get("vocabulary_digest") == vocabulary_digest
        and bool(existing.get("rescreen_saved_contexts", False))
        == bool(rescreen_saved_contexts)
        and existing.get("disease_types") == current_disease_types
        and existing.get("disease_query_digest") == current_disease_query_digest
        and existing.get("searched_exposures") == searched_exposures
        and existing.get("searched_contexts") == searched_context_manifest
        and existing.get("discovery_complete") is True
    ):
        window = publication_window_text(start_date, end_date)
        # A crash after the immutable seal was written may leave disposable
        # batch files behind. They cannot affect the sealed packet.
        cleanup_discovery_efetch_progress(output_dir)
        print(f"Reusing immutable candidate packet for {window}; use --force to rediscover.", flush=True)
        return existing
    total_contexts = len(terms_by_exposure) * len(DISEASE_QUERIES)
    started = time.time()

    search_jobs = [
        (exposure, cancer, build_query(terms, cancer_query))
        for exposure, terms in terms_by_exposure.items()
        for cancer, cancer_query in DISEASE_QUERIES.items()
    ]
    jobs_by_context = {
        discovery_search_context_id(exposure, cancer): (exposure, cancer, query)
        for exposure, cancer, query in search_jobs
    }
    checkpoint = _load_discovery_progress(progress_path) if not force else {}
    completed_searches, previous_elapsed = _validated_discovery_progress_rows(
        checkpoint,
        input_digest=progress_input_digest,
        jobs_by_context=jobs_by_context,
    )

    def persist_discovery_progress() -> None:
        elapsed = previous_elapsed + (time.time() - started)
        save_json(
            progress_path,
            {
                "schema_version": 1,
                "updated_at": datetime.now().astimezone().isoformat(),
                "status": "in_progress",
                "input_digest": progress_input_digest,
                "publication_date_start": start_date,
                "publication_date_end": end_date,
                "catalog": catalog,
                "revision_aware": bool(revision_aware),
                "rescreen_saved_contexts": bool(rescreen_saved_contexts),
                "selected_exposures": exposure_filter,
                "vocabulary_digest": vocabulary_digest,
                "disease_query_digest": current_disease_query_digest,
                "completed_searches": len(completed_searches),
                "total_searches": total_contexts,
                "elapsed_seconds": round(elapsed, 1),
                "results_by_context": completed_searches,
            },
        )

    # Replace a stale digest-bound checkpoint immediately. If discovery is
    # interrupted, a repeat invocation can now distinguish the new generation.
    persist_discovery_progress()
    if completed_searches:
        print(
            f"Resuming NCBI discovery with {len(completed_searches)}/{total_contexts} "
            "search contexts already complete.",
            flush=True,
        )
    api_key_status = configure_entrez()
    known_contexts = set() if rescreen_saved_contexts else saved_contexts()

    def run_search(
        job: tuple[str, str, str]
    ) -> tuple[str, str, str, str, EntrezSearchIds]:
        exposure, cancer, query = job
        context_key = discovery_search_context_id(exposure, cancer)
        return (
            context_key,
            exposure,
            cancer,
            query,
            entrez_search(query, start_date, end_date),
        )

    def record_search_result(
        result: tuple[str, str, str, str, EntrezSearchIds]
    ) -> None:
        context_key, exposure, cancer, query, found_pmids = result
        audit = getattr(found_pmids, "audit", None)
        row = {
            "exposure": exposure,
            "cancer": cancer,
            "query_sha256": hashlib.sha256(query.encode("utf-8")).hexdigest(),
            "pmids": [str(pmid) for pmid in found_pmids],
            "audit": audit,
        }
        # Apply the exact durable-row invariants before allowing a fresh result
        # into the in-memory set or checkpoint.
        validated, _ = _validated_discovery_progress_rows(
            {
                "schema_version": 1,
                "input_digest": progress_input_digest,
                "results_by_context": {context_key: row},
            },
            input_digest=progress_input_digest,
            jobs_by_context=jobs_by_context,
        )
        completed_searches[context_key] = validated[context_key]
        queries = len(completed_searches)
        if (
            queries % DISCOVERY_CHECKPOINT_INTERVAL == 0
            or queries == total_contexts
        ):
            persist_discovery_progress()
        if queries % 75 == 0 or queries == total_contexts:
            unique_pmids = len(
                {
                    pmid
                    for completed in completed_searches.values()
                    for pmid in completed["pmids"]
                }
            )
            print(
                f"Discovery progress: {queries}/{total_contexts} "
                f"exposure-disease searches; {unique_pmids} unique PMIDs",
                flush=True,
            )

    # Bio.Entrez enforces NCBI's keyed/public pacing for serial calls, but its
    # process-global request clock can be raced by concurrent caller threads.
    # Keep ESearch on one worker so that pacing is deterministic and so a fatal
    # result cannot launch more than one uncheckpointed context.
    pending_jobs = [
        job
        for job in search_jobs
        if discovery_search_context_id(job[0], job[1]) not in completed_searches
    ]
    if pending_jobs:
        executor = concurrent.futures.ThreadPoolExecutor(
            max_workers=DISCOVERY_SEARCH_WORKERS
        )
        remaining_jobs = iter(pending_jobs)
        in_flight: dict[concurrent.futures.Future, tuple[str, str, str]] = {}

        def fill_worker_slots() -> None:
            while len(in_flight) < DISCOVERY_SEARCH_WORKERS:
                try:
                    job = next(remaining_jobs)
                except StopIteration:
                    break
                in_flight[executor.submit(run_search, job)] = job

        fill_worker_slots()
        try:
            while in_flight:
                done, _ = concurrent.futures.wait(
                    tuple(in_flight),
                    return_when=concurrent.futures.FIRST_COMPLETED,
                )
                results = []
                batch_error: BaseException | None = None
                for future in done:
                    in_flight.pop(future, None)
                    try:
                        results.append(future.result())
                    except BaseException as exc:
                        if batch_error is None:
                            batch_error = exc
                for result in results:
                    try:
                        record_search_result(result)
                    except BaseException as exc:
                        if batch_error is None:
                            batch_error = exc
                if batch_error is not None:
                    raise batch_error
                fill_worker_slots()
        except BaseException:
            for future in in_flight:
                future.cancel()
            # Preserve any additional successes that completed before
            # cancellation without allowing a failed/invalid row into progress.
            for future in list(in_flight):
                if not future.done() or future.cancelled():
                    continue
                try:
                    record_search_result(future.result())
                except BaseException:
                    pass
            persist_discovery_progress()
            raise
        finally:
            executor.shutdown(wait=True, cancel_futures=True)
    persist_discovery_progress()

    contexts_by_pmid: dict[str, set[tuple[str, str]]] = defaultdict(set)
    search_completion: list[dict[str, Any]] = []
    esearch_requests = 0
    for exposure, cancer, query in search_jobs:
        context_key = discovery_search_context_id(exposure, cancer)
        row = completed_searches.get(context_key)
        if row is None:
            raise RuntimeError(
                f"NCBI discovery checkpoint omitted {exposure}/{cancer}"
            )
        audit = row["audit"]
        found_pmids = row["pmids"]
        esearch_requests += int(audit.get("request_count") or 0)
        search_completion.append(
            {
                "exposure": exposure,
                "cancer": cancer,
                "query_sha256": hashlib.sha256(query.encode("utf-8")).hexdigest(),
                **audit,
            }
        )
        for pmid in found_pmids:
            context = (
                str(pmid),
                safe_context_part(exposure),
                safe_context_part(cancer),
            )
            if context not in known_contexts:
                contexts_by_pmid[str(pmid)].add((exposure, cancer))
    queries = len(completed_searches)

    redundant_parent_contexts = dedupe_parent_search_contexts(contexts_by_pmid)
    pmids = sorted(
        (pmid for pmid, contexts in contexts_by_pmid.items() if contexts),
        key=lambda value: int(value),
    )
    articles, fetch_requests = resumable_discovery_efetch(
        pmids,
        output_dir,
        progress_input_digest,
    )
    missing_pmids = sorted(set(pmids).difference(articles))
    unexpected_pmids = sorted(set(articles).difference(pmids))
    if (
        missing_pmids
        or unexpected_pmids
        or len(articles) != len(pmids)
    ):
        details = []
        if missing_pmids:
            details.append("omitted requested PMIDs: " + ", ".join(missing_pmids))
        if unexpected_pmids:
            details.append("returned unexpected PMIDs: " + ", ".join(unexpected_pmids))
        if not details:
            details.append("returned a non-exact PMID count")
        raise RuntimeError(
            "NCBI EFetch did not reproduce the exact requested PMID universe; "
            "no discovery packet was written: " + "; ".join(details)
        )
    candidate_records = []
    out_of_window = []
    for pmid in pmids:
        record = dict(articles[pmid])
        record["candidate_contexts"] = [
            {"exposure": exposure, "cancer": cancer, "outcome": "Incidence"}
            for exposure, cancer in sorted(contexts_by_pmid[pmid])
        ]
        selected_date = select_in_window_publication_date(record, start_date, end_date)
        if selected_date is None:
            out_of_window.append(record)
            continue
        record["published_date"] = selected_date
        candidate_records.append(record)

    packet = {
        "schema_version": 1,
        "created_at": datetime.now().astimezone().isoformat(),
        "publication_date_start": start_date,
        "publication_date_end": end_date,
        "selected_exposures": exposure_filter,
        "catalog": catalog,
        "revision_aware": bool(revision_aware),
        "vocabulary_digest": vocabulary_digest,
        "rescreen_saved_contexts": bool(rescreen_saved_contexts),
        "searched_exposures": searched_exposures,
        "searched_contexts": searched_context_manifest,
        "discovery_complete": queries == total_contexts,
        "search_completion": sorted(
            search_completion,
            key=lambda item: (item["exposure"].casefold(), item["cancer"].casefold()),
        ),
        "listed_exposures": len(terms_by_exposure),
        "disease_types": current_disease_types,
        "disease_query_digest": current_disease_query_digest,
        "saved_contexts_omitted": len(known_contexts),
        "redundant_parent_contexts_omitted": len(redundant_parent_contexts),
        "redundant_parent_contexts": redundant_parent_contexts,
        "ncbi_api_key_status": api_key_status,
        "ncbi_requests": {
            "esearch": esearch_requests,
            "efetch": fetch_requests,
            "total": esearch_requests + fetch_requests,
        },
        "candidate_pmids": len(candidate_records),
        "candidate_contexts": sum(len(item["candidate_contexts"]) for item in candidate_records),
        "postfetch_out_of_window_omitted": len(out_of_window),
        "elapsed_seconds": round(previous_elapsed + time.time() - started, 1),
        "articles": candidate_records,
    }
    # candidates.json is the immutable seal: write its companion audit first,
    # then remove resumable query progress only after the seal is durable.
    save_json(
        output_dir / "out_of_window_records.json",
        {"count": len(out_of_window), "records": out_of_window},
    )
    save_json(output_dir / "candidates.json", packet)
    progress_path.unlink(missing_ok=True)
    cleanup_discovery_efetch_progress(output_dir)
    print(json.dumps({key: value for key, value in packet.items() if key != "articles"}, indent=2))
    return packet


def refresh_candidate_metadata(output_dir: Path) -> dict[str, Any]:
    """Refresh cached PubMed metadata without repeating discovery or LLM calls."""
    require_candidate_generation_ready(output_dir)
    configure_entrez()
    path = output_dir / "candidates.json"
    packet = load_json(path, {})
    articles = list(packet.get("articles", []))
    # A refresh may be correcting an earlier date-selection rule, so include
    # records previously parked as out-of-window rather than losing them.
    prior_out = load_json(output_dir / "out_of_window_records.json", {}).get("records", [])
    by_pmid = {str(item.get("pmid")): item for item in articles + list(prior_out)}
    articles = list(by_pmid.values())
    if not articles:
        raise RuntimeError(f"No candidates found in {path}")
    contexts = {
        str(item.get("pmid")): item.get("candidate_contexts", []) for item in articles
    }
    refreshed, requests = entrez_fetch(sorted(contexts, key=int))
    retained = []
    out_of_window = []
    start_date = packet["publication_date_start"]
    end_date = packet["publication_date_end"]
    for pmid, candidate_contexts in contexts.items():
        record = refreshed.get(pmid, next(item for item in articles if str(item.get("pmid")) == pmid))
        record["candidate_contexts"] = candidate_contexts
        selected_date = select_in_window_publication_date(record, start_date, end_date)
        if selected_date is not None:
            record["published_date"] = selected_date
            retained.append(record)
        else:
            out_of_window.append(record)
    retained.sort(key=lambda item: int(item.get("pmid") or 0))
    packet["articles"] = retained
    packet["candidate_pmids"] = len(retained)
    packet["candidate_contexts"] = sum(len(item.get("candidate_contexts", [])) for item in retained)
    packet["postfetch_out_of_window_omitted"] = len(out_of_window)
    packet["metadata_refreshed_at"] = datetime.now().astimezone().isoformat()
    packet.setdefault("ncbi_requests", {})["metadata_refresh_efetch"] = requests
    packet["ncbi_requests"]["total"] = sum(
        int(value) for key, value in packet["ncbi_requests"].items() if key != "total"
    )
    save_json(path, packet)
    save_json(
        output_dir / "out_of_window_records.json",
        {"count": len(out_of_window), "records": out_of_window},
    )

    valid_pmids = {str(item.get("pmid")) for item in retained}
    article_by_pmid = {str(item.get("pmid")): item for item in retained}
    for filename in (
        "first_screen.json",
        "second_screen.json",
        "chatgpt_first_screen.json",
        "chatgpt_second_screen.json",
        "deepseek_first_screen.json",
        "deepseek_second_screen.json",
    ):
        packet_path = output_dir / filename
        screen = load_json(packet_path, {})
        if not screen:
            continue
        screen["results"] = [
            item for item in screen.get("results", [])
            if str(item.get("pmid") or str(item.get("context_id", "")).split("|", 1)[0]) in valid_pmids
        ]
        is_first = filename.endswith("first_screen.json")
        track_prefix = filename.split("_first_screen", 1)[0] if is_first else filename.split("_second_screen", 1)[0]
        if not is_first:
            for item in screen["results"]:
                article = article_by_pmid.get(str(item.get("pmid")), {})
                for key in ("pmcid", "published_date", "title", "authors", "journal", "pubmed_url"):
                    item[key] = article.get(key) or ("" if key != "authors" else [])
        if is_first:
            screen["source_contexts"] = packet["candidate_contexts"]
            screen["pass"] = sum(item.get("decision") == "PASS" for item in screen["results"])
            screen["fail"] = sum(item.get("decision") == "FAIL" for item in screen["results"])
        else:
            screen["source_first_screen_pass"] = sum(
                item.get("decision") == "PASS"
                for item in load_json(
                    output_dir / (
                        f"{track_prefix}_first_screen.json"
                        if track_prefix in dual_screening.TRACK_NAMES
                        else "first_screen.json"
                    ),
                    {},
                ).get("results", [])
            )
            screen["include"] = sum(item.get("eligibility") == "INCLUDE" for item in screen["results"])
            screen["exclude"] = sum(item.get("eligibility") == "EXCLUDE" for item in screen["results"])
            screen["needs_full_text"] = sum(bool(item.get("needs_full_text")) for item in screen["results"])
            screen["pmcid_full_text_candidates"] = sum(
                bool(item.get("needs_full_text")) and bool(item.get("pmcid")) for item in screen["results"]
            )
        save_json(packet_path, screen)
    print(f"Refreshed {len(retained)} candidate records with {requests} NCBI EFetch calls; omitted {len(out_of_window)} truly out-of-window records.")
    return packet


def context_id(pmid: str, exposure: str, cancer: str) -> str:
    return f"{pmid}|{exposure}|{cancer}"


def one_line(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


@contextmanager
def _atomic_text_output(path: Path):
    """Yield a text handle whose complete contents atomically replace ``path``."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    try:
        with temporary.open("w", encoding="utf-8") as handle:
            yield handle
        temporary.replace(path)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def _write_json_record_stream(
    path: Path,
    metadata: dict[str, Any],
    records: Iterable[dict[str, Any]],
) -> None:
    """Atomically write a JSON object with a streamed ``records`` array."""
    with _atomic_text_output(path) as handle:
        handle.write("{")
        for key, value in metadata.items():
            handle.write(json.dumps(str(key), ensure_ascii=False))
            handle.write(":")
            json.dump(value, handle, ensure_ascii=False, separators=(",", ":"))
            handle.write(",")
        handle.write('"records":[')
        first = True
        for record in records:
            if not first:
                handle.write(",")
            json.dump(record, handle, ensure_ascii=False, separators=(",", ":"))
            first = False
        handle.write("]}")


def _json_lines(path: Path) -> Iterable[dict[str, Any]]:
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            if line.strip():
                yield json.loads(line)


def _exclusion_sort_key(item: dict[str, Any]) -> tuple[str, str, str]:
    return (
        str(item.get("pmid") or ""),
        str(item.get("exposure") or ""),
        str(item.get("cancer") or ""),
    )


def _merged_exclusion_records(paths: Iterable[Path]) -> Iterable[dict[str, Any]]:
    streams = [_json_lines(path) for path in paths]
    yield from heapq.merge(*streams, key=_exclusion_sort_key)


def write_reports(output_dir: Path, report_dir: Path) -> dict[str, Any]:
    require_candidate_generation_ready(output_dir)
    candidates = load_json(output_dir / "candidates.json", {})
    first_packet = load_json(output_dir / "first_screen.json", {})
    if not candidates or not first_packet:
        raise RuntimeError("Candidate, first-screen, and second-screen packets are required")

    articles = candidates.get("articles", [])
    article_by_pmid = {str(article.get("pmid")): article for article in articles}
    first_pass_count = first_packet.get("pass")

    report_dir.mkdir(parents=True, exist_ok=True)
    report_path = report_dir / "newStudies.txt"
    candidate_path = report_dir / "newCandidatePMIDs.txt"
    exclusion_path = report_dir / "newStudyExclusions.txt"
    with tempfile.TemporaryDirectory(
        prefix="report_exclusions_", dir=output_dir
    ) as temporary:
        temporary_root = Path(temporary)
        first_exclusions_path = temporary_root / "first.jsonl"
        second_exclusions_path = temporary_root / "second.jsonl"

        first_failures = sorted(
            (
                item
                for item in first_packet.get("results", [])
                if item.get("decision") == "FAIL"
            ),
            key=lambda item: (
                str(item.get("pmid") or str(item.get("context_id", "")).split("|", 1)[0]),
                str(item.get("exposure") or ""),
                str(item.get("cancer") or ""),
            ),
        )
        with first_exclusions_path.open("w", encoding="utf-8") as handle:
            for item in first_failures:
                pmid = str(
                    item.get("pmid")
                    or str(item.get("context_id", "")).split("|", 1)[0]
                )
                article = article_by_pmid.get(pmid, {})
                record = {
                    "pmid": pmid,
                    "published_date": article.get("published_date") or "Unknown",
                    "title": article.get("title") or "",
                    "exposure": item.get("exposure"),
                    "cancer": item.get("cancer"),
                    "screen_layer": "first",
                    "exclusion_code": "S1-NOT-DIRECT",
                    "reason": item.get("reason")
                    or "Not a direct exposure-disease incidence match.",
                }
                handle.write(json.dumps(record, ensure_ascii=False) + "\n")
        first_exclusion_count = len(first_failures)
        del first_failures, first_packet

        second_packet = load_json(output_dir / "second_screen.json", {})
        if not second_packet:
            raise RuntimeError(
                "Candidate, first-screen, and second-screen packets are required"
            )
        second_results = second_packet.pop("results", [])
        second_exclusions = sorted(
            (
                item
                for item in second_results
                if item.get("eligibility") == "EXCLUDE"
            ),
            key=_exclusion_sort_key,
        )
        with second_exclusions_path.open("w", encoding="utf-8") as handle:
            for item in second_exclusions:
                record = {
                    "pmid": item.get("pmid"),
                    "published_date": item.get("published_date") or "Unknown",
                    "title": item.get("title") or "",
                    "exposure": item.get("exposure"),
                    "cancer": item.get("cancer"),
                    "screen_layer": "second",
                    "exclusion_code": item.get("exclusion_code"),
                    "reason": item.get("reason") or "Excluded by the detailed screen.",
                }
                handle.write(json.dumps(record, ensure_ascii=False) + "\n")
        exclusion_count = first_exclusion_count + len(second_exclusions)
        del second_exclusions

        contexts_by_pmid: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for item in second_results:
            if item.get("eligibility") == "INCLUDE":
                contexts_by_pmid[str(item["pmid"])].append(item)
        del second_results, second_packet
        included_count = sum(len(values) for values in contexts_by_pmid.values())
        eligible_pmid_count = len(contexts_by_pmid)
        needs_full_text_count = sum(
            bool(item.get("needs_full_text"))
            for values in contexts_by_pmid.values()
            for item in values
        )
        included_with_pmcid = sum(
            bool(item.get("pmcid"))
            for values in contexts_by_pmid.values()
            for item in values
        )

        exclusion_streams = (first_exclusions_path, second_exclusions_path)
        _write_json_record_stream(
            output_dir / "pre_full_text_exclusions.json",
            {
                "schema_version": 1,
                "status": "preliminary_r1_r2",
                "count": exclusion_count,
            },
            _merged_exclusion_records(exclusion_streams),
        )

        with _atomic_text_output(report_path) as handle:
            report_lines = [
                "MetaHeart new-study report",
                "============================",
                "Publication-date search window: "
                + publication_window_text(
                    candidates.get("publication_date_start"),
                    candidates.get("publication_date_end"),
                ),
                "Disease endpoints: "
                + ", ".join(candidates.get("disease_types") or DISEASE_QUERIES),
                "Outcome: Incidence",
                f"Listed exposures searched: {candidates.get('listed_exposures')}",
                f"Previously saved PMID/exposure/disease contexts omitted: {candidates.get('saved_contexts_omitted')}",
                f"Unsaved candidate PMIDs indexed: {candidates.get('candidate_pmids')}",
                f"First-screen passing contexts: {first_pass_count}",
                f"Second-screen eligible contexts: {included_count}",
                f"Second-screen eligible unique PMIDs: {len(contexts_by_pmid)}",
                f"Eligible contexts needing full text: {needs_full_text_count}",
                f"Eligible contexts with PMCID: {included_with_pmcid}",
                "",
                "IMPORTANT STATUS",
                "----------------",
                "This file was written after both relevance screens and before any PMC full-text retrieval, saved-result mutation, or diagnostic regeneration.",
                "Missing effect sizes or p-values were not used as exclusion reasons.",
                "",
                "PRELIMINARILY ELIGIBLE NEW STUDIES",
                "-----------------------------------",
            ]
            handle.write("\n".join(report_lines) + "\n")
            for pmid in sorted(contexts_by_pmid, key=int):
                contexts = contexts_by_pmid[pmid]
                first = contexts[0]
                article_lines = [
                    "",
                    f"PMID: {pmid}",
                    f"Published date: {first.get('published_date') or 'Unknown'}",
                    f"PMCID: {first.get('pmcid') or 'None found'}",
                    f"Title: {one_line(first.get('title')) or 'Not available from PubMedArticle XML'}",
                    f"Authors: {', '.join(first.get('authors') or []) or 'Not available'}",
                    f"Journal: {one_line(first.get('journal')) or 'Not available'}",
                    f"PubMed: {first.get('pubmed_url') or ''}",
                ]
                handle.write("\n".join(article_lines) + "\n")
                for context in contexts:
                    context_lines = [
                        f"  Context: {context.get('exposure')} | {context.get('cancer')} | Incidence",
                        f"  Second-screen reason: {one_line(context.get('reason'))}",
                        f"  Key evidence complete in title/abstract/MeSH: {'Yes' if not context.get('missing_key_fields') else 'No'}",
                        f"  Preliminary JBI: {context.get('jbi', {}).get('grade')} ({context.get('jbi', {}).get('score_percent')}%)",
                        f"  Full text required: {'Yes' if context.get('needs_full_text') else 'No'}",
                        f"  Missing key fields: {', '.join(map(str, context.get('missing_key_fields') or [])) or 'None'}",
                    ]
                    handle.write("\n".join(context_lines) + "\n")
            audit_lines = [
                "",
                "AUDIT FILES",
                "-----------",
                f"All unsaved candidate PMIDs: {candidate_path.name}",
                f"All first- and second-screen exclusions: {exclusion_path.name}",
                f"Machine-readable audit packet: {output_dir}",
            ]
            handle.write("\n".join(audit_lines) + "\n")

        with _atomic_text_output(candidate_path) as handle:
            handle.write(
                "Unsaved PubMed candidates before relevance screening\n"
                "====================================================\n"
                "PMID | Published date | Candidate contexts | Title\n"
            )
            for article in sorted(
                articles, key=lambda item: int(item.get("pmid") or 0)
            ):
                contexts = "; ".join(
                    f"{item['exposure']} / {item['cancer']} / Incidence"
                    for item in article.get("candidate_contexts", [])
                )
                handle.write(
                    f"{article.get('pmid')} | {article.get('published_date') or 'Unknown'} | "
                    f"{contexts} | {one_line(article.get('title'))}\n"
                )

        with _atomic_text_output(exclusion_path) as handle:
            handle.write(
                "MetaHeart preliminary R1/R2 exclusion ledger\n"
                "==============================================\n"
                "Finalize replaces this report with the canonical R1/R2/R3 ledger.\n"
                "PMID | Published date | Screen | Code | Exposure | Disease | Reason\n"
            )
            for item in _merged_exclusion_records(exclusion_streams):
                handle.write(
                    f"{item['pmid']} | {item['published_date']} | {item['screen_layer']} | "
                    f"{item['exclusion_code']} | {item['exposure']} | {item['cancer']} | "
                    f"{one_line(item['reason'])}\n"
                )
        del contexts_by_pmid

    summary = {
        "new_studies_report": str(report_path),
        "candidate_pmids_report": str(candidate_path),
        "exclusion_report": str(exclusion_path),
        "eligible_contexts": included_count,
        "eligible_pmids": eligible_pmid_count,
        "exclusion_contexts": exclusion_count,
    }
    print(json.dumps(summary, indent=2))
    return summary


def local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def jats_to_text(xml_bytes: bytes) -> str:
    root = ET.fromstring(xml_bytes)
    blocks = []
    allowed = {"article-title", "title", "p", "th", "td", "caption"}
    for element in root.iter():
        if local_name(element.tag) not in allowed:
            continue
        value = one_line(" ".join(element.itertext()))
        if value and (not blocks or value != blocks[-1]):
            blocks.append(value)
    return "\n".join(blocks)


def fetch_pmc_full_text(pmcid: str) -> bytes:
    last_error: Exception | None = None
    for attempt in range(4):
        attempted_api_key = Entrez.api_key
        try:
            wait_for_ncbi_request_slot()
            ncbi_resilience.wait_for_cooldown()
            attempted_api_key = ncbi_resilience.request_key(Entrez)
            with Entrez.efetch(api_key=attempted_api_key, db="pmc", id=pmcid, retmode="xml") as handle:
                return handle.read()
        except Exception as exc:  # pragma: no cover - network retry path
            last_error = exc
            if reject_invalid_ncbi_api_key(exc, attempted_api_key):
                continue
            time.sleep(2 ** attempt)
    raise RuntimeError(f"PMC EFetch failed for {pmcid}: {last_error}")


# ChatGPT is the only active track while Cornell DeepSeek V4 access is pending.
# The dormant validation track remains represented in durable audit metadata;
# provider-specific calls and validation live in dual_screening.py.


def _runtime_stub(name: str) -> dual_screening.TrackRuntime:
    # Standalone resume/finalize invocations must use the exact production
    # contract even when no API client is needed.
    load_dotenv(REPO_ROOT / "mykey.env", override=True)
    if name == "chatgpt":
        return dual_screening.TrackRuntime(
            name=name,
            client=None,
            first_model=dual_screening.CHATGPT_FIRST_MODEL,
            second_model=dual_screening.CHATGPT_SECOND_MODEL,
            full_text_model=dual_screening.CHATGPT_FULL_TEXT_MODEL,
            api_style="responses",
        )
    return dual_screening.TrackRuntime(
        name=name,
        client=None,
        first_model=os.getenv(
            "DEEPSEEK_FIRST_SCREEN_MODEL", dual_screening.DEEPSEEK_FIRST_MODEL
        ),
        second_model=os.getenv(
            "DEEPSEEK_SECOND_SCREEN_MODEL", dual_screening.DEEPSEEK_SECOND_MODEL
        ),
        full_text_model=os.getenv(
            "DEEPSEEK_FULL_TEXT_MODEL", dual_screening.DEEPSEEK_FULL_TEXT_MODEL
        ),
        api_style="chat_completions",
    )


def _screening_runtimes(
    runtimes: dict[str, dual_screening.TrackRuntime] | None,
    calls_required: bool,
    track_names: tuple[str, ...] | None = None,
) -> dict[str, dual_screening.TrackRuntime]:
    requested = tuple(track_names or dual_screening.DEFAULT_ACTIVE_TRACK_NAMES)
    if runtimes is not None:
        runtime_names = tuple(
            name for name in dual_screening.TRACK_NAMES if name in runtimes
        )
        if (
            "chatgpt" not in runtime_names
            or set(runtime_names) != set(runtimes)
            or (track_names is not None and set(runtime_names) != set(requested))
        ):
            raise ValueError(
                "runtimes must include chatgpt and match the run's active tracks"
            )
        return {name: runtimes[name] for name in runtime_names}
    unknown = set(requested) - set(dual_screening.TRACK_NAMES)
    if unknown or "chatgpt" not in requested:
        raise ValueError("active tracks must include chatgpt and contain only known tracks")
    if calls_required:
        return {
            name: dual_screening.configure_runtime(name, REPO_ROOT)
            for name in requested
        }
    return {name: _runtime_stub(name) for name in requested}


def _screening_track_names(
    output_dir: Path,
    runtimes: dict[str, dual_screening.TrackRuntime] | None = None,
) -> tuple[str, ...]:
    """Resolve and pin active tracks so every resumable stage uses one mode."""
    if runtimes is not None:
        proposed = tuple(
            name for name in dual_screening.TRACK_NAMES if name in runtimes
        )
        if "chatgpt" not in proposed or set(proposed) != set(runtimes):
            raise ValueError("runtimes must include chatgpt and contain only known tracks")
    else:
        proposed = ()

    status = load_json(output_dir / "validation_status.json", {})
    persisted = tuple(status.get("active_tracks") or ())
    if persisted:
        if (
            "chatgpt" not in persisted
            or set(persisted) - set(dual_screening.TRACK_NAMES)
        ):
            raise RuntimeError("validation_status.json contains invalid active tracks")
        if proposed and set(proposed) != set(persisted):
            raise RuntimeError("Provided runtimes do not match this run's persisted mode")
        return tuple(name for name in dual_screening.TRACK_NAMES if name in persisted)
    if proposed:
        return proposed

    # A run without a persisted mode always starts in the safe current default;
    # stale DeepSeek artifacts must never opt a run into validation implicitly.
    return dual_screening.DEFAULT_ACTIVE_TRACK_NAMES


def first_screen(
    output_dir: Path,
    batch_size: int = 20,
    force: bool = False,
    *,
    runtimes: dict[str, dual_screening.TrackRuntime] | None = None,
) -> dict[str, Any]:
    require_candidate_generation_ready(output_dir)
    candidates = load_json(output_dir / "candidates.json", {})
    track_names = _screening_track_names(output_dir, runtimes)
    configured = _screening_runtimes(
        runtimes, bool(candidates.get("articles")), track_names
    )
    dual_screening.write_validation_status(output_dir, candidates, track_names)
    packets = {
        name: dual_screening.run_first_track(
            output_dir, candidates, configured[name], batch_size=batch_size, force=force
        )
        for name in track_names
    }
    canonical = packets["chatgpt"]
    save_json(output_dir / "first_screen.json", canonical)
    return canonical


def second_screen(
    output_dir: Path,
    batch_size: int = 8,
    force: bool = False,
    *,
    runtimes: dict[str, dual_screening.TrackRuntime] | None = None,
) -> dict[str, Any]:
    require_candidate_generation_ready(output_dir)
    candidates = load_json(output_dir / "candidates.json", {})
    track_names = _screening_track_names(output_dir, runtimes)
    first_packets = {
        name: load_json(output_dir / f"{name}_first_screen.json", {})
        for name in track_names
    }
    if any(not packet for packet in first_packets.values()):
        raise RuntimeError("Every active first-screen packet is required")
    calls_required = any(
        item.get("decision") == "PASS"
        for packet in first_packets.values()
        for item in packet.get("results", [])
    )
    configured = _screening_runtimes(runtimes, calls_required, track_names)
    packets = {
        name: dual_screening.run_second_track(
            output_dir,
            candidates,
            first_packets[name],
            configured[name],
            batch_size=batch_size,
            force=force,
        )
        for name in track_names
    }
    canonical = packets["chatgpt"]
    save_json(output_dir / "second_screen.json", canonical)
    return canonical


def full_text_review(
    output_dir: Path,
    force: bool = False,
    *,
    runtimes: dict[str, dual_screening.TrackRuntime] | None = None,
    fetcher: Any = None,
    parser: Any = None,
) -> dict[str, Any]:
    require_candidate_generation_ready(output_dir)
    track_names = _screening_track_names(output_dir, runtimes)
    second_packets = {
        name: load_json(output_dir / f"{name}_second_screen.json", {})
        for name in track_names
    }
    if any(not packet for packet in second_packets.values()):
        raise RuntimeError("Every active second-screen packet is required")

    expected_runtimes = _screening_runtimes(runtimes, False, track_names)
    packets: dict[str, dict[str, Any]] = {}
    if not force:
        for name in track_names:
            existing = load_json(output_dir / f"{name}_full_text_review.json", {})
            if not existing:
                continue
            contexts = {
                str(item.get("context_id") or ""): item
                for item in second_packets[name].get("results", [])
                if dual_screening.is_full_text_candidate(item)
            }
            manual_adjudications = (
                dual_screening.load_full_text_manual_adjudications(
                    output_dir,
                    contexts,
                )
            )
            try:
                dual_screening.validate_full_text_packet_lineage(
                    second_packets[name],
                    existing,
                    name,
                    expected_runtimes[name].full_text_model,
                    manual_adjudications=manual_adjudications,
                )
            except dual_screening.ScreeningValidationError:
                continue
            existing_results = {
                item["context_id"]: item for item in existing.get("results", [])
            }
            dual_screening.reconcile_completed_problem_ledger(
                output_dir,
                existing_results,
                track=name,
                stage="full_text",
            )
            packets[name] = existing

    missing_tracks = [
        name for name in track_names if name not in packets
    ]
    if not missing_tracks:
        canonical = dict(packets["chatgpt"])
        canonical["ncbi_requests"] = 0
        canonical["reused_tracks"] = list(track_names)
        save_json(output_dir / "full_text_review.json", canonical)
        return canonical

    pmc_required = any(
        dual_screening.is_full_text_candidate(item)
        for name, packet in second_packets.items()
        if name in missing_tracks
        for item in packet.get("results", [])
    )
    if pmc_required and fetcher is None:
        try:
            configure_entrez()
        except Exception as exc:
            configuration_error = f"NCBI configuration failed: {type(exc).__name__}: {exc}"

            def unavailable_fetcher(_pmcid: str) -> bytes:
                raise RuntimeError(configuration_error)

            fetcher = unavailable_fetcher
    sources, ncbi_requests = dual_screening.prepare_full_text_sources(
        output_dir,
        [second_packets[name] for name in missing_tracks],
        fetcher or fetch_pmc_full_text,
        parser or jats_to_text,
        force=force,
    )

    configured: dict[str, dual_screening.TrackRuntime] = dict(expected_runtimes)
    if runtimes is None:
        for name in missing_tracks:
            track_needs_model_call = any(
                dual_screening.is_full_text_candidate(item)
                and sources.get(str(item.get("pmcid") or ""), {}).get("status")
                == "full_text"
                and not dual_screening.is_pdf_source(
                    sources.get(str(item.get("pmcid") or ""), {})
                )
                for item in second_packets[name].get("results", [])
            )
            if track_needs_model_call:
                configured[name] = dual_screening.configure_runtime(name, REPO_ROOT)

    try:
        for name in missing_tracks:
            packets[name] = dual_screening.run_full_text_track(
                output_dir,
                second_packets[name],
                sources,
                configured[name],
                force=force,
            )
    except dual_screening.ScreeningValidationError:
        # Never leave an older convenience/canonical packet looking current when
        # the exact gated PMC retrieval or full-text Luna stage is blocked.
        (output_dir / "full_text_review.json").unlink(missing_ok=True)
        raise
    canonical = dict(packets["chatgpt"])
    canonical["ncbi_requests"] = ncbi_requests
    canonical["reused_tracks"] = [
        name for name in track_names if name not in missing_tracks
    ]
    save_json(output_dir / "full_text_review.json", canonical)
    # Raw PMC text is a transient model input. The durable packets retain only
    # PMCID, source status, and the short field-specific supporting excerpts.
    full_text_dir = output_dir / "full_text"
    if full_text_dir.exists():
        for text_path in full_text_dir.glob("*.txt"):
            text_path.unlink(missing_ok=True)
        try:
            full_text_dir.rmdir()
        except OSError:
            pass
    return canonical


def _write_dual_final_reports(
    output_dir: Path,
    report_dir: Path,
    canonical: dict[str, Any],
) -> None:
    report_dir.mkdir(parents=True, exist_ok=True)
    studies_path = report_dir / "newStudies.txt"
    with _atomic_text_output(studies_path) as handle:
        handle.write(
            "MetaHeart monthly evidence update — canonical ChatGPT disposition\n"
            "=================================================================\n"
            "Window: "
            + publication_window_text(
                canonical.get("publication_date_start"),
                canonical.get("publication_date_end"),
            )
            + "\n"
            "Only ChatGPT INCLUDE_META records may update saved web-platform caches.\n"
            "Moderate and Good JBI records are poolable when all key evidence is supported.\n"
            "Fair records require PMC full-text review and remain unpooled unless upgraded.\n"
            "Mendelian-randomization and genotype-interaction papers are exclusions.\n"
        )
        for item in canonical.get("results", []):
            extraction = item.get("extraction") or {}
            jbi = item.get("jbi") or {}
            handle.write(
                "\n"
                f"PMID: {item.get('pmid')}\n"
                f"PMCID: {item.get('pmcid') or 'None found'}\n"
                f"Context: {item.get('exposure')} | {item.get('cancer')} | Incidence\n"
                f"Title: {one_line(item.get('title'))}\n"
                f"Final status: {item.get('final_status')}\n"
                f"Code: {item.get('exclusion_code') or 'None'}\n"
                f"Reason: {one_line(item.get('reason'))}\n"
                f"JBI: {jbi.get('grade') or 'Not applicable'} ({jbi.get('score_percent', 'NA')}%)\n"
                f"Exposure subtype: {extraction.get('exposure_subtype') or 'Not applicable'}\n"
                f"Gender: {extraction.get('gender') or 'NA'}\n"
                f"Ethnicity: {extraction.get('ethnicity') or 'NA'}\n"
            )

    summary_temporary = (report_dir / "summary.txt").with_suffix(".txt.tmp")
    try:
        shutil.copyfile(studies_path, summary_temporary)
        summary_temporary.replace(report_dir / "summary.txt")
    except BaseException:
        summary_temporary.unlink(missing_ok=True)
        raise

    with _atomic_text_output(report_dir / "newStudyExclusions.txt") as handle:
        handle.write(
            "MetaHeart canonical exclusion ledger\n"
            "===================================\n"
            "Every excluded context retains its PMID and one-sentence reason.\n\n"
        )
        for item in canonical.get("results", []):
            if item.get("final_status") != "EXCLUDE":
                continue
            handle.write(
                f"{item.get('pmid') or str(item.get('context_id', '')).split('|', 1)[0]} | "
                f"{item.get('screen_layer')} | {item.get('exclusion_code')} | "
                f"{item.get('exposure')} | {item.get('cancer')} | "
                f"{dual_screening.one_sentence(item.get('reason'))}\n"
            )


RECLASSIFICATION_WORDING_BOUNDARIES = {
    "fish oil": (
        re.compile(r"\bfish[\s-]+oils?\b", flags=re.IGNORECASE),
        {"source"},
        (
            "The article does not use explicit fish-oil wording; DHA-, EPA-, or "
            "omega-3-only evidence cannot remain classified as Fish oil."
        ),
    ),
    "tomato": (
        re.compile(r"\btomato(?:es)?\b", flags=re.IGNORECASE),
        {"source"},
        (
            "The article does not mention tomato wording; lycopene-only evidence "
            "cannot remain classified as Tomato."
        ),
    ),
    "omega-3 fatty acids": (
        re.compile(r"\b(?:omega[\s-]*3|n[\s-]*3)\b", flags=re.IGNORECASE),
        {"source", "approved_target"},
        (
            "The article does not use omega-3 or n-3 family wording; an EPA- or "
            "DHA-only record belongs to its atomic exposure and reaches Omega-3 "
            "fatty acids only through post-screen hierarchy rollup."
        ),
    ),
    "eicosapentaenoic acid": (
        re.compile(r"\beicosapentaenoic\b|\bEPA\b", flags=re.IGNORECASE),
        {"approved_target"},
        "The article does not mention EPA or eicosapentaenoic acid.",
    ),
    "docosahexaenoic acid": (
        re.compile(r"\bdocosahexaenoic\b|\bDHA\b", flags=re.IGNORECASE),
        {"approved_target"},
        "The article does not mention DHA or docosahexaenoic acid.",
    ),
    "lycopene": (
        re.compile(r"\blycopene\b|\blyc-o-mato\b", flags=re.IGNORECASE),
        {"approved_target"},
        "The article does not mention lycopene.",
    ),
}


def _article_wording_text(article: dict[str, Any]) -> str:
    mesh = article.get("mesh") or []
    return " ".join(
        [
            str(article.get("title") or ""),
            str(article.get("abstract") or ""),
            " ".join(
                json.dumps(value, ensure_ascii=False, sort_keys=True)
                if isinstance(value, (dict, list))
                else str(value)
                for value in mesh
            ),
        ]
    ).translate(str.maketrans({"–": "-", "—": "-", "−": "-"}))


def _screened_wording_text(
    article: dict[str, Any], result: dict[str, Any]
) -> str:
    """Combine PubMed text with source-validated extraction excerpts."""
    extraction = result.get("extraction") or {}
    evidence = extraction.get("evidence") or {}
    excerpts = [
        str(entry.get("excerpt") or "")
        for entry in evidence.values()
        if isinstance(entry, dict)
    ]
    return " ".join(
        [
            _article_wording_text(article),
            str(extraction.get("comparison_type") or ""),
            str(extraction.get("exposure_subtype") or ""),
            *excerpts,
        ]
    ).translate(str.maketrans({"–": "-", "—": "-", "−": "-"}))


def apply_reclassification_wording_boundaries(
    candidates: dict[str, Any],
    final_packet: dict[str, Any],
) -> dict[str, Any]:
    """Deterministically enforce the narrowed source definitions.

    Luna and Sol still screen every approved source and target context.  This
    final guard prevents a model from reaffirming the exact legacy leakage the
    revision was created to repair: EPA/DHA/omega-3 wording is not Fish oil,
    and lycopene wording is not Tomato unless the article actually says tomato.
    """
    if candidates.get("run_mode") != "included_reclassification":
        return final_packet
    article_by_pmid = {
        str(article.get("pmid") or ""): article
        for article in candidates.get("articles", [])
    }
    roles_by_context = {
        dual_screening.context_id(
            str(article.get("pmid") or ""),
            str(context.get("exposure") or ""),
            str(context.get("cancer") or ""),
        ): set(context.get("reclassification_roles") or [])
        for article in candidates.get("articles", [])
        for context in article.get("candidate_contexts", [])
    }
    guarded = dict(final_packet)
    guarded_results = []
    for result in final_packet.get("results", []):
        item = dict(result)
        cid = str(item.get("context_id") or "")
        exposure_key = str(item.get("exposure") or "").casefold()
        boundary = RECLASSIFICATION_WORDING_BOUNDARIES.get(exposure_key)
        if boundary:
            pattern, guarded_roles, reason = boundary
            article = article_by_pmid.get(str(item.get("pmid") or ""), {})
            if roles_by_context.get(cid, set()).intersection(
                guarded_roles
            ) and not pattern.search(_screened_wording_text(article, item)):
                item["status_before_reclassification_wording_guard"] = item.get(
                    "final_status"
                )
                item["reason_before_reclassification_wording_guard"] = item.get(
                    "reason"
                )
                item.update(
                    {
                        "final_status": "EXCLUDE",
                        "full_text_status": "EXCLUDE",
                        "screen_layer": "deterministic_reclassification_wording",
                        "exclusion_code": "S2-EXPOSURE-MISMATCH",
                        "reason": reason,
                        "extraction": None,
                        "jbi": None,
                    }
                )
        guarded_results.append(item)
    guarded["results"] = guarded_results
    guarded["counts"] = dict(
        Counter(item.get("final_status") for item in guarded_results)
    )
    return guarded


def _validated_finalization_inputs(
    output_dir: Path,
    candidates: dict[str, Any],
    track: str,
    runtime: dual_screening.TrackRuntime,
) -> tuple[
    dict[str, dict[str, Any]],
    dict[str, tuple[str, str]],
    dict[str, dict[str, Any]],
    dict[str, dict[str, Any]],
    dict[str, Any],
]:
    """Validate lineage once while releasing each superseded stage packet."""
    expected = dual_screening.expected_contexts(candidates)
    first_packet = load_json(output_dir / f"{track}_first_screen.json", {})
    if not first_packet:
        raise RuntimeError(f"Incomplete {track} first-screen packet")
    dual_screening._validate_packet_header(  # noqa: SLF001
        first_packet,
        stage="first",
        track=track,
        expected_model=runtime.first_model,
    )
    dual_screening._require_exact_context_ids(  # noqa: SLF001
        first_packet,
        expected,
        track=track,
        stage="first",
    )
    for item in first_packet.get("results", []):
        if item.get("decision") not in {"PASS", "FAIL"}:
            raise dual_screening.ScreeningValidationError(
                f"{track} first result {item.get('context_id')} has an invalid decision"
            )
    if first_packet.get("input_digest") != dual_screening.first_input_digest(
        candidates, runtime.first_model
    ):
        raise dual_screening.ScreeningValidationError(
            f"{track} first input_digest does not match candidates.json"
        )
    expected_second_digest = dual_screening.second_input_digest(
        candidates,
        first_packet,
        runtime.second_model,
    )
    first_index = {
        str(item["context_id"]): (
            str(item["decision"]),
            dual_screening.one_sentence(item.get("reason")),
        )
        for item in first_packet.get("results", [])
    }
    first_model = first_packet["model"]
    first_digest = first_packet["input_digest"]
    del first_packet

    second_packet = load_json(output_dir / f"{track}_second_screen.json", {})
    if not second_packet:
        raise RuntimeError(f"Incomplete {track} second-screen packet")
    dual_screening._validate_packet_header(  # noqa: SLF001
        second_packet,
        stage="second",
        track=track,
        expected_model=runtime.second_model,
    )
    passing = {
        context_id
        for context_id, (decision, _reason) in first_index.items()
        if decision == "PASS"
    }
    dual_screening._require_exact_context_ids(  # noqa: SLF001
        second_packet,
        passing,
        track=track,
        stage="second",
    )
    for item in second_packet.get("results", []):
        if item.get("eligibility") not in {"INCLUDE", "EXCLUDE"}:
            raise dual_screening.ScreeningValidationError(
                f"{track} second result {item.get('context_id')} has invalid eligibility"
            )
    if second_packet.get("source_first_model") != first_model:
        raise dual_screening.ScreeningValidationError(
            f"{track} second packet is not linked to the current first-screen model"
        )
    if second_packet.get("source_first_input_digest") != first_digest:
        raise dual_screening.ScreeningValidationError(
            f"{track} second packet is not linked to the current first-screen digest"
        )
    if second_packet.get("input_digest") != expected_second_digest:
        raise dual_screening.ScreeningValidationError(
            f"{track} second input_digest does not match candidate/first-screen lineage"
        )
    del passing, expected_second_digest

    full_text_packet = load_json(
        output_dir / f"{track}_full_text_review.json", {}
    )
    if not full_text_packet:
        raise RuntimeError(f"Incomplete {track} full-text packet")
    dual_screening.validate_full_text_packet_lineage(
        second_packet,
        full_text_packet,
        track,
        runtime.full_text_model,
    )
    lineage = {
        "protocol_version": dual_screening.SCREENING_PROTOCOL_VERSION,
        "screening_models": {
            "first": first_model,
            "second": second_packet["model"],
            "full_text": full_text_packet["model"],
        },
        "screening_input_digests": {
            "first": first_digest,
            "second": second_packet["input_digest"],
            "full_text": full_text_packet["input_digest"],
        },
    }
    second_index = {
        str(item["context_id"]): item
        for item in second_packet.get("results", [])
    }
    full_text_index = {
        str(item["context_id"]): item
        for item in full_text_packet.get("results", [])
    }
    # The row dictionaries remain owned by the compact indexes; the giant
    # packet containers and their metadata are no longer live together.
    del second_packet, full_text_packet
    return expected, first_index, second_index, full_text_index, lineage


def _finalize_track_from_indexes(
    expected: dict[str, dict[str, Any]],
    first: dict[str, tuple[str, str]],
    second: dict[str, dict[str, Any]],
    full_text: dict[str, dict[str, Any]],
    track: str,
    publication_date_start: str | None,
    publication_date_end: str | None,
) -> dict[str, Any]:
    """Finalize validated contexts while consuming the three stage indexes."""
    from scripts.dietary_only_policy import apply_record
    results = []
    wald_confidence_intervals = 0
    wald_p_values = 0
    moderate_good_contexts = 0
    moderate_good_pmids: set[str] = set()
    missing_field_contexts: Counter[str] = Counter()
    missing_field_pmids: dict[str, set[str]] = {
        field: set() for field in dual_screening.KEY_EVIDENCE_FIELDS
    }

    for cid, base in expected.items():
        first_item = first.pop(cid, None)
        if first_item is None:
            raise dual_screening.ScreeningValidationError(
                f"{track} finalization lacks first-screen context {cid}"
            )
        decision, first_reason = first_item
        if decision == "FAIL":
            final = {
                **{
                    key: value
                    for key, value in base.items()
                    if key != "protocol_exclusion" and not key.startswith("_")
                },
                "final_status": "EXCLUDE",
                "full_text_status": "EXCLUDE",
                "screen_layer": "first",
                "exclusion_code": "S1-NOT-DIRECT",
                "reason": first_reason,
                "extraction": None,
                "jbi": None,
            }
        else:
            second_item = second.pop(cid, None)
            if second_item is None:
                raise dual_screening.ScreeningValidationError(
                    f"{track} finalization lacks second-screen context {cid}"
                )
            if second_item["eligibility"] == "EXCLUDE":
                final = {
                    **second_item,
                    "final_status": "EXCLUDE",
                    "full_text_status": "EXCLUDE",
                    "screen_layer": "second",
                }
            elif cid in full_text:
                final = {**full_text.pop(cid), "screen_layer": "full_text"}
                if isinstance(final.get("extraction"), dict):
                    final["extraction"] = dict(final["extraction"])
                    dual_screening.add_wald_derivations(final["extraction"])
                    final["missing_key_fields"] = dual_screening.missing_key_fields(
                        final["extraction"]
                    )
                    final["invalid_key_fields"] = dual_screening.invalid_key_fields(
                        final["extraction"]
                    )
                    if final.get("final_status") != "EXCLUDE":
                        poolable = dual_screening.is_poolable(
                            final["extraction"], final.get("jbi")
                        )
                        final_status = (
                            "INCLUDE_META" if poolable else "ELIGIBLE_NOT_POOLABLE"
                        )
                        if final_status != final.get("final_status"):
                            final["reason"] = (
                                "Wald-derived uncertainty completed the key evidence, "
                                "and the JBI grade is Moderate or Good."
                                if poolable
                                else final.get("reason")
                            )
                        final["final_status"] = final_status
                        final["full_text_status"] = final_status
            else:
                final_extraction = (
                    dict(second_item["extraction"])
                    if isinstance(second_item.get("extraction"), dict)
                    else second_item.get("extraction")
                )
                dual_screening.add_wald_derivations(final_extraction)
                poolable = dual_screening.is_poolable(
                    final_extraction, second_item.get("jbi")
                )
                final_status = (
                    "INCLUDE_META" if poolable else "ELIGIBLE_NOT_POOLABLE"
                )
                reason = (
                    "The title, abstract, and MeSH extraction contains complete Moderate-or-Good evidence for pooling."
                    if poolable
                    else "The study is relevant, but required evidence remains incomplete or its JBI grade is Fair."
                )
                final = {
                    **second_item,
                    "final_status": final_status,
                    "full_text_status": final_status,
                    "screen_layer": "second",
                    "reason": reason,
                    "missing_key_fields": dual_screening.missing_key_fields(
                        final_extraction
                    ),
                    "invalid_key_fields": dual_screening.invalid_key_fields(
                        final_extraction
                    ),
                    "extraction": final_extraction,
                }

        protocol_block = base.get("protocol_exclusion")
        if protocol_block:
            code, reason = protocol_block
            final.update(
                {
                    "final_status": "EXCLUDE",
                    "full_text_status": "EXCLUDE",
                    "screen_layer": "deterministic_protocol",
                    "exclusion_code": code,
                    "reason": reason,
                    "extraction": None,
                    "jbi": None,
                }
            )
        final = dual_screening.apply_whole_food_subtype_disposition(final)
        final = apply_record(final, base.get("exposure"))
        final["track"] = track
        results.append(final)
        status = str(final["final_status"])
        extraction = final.get("extraction") or {}
        if status != "EXCLUDE":
            wald_confidence_intervals += (
                extraction.get("ci_method")
                == dual_screening.WALD_CONFIDENCE_INTERVAL_METHOD
            )
            wald_p_values += (
                extraction.get("p_value_method")
                == dual_screening.WALD_P_VALUE_METHOD
            )
        missing = dual_screening.missing_key_fields(final.get("extraction"))
        if (
            status == "ELIGIBLE_NOT_POOLABLE"
            and (final.get("jbi") or {}).get("grade") in {"Moderate", "Good"}
            and missing
        ):
            pmid = str(final.get("pmid"))
            moderate_good_contexts += 1
            moderate_good_pmids.add(pmid)
            for field in missing:
                missing_field_contexts[field] += 1
                missing_field_pmids[field].add(pmid)

    if first or second or full_text:
        raise dual_screening.ScreeningValidationError(
            f"{track} finalization retained unexpected screening contexts"
        )
    results.sort(key=lambda item: item["context_id"])
    return {
        "schema_version": 2,
        "created_at": dual_screening.utc_now(),
        "track": track,
        "publication_date_start": publication_date_start,
        "publication_date_end": publication_date_end,
        "counts": dict(Counter(item["final_status"] for item in results)),
        "wald_confidence_intervals_computed": wald_confidence_intervals,
        "wald_confidence_interval_method": (
            dual_screening.WALD_CONFIDENCE_INTERVAL_METHOD
        ),
        "wald_p_values_computed": wald_p_values,
        "wald_p_value_method": dual_screening.WALD_P_VALUE_METHOD,
        "moderate_good_missing_key_evidence": {
            "contexts": moderate_good_contexts,
            "unique_pmids": len(moderate_good_pmids),
            "by_field_contexts": {
                field: missing_field_contexts.get(field, 0)
                for field in dual_screening.KEY_EVIDENCE_FIELDS
            },
            "by_field_unique_pmids": {
                field: len(missing_field_pmids[field])
                for field in dual_screening.KEY_EVIDENCE_FIELDS
            },
        },
        "results": results,
    }


def _write_canonical_exclusions_streaming(
    output_dir: Path,
    final_packet: dict[str, Any],
) -> None:
    """Write the complete exclusion ledger without a second giant record list."""
    count = sum(
        item.get("final_status") == "EXCLUDE"
        for item in final_packet.get("results", [])
    )

    def records() -> Iterable[dict[str, Any]]:
        for item in final_packet.get("results", []):
            if item.get("final_status") != "EXCLUDE":
                continue
            yield {
                "context_id": item["context_id"],
                "pmid": str(
                    item.get("pmid")
                    or str(item.get("context_id", "")).split("|", 1)[0]
                ),
                "pmcid": item.get("pmcid") or "",
                "exposure": item.get("exposure"),
                "cancer": item.get("cancer"),
                "published_date": item.get("published_date") or "Unknown",
                "screen_layer": item.get("screen_layer"),
                "exclusion_code": item.get("exclusion_code"),
                "reason": dual_screening.one_sentence(item.get("reason")),
            }

    _write_json_record_stream(
        output_dir / "exclusions.json",
        {
            "schema_version": 2,
            "created_at": dual_screening.utc_now(),
            "canonical_track": "chatgpt",
            "count": count,
        },
        records(),
    )


def _write_pending_validation_discrepancies(
    output_dir: Path,
    report_dir: Path,
    canonical: dict[str, Any],
) -> dict[str, Any]:
    """Record pending DeepSeek status without indexing every canonical row."""
    results = canonical.get("results", [])
    packet = {
        "schema_version": 1,
        "created_at": dual_screening.utc_now(),
        "canonical_track": "chatgpt",
        "validation_track": "deepseek",
        "validation_status": dual_screening.DEEPSEEK_VALIDATION_STATUS,
        "validation_reason": dual_screening.DEEPSEEK_VALIDATION_REASON,
        "compared_contexts": 0,
        "pending_contexts": len(results),
        "track_final_status_counts": {
            "chatgpt": dict(
                Counter(
                    item.get("final_status") or "MISSING" for item in results
                )
            ),
            "deepseek": {},
        },
        "discrepancy_count": 0,
        "records": [],
    }
    save_json(output_dir / "discrepancies.json", packet)
    report_dir.mkdir(parents=True, exist_ok=True)
    with _atomic_text_output(report_dir / "modelDiscrepancies.txt") as handle:
        handle.write(
            "MetaHeart DeepSeek validation status\n"
            "===================================\n"
            "Canonical web/cache result: ChatGPT\n"
            f"Validation status: {packet['validation_status']}\n"
            f"Pending ChatGPT contexts: {packet['pending_contexts']}\n"
            f"Reason: {packet['validation_reason']}\n"
            "No ChatGPT–DeepSeek comparison was performed and no agreement is implied.\n"
        )
    return packet


def finalize_evidence(output_dir: Path, report_dir: Path) -> dict[str, Any]:
    require_candidate_generation_ready(output_dir)
    candidates = load_json(output_dir / "candidates.json", {})
    track_names = _screening_track_names(output_dir)
    final_packets = {}
    for name in track_names:
        runtime = _runtime_stub(name)
        (
            expected,
            first_index,
            second_index,
            full_text_index,
            lineage,
        ) = _validated_finalization_inputs(
            output_dir,
            candidates,
            name,
            runtime,
        )
        final_packets[name] = _finalize_track_from_indexes(
            expected,
            first_index,
            second_index,
            full_text_index,
            name,
            candidates.get("publication_date_start"),
            candidates.get("publication_date_end"),
        )
        final_packets[name] = apply_reclassification_wording_boundaries(
            candidates, final_packets[name]
        )
        final_packets[name].update(lineage)
        save_json(output_dir / f"{name}_final_screening.json", final_packets[name])

    canonical = dict(final_packets["chatgpt"])
    for item in canonical.get("results", []):
        item["direct_exposure"] = item.get("exposure")
        item["inherited_exposures"] = inherited_exposures(str(item.get("exposure") or ""))
        item["direct_disease"] = item.get("cancer")
        item["inherited_diseases"] = inherited_diseases(
            str(item.get("cancer") or "")
        )
    canonical["canonical_track"] = "chatgpt"
    canonical["validation_status"] = (
        "completed"
        if "deepseek" in final_packets
        else dual_screening.DEEPSEEK_VALIDATION_STATUS
    )
    save_json(output_dir / "final_screening.json", canonical)
    _write_canonical_exclusions_streaming(output_dir, canonical)
    _write_dual_final_reports(output_dir, report_dir, canonical)
    if final_packets.get("deepseek") is None:
        _write_pending_validation_discrepancies(output_dir, report_dir, canonical)
    else:
        dual_screening.write_discrepancies(
            output_dir, report_dir, canonical, final_packets["deepseek"]
        )
    dual_screening.write_validation_status(
        output_dir,
        candidates,
        track_names,
        completed="deepseek" in final_packets,
    )
    return canonical


def json_compatible(value: Any) -> Any:
    """Convert pandas/numpy scalar values returned by meta_analysis to JSON."""
    if isinstance(value, dict):
        return {str(key): json_compatible(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [json_compatible(item) for item in value]
    if hasattr(value, "item"):
        try:
            value = value.item()
        except Exception:
            pass
    if isinstance(value, float) and (value != value or value in (float("inf"), float("-inf"))):
        return None
    return value


def stable_effect_id(item: dict[str, Any]) -> str:
    """Identify one direct screened estimate independently of parent roll-ups."""
    extraction = item.get("extraction") or {}
    payload = {
        "pmid": str(item.get("pmid") or ""),
        "direct_exposure": str(item.get("direct_exposure") or item.get("exposure") or ""),
        "direct_disease": str(item.get("direct_disease") or item.get("cancer") or ""),
        "outcome": str(item.get("outcome") or "Incidence"),
        "effect_type": extraction.get("effect_type"),
        "effect_size": extraction.get("effect_size"),
        "comparison_type": extraction.get("comparison_type"),
        "exposure_subtype": extraction.get("exposure_subtype"),
        "exposure_measurement_type": extraction.get("exposure_measurement_type"),
    }
    material = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def study_row(item: dict[str, Any]) -> dict[str, Any]:
    from scripts.dietary_only_policy import apply_record, AUDIT_FIELDS
    item = apply_record(item, item.get("exposure"))
    from scripts.evidence_display import finite_number
    extraction = item.get("extraction") or {}
    evidence = extraction.get("evidence") or {}
    jbi = item.get("jbi") or {}
    authors = item.get("authors") or []
    first_author = authors[0] if authors else "Unknown"
    year_match = re.search(r"\b(19|20)\d{2}\b", str(item.get("published_date") or ""))
    effect = finite_number(extraction.get("effect_size"))
    lower = finite_number(extraction.get("ci_lower"))
    upper = finite_number(extraction.get("ci_upper"))
    was_inverted = bool(extraction.get("needs_inversion"))
    if was_inverted and all(value is not None and value > 0 for value in (effect, lower, upper)):
        effect, lower, upper = 1 / float(effect), 1 / float(upper), 1 / float(lower)
    se = (
        round(
            (math.log(float(upper)) - math.log(float(lower)))
            / (2.0 * dual_screening.WALD_95_Z),
            16,
        )
        if lower is not None and upper is not None and 0 < lower < upper
        else None
    )
    p_value = extraction.get("p_value")
    p_value_support = str(extraction.get("p_value") or "")
    if extraction.get("p_value_method") == dual_screening.WALD_P_VALUE_METHOD:
        p_value_support = (
            "Computed from the effect and 95% CI using a two-sided Wald test "
            "on the log scale."
        )
    def excerpt(field: str) -> str:
        value = evidence.get(field) or {}
        return one_line(value.get("excerpt"))

    def evidence_url(field: str) -> str:
        value = evidence.get(field) or {}
        return one_line(value.get("url"))

    ci_support = excerpt("confidence_interval")
    if extraction.get("ci_method") == dual_screening.WALD_CONFIDENCE_INTERVAL_METHOD:
        ci_support = (
            "Computed from the reported ratio effect and two-sided p value using "
            "a 95% Wald interval on the log scale."
        )

    measurement_support = excerpt("exposure_measurement")
    raw_measurement = one_line(extraction.get("exposure_measurement_type")).lower()
    if any(term in raw_measurement for term in ("diet", "questionnaire", "self-report", "recall")):
        measurement_type = "dietary_intake"
    elif any(term in raw_measurement for term in ("biospecimen", "blood", "serum", "plasma", "urine")):
        measurement_type = "human_biospecimen"
    else:
        measurement_type = "unclear"
    total_n = finite_number(extraction.get("total_n"))
    cases = finite_number(extraction.get("cases"))
    direct_disease = str(
        item.get("direct_disease") or item.get("cancer") or ""
    )
    try:
        risk_details = baseline_risk_details(
            direct_disease,
            extraction.get("gender"),
        )
    except ValueError:
        # Keep historical non-cardiovascular test/legacy artifacts readable;
        # they are never part of the current DISEASE_QUERIES registry.
        risk_details = {
            "risk": None,
            "basis": "unsupported_legacy_disease",
        }
    estimated_cases = (
        int(round(float(total_n) * float(risk_details["risk"])))
        if cases is None and total_n is not None and risk_details["risk"] is not None
        else None
    )
    exposure_inherited = bool(item.get("hierarchy_inherited"))
    disease_inherited = bool(item.get("disease_hierarchy_inherited"))
    pool_exposure = bool(
        item.get("pool_in_exposure_parent_meta_analysis", not exposure_inherited)
    )
    pool_disease = bool(
        item.get("pool_in_disease_parent_meta_analysis", not disease_inherited)
    )
    row = {
        **{field: extraction[field] for field in AUDIT_FIELDS if field in extraction},
        "Effect ID": stable_effect_id(item),
        "Direct Exposure": item.get("direct_exposure") or item.get("exposure"),
        "Displayed Exposure": item.get("exposure"),
        "Hierarchy Inherited": exposure_inherited,
        "Direct Disease": direct_disease,
        "Displayed Disease": item.get("cancer"),
        "Disease Hierarchy Inherited": disease_inherited,
        "pool_in_exposure_parent_meta_analysis": pool_exposure,
        "pool_in_disease_parent_meta_analysis": pool_disease,
        "pool_in_parent_meta_analysis": bool(
            item.get(
                "pool_in_parent_meta_analysis",
                pool_exposure and pool_disease,
            )
        ),
        "Baseline Risk": risk_details["risk"],
        "Baseline Risk Basis": risk_details["basis"],
        "Study": f"{first_author} et al. ({year_match.group(0) if year_match else 'Unknown'}) [PMID: {item.get('pmid')}]",
        "PMID": str(item.get("pmid")),
        "PMCID": str(item.get("pmcid") or ""),
        "Effect Size": effect,
        "Lower CI": lower,
        "Upper CI": upper,
        "P Value": p_value,
        # Keep the test provenance available for reanalysis and exported results.
        **{field: extraction[field] for field in (
            "ci_confidence_level", "ci_method", "ci_imputed", "ci_source_p_value",
            "ci_source_p_value_role", "ci_targets_selected_estimate", "p_value_method",
            "p_value_reported_as", "p_value_relation", "p_value_is_exact", "p_value_test",
            "p_value_type", "p_value_kind", "p_value_is_two_sided", "p_value_is_wald",
            "p_value_is_two_sided_wald", "p_value_targets_selected_estimate",
            "p_value_imputed", "wald_inputs_same_estimate", "p_source_ci_role",
        ) if field in extraction},
        "Population": extraction.get("population") or "Human study population described in the cited article",
        "Location": extraction.get("location") or "NA",
        "Gender": extraction.get("gender") or "NA",
        "Ethnicity": extraction.get("ethnicity") or "NA",
        "Ethnicity Basis": extraction.get("ethnicity_basis") or "NA",
        "Ethnicity Supporting Text": extraction.get("ethnicity_supporting_text") or "NA",
        "Reference": one_line(item.get("title")),
        "Authors": ", ".join(authors),
        "Journal": one_line(item.get("journal")),
        "Year": year_match.group(0) if year_match else "Unknown",
        "Link": item.get("pubmed_url") or f"https://pubmed.ncbi.nlm.nih.gov/{item.get('pmid')}/",
        "Effect Type": extraction.get("effect_type"),
        "SE": se,
        "Sample Size": total_n,
        "Cases": cases,
        "Estimated Cases": estimated_cases,
        "Design": extraction.get("design"),
        "Timing": extraction.get("timing"),
        "Continent": extraction.get("continent"),
        "Stage": None,
        "Quality %": jbi.get("score_percent"),
        "Quality Score": jbi.get("grade"),
        "display_only": str(jbi.get("grade") or "").strip().lower() == "fair",
        "pooling_exclusion_reason": "Fair JBI: displayed for review; not included in pooled estimates." if str(jbi.get("grade") or "").strip().lower() == "fair" else None,
        "comparison_type": extraction.get("comparison_type"),
        "effect_inverted": was_inverted,
        "effect_direction_imputed": bool(extraction.get("effect_direction_imputed")),
        "effect_direction_imputation_reason": extraction.get("effect_direction_imputation_reason") or "",
        "Effect Direction Imputed": bool(extraction.get("effect_direction_imputed")),
        "Effect Direction Imputation Reason": extraction.get("effect_direction_imputation_reason") or "",
        "exposure_subtype": extraction.get("exposure_subtype") or "mixed_or_unclear",
        "pooling_stratum": extraction.get("exposure_subtype") or "mixed_or_unclear",
        "JBI": jbi.get("answers") or {},
        "exposure_measurement_type": measurement_type,
        "exposure_measurement_supporting_text": measurement_support,
        "extraction_evidence": evidence,
        "evidence_excerpt_source": (
            evidence_url("effect_size")
            or evidence_url("confidence_interval")
            or evidence_url("sample_size")
            or item.get("pubmed_url")
        ),
        "extraction_supporting_text": {
            "sample_size": excerpt("sample_size"),
            "cases": excerpt("cases"),
            "effect_size": excerpt("effect_size"),
            "effect_direction": excerpt("comparison"),
            "p_value": excerpt("p_value") or p_value_support,
            "confidence_interval": ci_support,
            "outcome_definition": f"Incident {item.get('cancer')}",
            "exposure_definition": excerpt("comparison") or one_line(extraction.get("comparison_type")),
            "design": excerpt("design"),
            "timing": excerpt("timing"),
            "continent": excerpt("continent"),
            "gender": excerpt("gender"),
            "ethnicity": excerpt("ethnicity"),
            "location": excerpt("location"),
        },
    }
    return meta_analysis.add_estimated_cases_to_row(row, direct_disease)


def _current_chatgpt_lineage_and_result_digest(
    output_dir: Path,
    candidates: dict[str, Any],
) -> tuple[dict[str, Any], str]:
    """Rebuild current canonical content, then retain only its stable digest."""
    runtime = _runtime_stub("chatgpt")
    try:
        (
            expected,
            first_index,
            second_index,
            full_text_index,
            lineage,
        ) = _validated_finalization_inputs(
            output_dir,
            candidates,
            "chatgpt",
            runtime,
        )
        expected_final = _finalize_track_from_indexes(
            expected,
            first_index,
            second_index,
            full_text_index,
            "chatgpt",
            candidates.get("publication_date_start"),
            candidates.get("publication_date_end"),
        )
    except (ValueError, RuntimeError) as exc:
        raise RuntimeError(f"ChatGPT screening lineage validation failed: {exc}") from exc
    expected_final = apply_reclassification_wording_boundaries(
        candidates, expected_final
    )
    for item in expected_final.get("results", []):
        item["direct_exposure"] = item.get("exposure")
        item["inherited_exposures"] = inherited_exposures(
            str(item.get("exposure") or "")
        )
        item["direct_disease"] = item.get("cancer")
        item["inherited_diseases"] = inherited_diseases(
            str(item.get("cancer") or "")
        )
    return lineage, _canonical_digest(expected_final.get("results", []))


def _validate_final_against_current_lineage(
    final_packet: dict[str, Any],
    lineage: dict[str, Any],
    expected_results_digest: str,
) -> None:
    if final_packet.get("canonical_track") != "chatgpt":
        raise RuntimeError("Apply requires the canonical ChatGPT final packet")
    if final_packet.get("protocol_version") != lineage["protocol_version"]:
        raise RuntimeError("Final screening protocol does not match current stage lineage")
    if final_packet.get("screening_models") != lineage["screening_models"]:
        raise RuntimeError("Final screening models do not match current stage lineage")
    if final_packet.get("screening_input_digests") != lineage[
        "screening_input_digests"
    ]:
        raise RuntimeError("Final screening digests do not match current stage lineage")
    if _canonical_digest(final_packet.get("results", [])) != expected_results_digest:
        raise RuntimeError(
            "Final screening results are stale or differ from the exact current "
            "candidate-to-Luna-to-Sol-to-conditional-Luna lineage."
        )


def _validate_current_chatgpt_lineage(
    output_dir: Path,
    candidates: dict[str, Any],
    final_packet: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compatibility wrapper for exact current canonical lineage validation."""
    lineage, expected_results_digest = _current_chatgpt_lineage_and_result_digest(
        output_dir,
        candidates,
    )
    packet = final_packet
    if packet is None:
        packet = load_json(output_dir / "final_screening.json", {})
    _validate_final_against_current_lineage(
        packet,
        lineage,
        expected_results_digest,
    )
    return lineage


def _validate_current_reclassification_scope(candidates: dict[str, Any]) -> None:
    """Bind included-only apply to the source union and approved targets now on disk."""
    if candidates.get("run_mode") != "included_reclassification":
        raise RuntimeError("Candidate packet is not an included-only reclassification run")
    current_records = included_reclassification_records()
    current_targets = reclassification_targets()
    expected_digest = _reclassification_source_digest(current_records, current_targets)
    if candidates.get("source_records_digest") != expected_digest:
        raise RuntimeError(
            "Reclassification source caches or approved targets changed after discovery; "
            "rediscover and rescreen before apply."
        )
    if _canonical_digest(candidates.get("reclassification_source_records")) != (
        _canonical_digest(current_records)
    ):
        raise RuntimeError("Reclassification source-record scope is stale")
    if candidates.get("reclassification_targets") != current_targets:
        raise RuntimeError("Reclassification approved-target scope is stale")
    if candidates.get("revision_aware") is not True or candidates.get(
        "rescreen_saved_contexts"
    ) is not True:
        raise RuntimeError("Reclassification candidates must request a complete rescreen")
    if candidates.get("publication_date_start") is not None or candidates.get(
        "publication_date_end"
    ) != str(revision_manifest().get("revision_date") or ""):
        raise RuntimeError("Reclassification revision-date scope is stale")
    if candidates.get("catalog") != "combined" or candidates.get(
        "disease_types"
    ) != list(DISEASE_QUERIES):
        raise RuntimeError("Reclassification catalog/disease scope is stale")
    if candidates.get("saved_contexts_omitted") != 0:
        raise RuntimeError("Reclassification candidates may not omit saved source contexts")
    requests = candidates.get("ncbi_requests") or {}
    if requests.get("esearch") != 0:
        raise RuntimeError("Included-only reclassification must never issue NCBI ESearch")
    if requests.get("total") != requests.get("efetch"):
        raise RuntimeError("Reclassification NCBI request accounting is inconsistent")

    expected_roles = _reclassification_context_roles(current_records, current_targets)
    expected_pmids = set(expected_roles)
    articles = candidates.get("articles")
    if not isinstance(articles, list):
        raise RuntimeError("Reclassification candidate articles must be an array")
    actual_pmids = [str(article.get("pmid") or "") for article in articles]
    if len(actual_pmids) != len(set(actual_pmids)) or set(actual_pmids) != expected_pmids:
        raise RuntimeError("Reclassification candidate PMIDs do not match current source caches")
    for article in articles:
        pmid = str(article.get("pmid") or "")
        expected_contexts = [
            _serialise_reclassification_context(exposure, cancer, detail)
            for (exposure, cancer), detail in sorted(
                expected_roles[pmid].items(),
                key=lambda item: (item[0][0].casefold(), item[0][1].casefold()),
            )
        ]
        if article.get("candidate_contexts") != expected_contexts:
            raise RuntimeError(
                f"Reclassification roles/contexts are stale for PMID {pmid}"
            )
    expected_exposures = sorted(
        {
            exposure
            for contexts in expected_roles.values()
            for exposure, _cancer in contexts
        },
        key=str.casefold,
    )
    if candidates.get("selected_exposures") != expected_exposures:
        raise RuntimeError("Reclassification selected exposure scope is stale")
    if candidates.get("listed_exposures") != len(expected_exposures):
        raise RuntimeError("Reclassification listed exposure count is inconsistent")
    if candidates.get("included_source_effects") != len(current_records):
        raise RuntimeError("Reclassification source-effect count is inconsistent")
    if candidates.get("candidate_pmids") != len(expected_pmids):
        raise RuntimeError("Reclassification candidate PMID count is inconsistent")
    expected_context_count = sum(len(contexts) for contexts in expected_roles.values())
    if candidates.get("candidate_contexts") != expected_context_count:
        raise RuntimeError("Reclassification candidate context count is inconsistent")


def require_current_reclassification_apply(output_dir: Path) -> dict[str, Any]:
    """Validate every durable input before any reclassification mutation."""
    candidates = load_json(output_dir / "candidates.json", {})
    final_packet = load_json(output_dir / "final_screening.json", {})
    lineage = _validate_current_chatgpt_lineage(
        output_dir, candidates, final_packet
    )
    _validate_current_reclassification_scope(candidates)
    return lineage


def _validate_current_revision_search_scope(
    candidates: dict[str, Any],
    *,
    exact_terms: dict[str, list[str]] | None = None,
) -> set[tuple[str, str]]:
    """Return searched contexts after validating an exact vocabulary generation."""
    if candidates.get("run_mode") == "included_reclassification":
        raise RuntimeError("Included-only reclassification is not an NCBI revision search")
    if candidates.get("revision_aware") is not True:
        raise RuntimeError("Authoritative apply requires revision_aware candidates")
    if candidates.get("publication_date_start") is not None:
        raise RuntimeError("Revision-aware apply requires an all-history candidate packet")
    if candidates.get("publication_date_end") != str(
        revision_manifest().get("revision_date") or ""
    ):
        raise RuntimeError("Revision-aware all-history cutoff is stale")
    if candidates.get("rescreen_saved_contexts") is not True:
        raise RuntimeError("Revision-aware apply may not omit saved contexts")
    if candidates.get("saved_contexts_omitted") != 0:
        raise RuntimeError("Revision-aware discovery reported omitted saved contexts")
    if candidates.get("discovery_complete") is not True:
        raise RuntimeError("Revision-aware NCBI discovery is not marked complete")
    selected = candidates.get("selected_exposures")
    if selected is not None and not isinstance(selected, list):
        raise RuntimeError("Revision-aware selected_exposures must be null or an array")
    if exact_terms is None:
        try:
            terms = selected_exposure_terms(
                selected,
                catalog=str(candidates.get("catalog") or "combined"),
                revision_aware=True,
            )
        except ValueError as exc:
            raise RuntimeError(f"Revision-aware exposure scope is stale: {exc}") from exc
    else:
        terms = {
            str(exposure): [str(term) for term in values]
            for exposure, values in exact_terms.items()
        }
        if selected is not None and selected != list(terms):
            raise RuntimeError(
                "Revision-aware selected exposures do not match the supplied exact vocabulary"
            )
    expected_exposures = list(terms)
    expected_manifest = [
        {"exposure": exposure, "cancer": cancer, "outcome": "Incidence"}
        for exposure in expected_exposures
        for cancer in DISEASE_QUERIES
    ]
    if candidates.get("searched_exposures") != expected_exposures:
        raise RuntimeError("Revision-aware searched exposure scope is stale")
    if candidates.get("searched_contexts") != expected_manifest:
        raise RuntimeError("Revision-aware searched exposure/disease scope is stale")
    if candidates.get("vocabulary_digest") != exposure_vocabulary_digest(terms):
        raise RuntimeError("Revision-aware search vocabulary changed after discovery")
    if candidates.get("listed_exposures") != len(expected_exposures):
        raise RuntimeError("Revision-aware listed exposure count is inconsistent")
    requests = candidates.get("ncbi_requests") or {}
    allowed = {
        (item["exposure"], item["cancer"])
        for item in expected_manifest
    }
    completion = candidates.get("search_completion")
    if not isinstance(completion, list) or len(completion) != len(allowed):
        raise RuntimeError("Revision-aware ESearch completion audit is incomplete")
    completion_by_context: dict[tuple[str, str], dict[str, Any]] = {}
    audited_requests = 0
    expected_interval_start = str(
        candidates.get("publication_date_start") or date.min.isoformat()
    )
    expected_interval_end = str(candidates.get("publication_date_end") or "")
    for audit in completion:
        if not isinstance(audit, dict):
            raise RuntimeError("Revision-aware ESearch audit entries must be objects")
        try:
            audit = _normalise_esearch_overlap_audit(audit)
        except ValueError as exc:
            raise RuntimeError(
                "Revision-aware ESearch overlap audit is invalid"
            ) from exc
        key = (str(audit.get("exposure") or ""), str(audit.get("cancer") or ""))
        if key not in allowed or key in completion_by_context:
            raise RuntimeError("Revision-aware ESearch audit scope is duplicated or stale")
        exposure, cancer = key
        expected_query = build_query(terms[exposure], DISEASE_QUERIES[cancer])
        if audit.get("query_sha256") != hashlib.sha256(
            expected_query.encode("utf-8")
        ).hexdigest():
            raise RuntimeError("Revision-aware ESearch query audit is stale")
        reported = audit.get("reported_count")
        returned = audit.get("returned_unique_pmids")
        request_count = audit.get("request_count")
        if (
            audit.get("complete") is not True
            or isinstance(reported, bool)
            or not isinstance(reported, int)
            or reported < 0
            or returned != reported
            or isinstance(request_count, bool)
            or not isinstance(request_count, int)
            or request_count < 1
        ):
            raise RuntimeError("Revision-aware ESearch Count/unique audit is invalid")
        leaves = audit.get("leaf_intervals")
        if not isinstance(leaves, list) or not leaves:
            raise RuntimeError("Revision-aware ESearch leaf audit is missing")
        ordered_leaves = sorted(
            leaves, key=lambda item: str(item.get("publication_date_start") or "")
        )
        next_start = date.fromisoformat(expected_interval_start)
        leaf_total = 0
        for leaf in ordered_leaves:
            if not isinstance(leaf, dict):
                raise RuntimeError("Revision-aware ESearch leaf audit is invalid")
            leaf_start = date.fromisoformat(str(leaf.get("publication_date_start") or ""))
            leaf_end = date.fromisoformat(str(leaf.get("publication_date_end") or ""))
            leaf_count = leaf.get("reported_count")
            if (
                leaf_start != next_start
                or leaf_end < leaf_start
                or leaf.get("complete") is not True
                or isinstance(leaf_count, bool)
                or not isinstance(leaf_count, int)
                or not 0 <= leaf_count <= 10000
                or leaf.get("returned_unique_pmids") != leaf_count
            ):
                raise RuntimeError("Revision-aware ESearch leaf coverage/count is invalid")
            next_start = leaf_end + timedelta(days=1)
            leaf_total += leaf_count
        if (
            ordered_leaves[-1].get("publication_date_end") != expected_interval_end
            or leaf_total != audit.get("leaf_reported_count_sum")
            or leaf_total - int(audit.get("overlap_pmids_deduplicated") or 0)
            != reported
            or request_count
            < len(ordered_leaves) + len(audit.get("split_intervals") or [])
        ):
            raise RuntimeError("Revision-aware ESearch leaf totals or coverage are invalid")
        audited_requests += request_count
        completion_by_context[key] = audit
    if set(completion_by_context) != allowed:
        raise RuntimeError("Revision-aware ESearch audit does not cover every search")
    if requests.get("esearch") != audited_requests or requests.get("total") != (
        audited_requests + int(requests.get("efetch") or 0)
    ):
        raise RuntimeError("Revision-aware NCBI request accounting is incomplete")
    articles = candidates.get("articles")
    if not isinstance(articles, list):
        raise RuntimeError("Revision-aware candidate articles must be an array")
    pmids = [str(article.get("pmid") or "") for article in articles]
    if any(not pmid for pmid in pmids) or len(pmids) != len(set(pmids)):
        raise RuntimeError("Revision-aware candidate PMIDs are empty or duplicated")
    article_count = 0
    for article in articles:
        seen_article_contexts: set[tuple[str, str]] = set()
        for context in article.get("candidate_contexts", []):
            key = (str(context.get("exposure") or ""), str(context.get("cancer") or ""))
            if key not in allowed:
                raise RuntimeError(
                    f"Revision candidate includes an unsearched context: {key!r}"
                )
            if key in seen_article_contexts:
                raise RuntimeError(
                    f"Revision candidate duplicates a context for PMID {article.get('pmid')}"
                )
            seen_article_contexts.add(key)
            article_count += 1
    if candidates.get("candidate_contexts") != article_count:
        raise RuntimeError("Revision-aware candidate context count is inconsistent")
    if candidates.get("candidate_pmids") != len(articles):
        raise RuntimeError("Revision-aware candidate PMID count is inconsistent")
    return allowed


def require_current_revision_apply(output_dir: Path) -> set[tuple[str, str]]:
    """Validate exact current screening lineage and all-history search scope."""
    candidates = load_json(output_dir / "candidates.json", {})
    final_packet = load_json(output_dir / "final_screening.json", {})
    _validate_current_chatgpt_lineage(output_dir, candidates, final_packet)
    return _validate_current_revision_search_scope(candidates)


def _numeric_study_frame(studies: list[dict[str, Any]]):
    import pandas as pd

    frame = pd.DataFrame(studies)
    for column in (
        "Effect Size",
        "Lower CI",
        "Upper CI",
        "SE",
        "Cases",
        "Sample Size",
        "Estimated Cases",
    ):
        if column in frame:
            frame[column] = pd.to_numeric(
                frame[column]
                .astype(str)
                .str.replace(",", "", regex=False)
                .str.strip(),
                errors="coerce",
            )
    return frame


def _filter_curated_saved_studies(
    studies: list[dict[str, Any]], cancer: str, exposure: str
) -> list[dict[str, Any]]:
    """Replay exact row-level curator decisions before any cache write."""
    return [
        row for row in studies
        if not meta_analysis.is_curated_meta_analysis_exclusion(
            row.get("PMID"),
            cancer,
            exposure,
            "Incidence",
            direct_disease=row.get("Direct Disease"),
            direct_exposure=row.get("Direct Exposure"),
            sample_size=row.get("Sample Size"),
            effect_type=row.get("Effect Type"),
            effect_size=row.get("Effect Size"),
        )
    ]


def _curator_adjusted_screening_stats(
    existing: dict[str, Any] | None,
    studies: list[dict[str, Any]],
    fallback: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Keep saved screening counts aligned with row-scoped curation."""
    stats = dict(existing or fallback or {})
    stats["extracted"] = len(studies)
    if "pooling_records" in stats:
        frame = _numeric_study_frame(studies)
        stats["pooling_records"] = len(
            meta_analysis.poolable_meta_analysis_rows(frame)
        )
    return stats


def _default_screening_stats(final_packet: dict[str, Any], extracted: int) -> dict[str, Any]:
    return {
        "total_fetched": len(final_packet.get("results", [])),
        "after_prefilter": len(final_packet.get("results", [])),
        "llm_screened_in": sum(
            item.get("final_status")
            in {"INCLUDE_META", "ELIGIBLE_NOT_POOLABLE", "ELIGIBLE_SUBTYPE_REVIEW"}
            for item in final_packet.get("results", [])
        ),
        "llm_screened_out": sum(
            item.get("final_status") == "EXCLUDE"
            for item in final_packet.get("results", [])
        ),
        "extracted": extracted,
        "canonical_track": "chatgpt",
    }


def _empty_cache_result(
    final_packet: dict[str, Any],
    source_cache: dict[str, Any],
) -> dict[str, Any]:
    stats = dict(
        source_cache.get("screening_stats")
        or _default_screening_stats(final_packet, 0)
    )
    stats["extracted"] = 0
    if "pooling_records" in stats:
        stats["pooling_records"] = 0
    stats["canonical_track"] = "chatgpt"
    return {
        "studies": [],
        "summary_html": (
            "<p>No studies remain after the authoritative all-history revision "
            "search and Luna-R1/Sol-R2/conditional-Luna-R3 screening.</p>"
        ),
        "headline": None,
        "screening_stats": stats,
        "plot_url": None,
        "funnel_plot_url": None,
        "baujat_plot_url": None,
    }


def _transactional_json_writes(
    writes: list[tuple[Path, dict[str, Any], int, bool]],
) -> None:
    """Atomically write a prepared set and restore exact bytes on any failure."""
    originals: dict[Path, bytes | None] = {
        path: path.read_bytes() if path.exists() else None
        for path, _payload, _indent, _ascii in writes
    }
    written: list[Path] = []
    try:
        for path, payload, indent, ensure_ascii in writes:
            # Register before the call so even a failure after atomic replace
            # but before return restores the prior bytes.
            written.append(path)
            save_json(
                path,
                json_compatible(payload),
                indent=indent,
                ensure_ascii=ensure_ascii,
            )
    except Exception:
        for path in reversed(written):
            original = originals[path]
            if original is None:
                path.unlink(missing_ok=True)
                continue
            rollback = path.with_suffix(path.suffix + ".rollback.tmp")
            rollback.parent.mkdir(parents=True, exist_ok=True)
            rollback.write_bytes(original)
            rollback.replace(path)
        raise


def _authoritative_removal_record(
    study: dict[str, Any],
    exposure: str,
    cancer: str,
    cache_path: Path,
    new_rows: list[dict[str, Any]],
    final_by_context: dict[str, dict[str, Any]],
    parent_deduplications: dict[tuple[str, str, str], dict[str, Any]],
) -> dict[str, Any] | None:
    old_effect_id = str(study.get("Effect ID") or "")
    if old_effect_id and any(
        str(row.get("Effect ID") or "") == old_effect_id for row in new_rows
    ):
        return None
    pmid = str(study.get("PMID") or "")
    direct = str(study.get("Direct Exposure") or exposure)
    direct_disease = str(study.get("Direct Disease") or cancer)
    replacement = next(
        (
            row
            for row in new_rows
            if str(row.get("PMID") or "") == pmid
            and str(row.get("Direct Exposure") or exposure).casefold()
            == direct.casefold()
        ),
        None,
    )
    cid = dual_screening.context_id(pmid, direct, direct_disease)
    screened = final_by_context.get(cid)
    deduped = parent_deduplications.get((pmid, exposure, cancer))
    if replacement is not None:
        status = "REPLACED_INCLUDED"
        code = None
        reason = (
            "The prior saved effect row was replaced by the newly screened-in "
            "all-history extraction for the same PMID and direct exposure."
        )
    elif screened is not None:
        status = str(screened.get("final_status") or "NOT_INCLUDED")
        code = screened.get("exclusion_code")
        reason = str(
            screened.get("reason")
            or "The current all-history screening did not retain this saved record."
        )
    elif deduped is not None:
        status = "PARENT_CONTEXT_DEDUPLICATED"
        code = "REVISION-PARENT-DEDUPLICATED"
        reason = str(deduped.get("reason") or "The parent context was deduplicated.")
    else:
        status = "NOT_INCLUDED_AFTER_CURRENT_SEARCH"
        code = "REVISION-NOT-INCLUDED"
        reason = (
            "The PMID/effect was not retained by the current all-history search "
            "and exact Luna-Sol-conditional-Luna screening lineage."
        )
    try:
        cache_label = str(cache_path.relative_to(REPO_ROOT))
    except ValueError:
        cache_label = str(cache_path)
    return {
        "pmid": pmid,
        "cached_exposure": exposure,
        "direct_exposure": direct,
        "direct_disease": direct_disease,
        "cancer": cancer,
        "effect_id": old_effect_id or None,
        "cache": cache_label,
        "status": status,
        "exclusion_code": code,
        "reason": reason,
    }


def _apply_revision_authoritative(
    output_dir: Path,
    candidates: dict[str, Any],
    final_packet: dict[str, Any],
    included: list[dict[str, Any]],
    grouped: dict[tuple[str, str], list[dict[str, Any]]],
    subtype_review: list[dict[str, Any]],
    searched_contexts: set[tuple[str, str]],
) -> dict[str, Any]:
    """Precompute and transactionally apply an all-history revision run.

    Directly searched exposure/disease caches are authoritative replacements.
    Inherited parents outside the revision search remain merge-only so newly
    screened child evidence cannot erase older, unchanged direct-parent evidence.
    """
    import pandas as pd

    screening_models = dict(final_packet["screening_models"])
    screening_input_digests = dict(final_packet["screening_input_digests"])
    final_by_context = {
        str(item.get("context_id") or ""): item
        for item in final_packet.get("results", [])
    }
    parent_deduplications = {
        (
            str(item.get("pmid") or ""),
            str(item.get("exposure") or ""),
            str(item.get("cancer") or ""),
        ): item
        for item in candidates.get("redundant_parent_contexts", [])
    }
    keys = set(grouped)
    for key in searched_contexts:
        if any(path.exists() for path in _canonical_cache_paths(*key)):
            keys.add(key)

    prepared_cache_writes: list[tuple[Path, dict[str, Any], int, bool]] = []
    changes: list[dict[str, Any]] = []
    all_removed: list[dict[str, Any]] = []
    window_start = final_packet.get("publication_date_start")
    window_end = final_packet.get("publication_date_end")

    for exposure, cancer in sorted(keys, key=lambda item: (item[0].casefold(), item[1].casefold())):
        items = grouped.get((exposure, cancer), [])
        cache_paths = _canonical_cache_paths(exposure, cancer)
        existing_path = next((path for path in cache_paths if path.exists()), None)
        source_cache = (
            _load_required_json_object(existing_path, "Saved cache")
            if existing_path
            else {}
        )
        authoritative = (exposure, cancer) in searched_contexts
        appended: list[str] = []
        refreshed: list[str] = []
        affected_revised_children: set[str] = set()
        replacement_children_by_pmid: dict[str, set[str]] = defaultdict(set)
        for item in items:
            if not item.get("hierarchy_inherited"):
                continue
            replacement_children_by_pmid[
                str(item.get("pmid") or "")
            ].add(str(item.get("direct_exposure") or ""))
        if authoritative:
            by_effect: dict[str, dict[str, Any]] = {}
            for item in items:
                row = study_row(item)
                by_effect[str(row["Effect ID"])] = row
            studies = list(by_effect.values())
        else:
            affected_revised_children = {
                child.casefold()
                for child, child_cancer in searched_contexts
                if child_cancer == cancer and exposure in inherited_exposures(child)
            }
            # Preserve the union of unchanged parent rows from all/core, while
            # replacing only inherited rows whose direct child was in this
            # revision search. This is what protects unchanged Vitamin K direct
            # evidence when K1/K2/K3 are refreshed.
            existing_union: dict[str, dict[str, Any]] = {}
            for path in cache_paths:
                cached_variant = (
                    _load_required_json_object(path, "Saved cache")
                    if path.exists()
                    else {}
                )
                for study in cached_variant.get("studies", []):
                    key = str(study.get("Effect ID") or _canonical_digest(study))
                    existing_union[key] = study
            studies = []
            for study in existing_union.values():
                direct = str(study.get("Direct Exposure") or exposure)
                pmid = str(study.get("PMID") or "")
                if direct.casefold() in affected_revised_children:
                    continue
                if (
                    direct.casefold() == exposure.casefold()
                    and replacement_children_by_pmid.get(pmid)
                ):
                    # The candidate builder uses PMID-level parent/child
                    # deduplication. Apply the same rule to an unchanged parent
                    # cache so a freshly screened child replaces, rather than
                    # duplicates, its old parent-direct row.
                    continue
                studies.append(study)
            index_by_effect = {
                str(study.get("Effect ID") or f"legacy:{study.get('PMID')}"): index
                for index, study in enumerate(studies)
            }
            legacy_direct_by_pmid = {
                str(study.get("PMID")): index
                for index, study in enumerate(studies)
                if not study.get("Effect ID")
            }
            for item in items:
                row = study_row(item)
                effect_id = str(row["Effect ID"])
                pmid = str(item.get("pmid") or "")
                if (
                    effect_id not in index_by_effect
                    and not item.get("hierarchy_inherited")
                    and not item.get("disease_hierarchy_inherited")
                    and pmid in legacy_direct_by_pmid
                ):
                    index = legacy_direct_by_pmid.pop(pmid)
                    studies[index] = row
                    index_by_effect[effect_id] = index
                    refreshed.append(pmid)
                elif effect_id in index_by_effect:
                    index = index_by_effect[effect_id]
                    if studies[index] != row:
                        studies[index] = row
                        refreshed.append(pmid)
                else:
                    studies.append(row)
                    index_by_effect[effect_id] = len(studies) - 1
                    appended.append(pmid)

        studies = _filter_curated_saved_studies(studies, cancer, exposure)
        screening_stats = _curator_adjusted_screening_stats(
            source_cache.get("screening_stats"),
            studies,
            _default_screening_stats(final_packet, len(studies)),
        )
        if studies:
            frame = _numeric_study_frame(studies)
            if not meta_analysis.poolable_meta_analysis_rows(frame).empty:
                result = meta_analysis.perform_meta_analysis(
                    frame,
                    cancer,
                    exposure,
                    outcome="Incidence",
                    exclude_meta=True,
                    df_all=frame,
                    screening_stats=screening_stats,
                )
            else:
                result = {
                    "success": True,
                    "summary_html": (
                        "<p>Screened child-exposure or child-disease evidence is "
                        "listed for this parent category but is not pooled in the parent "
                        "meta-analysis.</p>"
                    ),
                    "headline": None,
                    "screening_stats": screening_stats,
                    "plot_url": None,
                    "funnel_plot_url": None,
                    "baujat_plot_url": None,
                }
            if not result.get("success"):
                raise RuntimeError(
                    f"Meta-analysis rebuild failed for {exposure}/{cancer}: {result}"
                )
            result["screening_stats"] = _curator_adjusted_screening_stats(
                {**screening_stats, **(result.get("screening_stats") or {})},
                studies,
            )
            result_fields = {
                # Persist the already-filtered source rows verbatim. The
                # analysis response may add display-only defaults or normalize
                # scalar types and must not rewrite unrelated evidence fields.
                "studies": studies,
                **{
                    key: result.get(key)
                    for key in (
                        "summary_html",
                        "headline",
                        "screening_stats",
                        "plot_url",
                        "funnel_plot_url",
                        "baujat_plot_url",
                    )
                },
            }
        else:
            result_fields = _empty_cache_result(final_packet, source_cache)

        paths_to_write = cache_paths if items else [path for path in cache_paths if path.exists()]
        context_removed: list[dict[str, Any]] = []
        for path in paths_to_write:
            path_cache = (
                _load_required_json_object(path, "Saved cache")
                if path.exists()
                else dict(source_cache)
            )
            removed = []
            if authoritative or affected_revised_children:
                for old_study in path_cache.get("studies", []):
                    old_direct = str(
                        old_study.get("Direct Exposure") or exposure
                    )
                    old_pmid = str(old_study.get("PMID") or "")
                    replaced_parent_direct = (
                        not authoritative
                        and old_direct.casefold() == exposure.casefold()
                        and bool(replacement_children_by_pmid.get(old_pmid))
                    )
                    if (
                        not authoritative
                        and old_direct.casefold()
                        not in affected_revised_children
                        and not replaced_parent_direct
                    ):
                        continue
                    record = _authoritative_removal_record(
                        old_study,
                        exposure,
                        cancer,
                        path,
                        studies,
                        final_by_context,
                        parent_deduplications,
                    )
                    if record is not None:
                        if replaced_parent_direct:
                            record.update(
                                {
                                    "status": "PARENT_DIRECT_REPLACED_BY_CHILD",
                                    "exclusion_code": (
                                        "REVISION-PARENT-CHILD-DEDUPLICATED"
                                    ),
                                    "replacement_direct_exposures": sorted(
                                        replacement_children_by_pmid[old_pmid],
                                        key=str.casefold,
                                    ),
                                    "reason": (
                                        "Replaced a redundant parent-direct row "
                                        "for the same PMID with its freshly "
                                        "screened, more-specific child evidence."
                                    ),
                                }
                            )
                        removed.append(record)
                updates = list(path_cache.get("revision_updates") or [])
                updates.append(
                    {
                        "publication_date_start": window_start,
                        "publication_date_end": window_end,
                        "mode": (
                            "all_history_authoritative"
                            if authoritative
                            else "revised_child_rollup_scoped_replace"
                        ),
                        "vocabulary_digest": candidates.get("vocabulary_digest"),
                        "affected_revised_children": sorted(
                            affected_revised_children, key=str.casefold
                        ),
                        "removed_records": removed,
                        "studies_after": len(studies),
                    }
                )
                path_cache["revision_updates"] = updates
            path_cache.update(result_fields)
            path_cache.update(
                {
                    "exposure": exposure,
                    "cancer": cancer,
                    "disease": cancer,
                    "outcome": "Incidence",
                    "canonical_track": "chatgpt",
                    "screening_models": screening_models,
                    "screening_input_digests": screening_input_digests,
                    "screening_protocol_version": final_packet["protocol_version"],
                    "disease_hierarchy_sha256": disease_hierarchy_digest(),
                    "last_run": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                }
            )
            prepared_cache_writes.append((path, path_cache, 4, True))
            context_removed.extend(removed)
        all_removed.extend(context_removed)
        changes.append(
            {
                "exposure": exposure,
                "cancer": cancer,
                "status": (
                    "authoritatively_replaced"
                    if authoritative
                    else "revised_child_rollup_scoped_replaced"
                ),
                "added_pmids": sorted({str(item.get("pmid") or "") for item in items}),
                "refreshed_pmids": sorted(set(refreshed)),
                "removed_pmids": sorted(
                    {record["pmid"] for record in context_removed if record.get("pmid")}
                ),
                "removed_records": context_removed,
                "studies_after": len(studies),
                "headline": result_fields.get("headline"),
            }
        )

    removal_packet = {
        "schema_version": 1,
        "created_at": datetime.now().astimezone().isoformat(),
        "mode": "all_history_authoritative",
        "records": all_removed,
    }
    subtype_packet = {
        "created_at": datetime.now().astimezone().isoformat(),
        "reason": (
            "Related Tomato and Pepper (Capsicum) evidence was retained but not "
            "automatically pooled across food, dietary-component, biomarker, and "
            "supplement subtypes."
        ),
        "records": subtype_review,
    }
    packet = {
        "created_at": datetime.now().astimezone().isoformat(),
        "mode": "all_history_authoritative",
        "searched_contexts": len(searched_contexts),
        "included_contexts": len(included),
        "removed_records": len(all_removed),
        "changes": changes,
    }
    writes = [
        *prepared_cache_writes,
        (output_dir / "revision_removed_records.json", removal_packet, 2, False),
        (output_dir / "exposure_subtype_review.json", subtype_packet, 2, False),
        (output_dir / "applied_changes.json", packet, 2, False),
    ]
    _transactional_json_writes(writes)
    print(json.dumps(packet, indent=2, default=str))
    return packet


def apply_to_saved_results(output_dir: Path) -> dict[str, Any]:
    """Publish canonical evidence, including Fair rows for display only."""
    from scripts.evidence_display import is_displayable, is_eligible_fair, exclude_fair_from_pooling
    import pandas as pd

    candidates = load_json(output_dir / "candidates.json", {})
    searched_revision_contexts: set[tuple[str, str]] | None = None
    if (
        candidates.get("revision_aware") is True
        and candidates.get("run_mode") != "included_reclassification"
    ):
        # Exact lineage and current all-history search scope are checked before
        # even audit artifacts are written.
        searched_revision_contexts = require_current_revision_apply(output_dir)
        final_packet = load_json(output_dir / "final_screening.json", {})
    else:
        # Ordinary monthly and included-reclassification applies must prove the
        # same exact conditional-R3 lineage before any mutation.
        if candidates.get("run_mode") != "included_reclassification":
            validate_current_discovery_scope(candidates)
        _validate_current_chatgpt_lineage(
            output_dir,
            candidates,
        )
        final_packet = load_json(output_dir / "final_screening.json", {})
    if final_packet.get("canonical_track") != "chatgpt":
        raise RuntimeError("Saved-result mutation requires the canonical ChatGPT packet")
    articles_by_pmid = {
        str(article.get("pmid") or ""): article
        for article in candidates.get("articles", [])
    }
    protocol_guarded = []
    for item in final_packet.get("results", []):
        if item.get("full_text_status") == "INCLUDE_META":
            source = articles_by_pmid.get(str(item.get("pmid") or ""), item)
            protocol_block = dual_screening.protocol_exclusion(source)
            if protocol_block:
                code, reason = protocol_block
                protocol_guarded.append((str(item.get("pmid") or "unknown"), code, reason))
    if protocol_guarded:
        detail = "; ".join(
            f"PMID {pmid} ({code}: {reason})"
            for pmid, code, reason in protocol_guarded
        )
        raise RuntimeError(
            "Canonical screening invariant failed; rerun --stage finalize before apply. "
            + detail
        )

    stale_subtypes = [
        str(item.get("pmid") or "unknown")
        for item in final_packet.get("results", [])
        if item.get("full_text_status") == "INCLUDE_META"
        and dual_screening.apply_whole_food_subtype_disposition(item).get("final_status")
        != item.get("final_status")
    ]
    if stale_subtypes:
        raise RuntimeError(
            "Canonical subtype invariant failed; rerun --stage finalize before apply. "
            f"Affected PMIDs: {', '.join(stale_subtypes)}"
        )
    subtype_review = [
        item
        for item in final_packet.get("results", [])
        if item.get("final_status") == "ELIGIBLE_SUBTYPE_REVIEW"
    ]
    included = [
        item for item in final_packet.get("results", [])
        if is_displayable(item)
        and item.get("track") == "chatgpt"
        # Signature-qualified curator rules intentionally do not match here:
        # a screening context can contain other legitimate estimates from the
        # same PMID. perform_meta_analysis applies those rules after extraction,
        # when N, effect type, and effect size are available on each row.
        and not meta_analysis.is_curated_meta_analysis_exclusion(
            item.get("pmid"), item.get("cancer"), item.get("exposure"), "Incidence"
        )
    ]
    screening_models = final_packet.get("screening_models")
    screening_input_digests = final_packet.get("screening_input_digests")
    default_screening_stats = _default_screening_stats(final_packet, 0)
    expected_stages = {"first", "second", "full_text"}
    if included and (
        not isinstance(screening_models, dict)
        or set(screening_models) != expected_stages
        or not all(isinstance(value, str) and value for value in screening_models.values())
        or not isinstance(screening_input_digests, dict)
        or set(screening_input_digests) != expected_stages
        or not all(
            isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value)
            for value in screening_input_digests.values()
        )
        or final_packet.get("protocol_version")
        != dual_screening.SCREENING_PROTOCOL_VERSION
    ):
        raise RuntimeError(
            "Canonical screening lineage metadata is missing or stale; rerun --stage finalize before apply."
        )
    # Monthly review holds affect application only; raw screening lineage stays intact.
    from automation.monthly_pipeline import filter_application_records
    included = filter_application_records(included, output_dir)

    changes = []
    grouped: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for item in included:
        for projection in evidence_hierarchy_projections(item):
            grouped[(projection["exposure"], projection["cancer"])].append(
                projection
            )

    if searched_revision_contexts is not None:
        return _apply_revision_authoritative(
            output_dir,
            candidates,
            final_packet,
            included,
            grouped,
            subtype_review,
            searched_revision_contexts,
        )

    # Ordinary history/monthly apply no longer needs candidate abstracts or
    # excluded final rows once the canonical included projections are grouped.
    # Retaining both giant source packets throughout thousands of cache rebuilds
    # needlessly multiplies the working set.
    del candidates, articles_by_pmid, included
    final_packet["results"] = []

    save_json(
        output_dir / "exposure_subtype_review.json",
        {
            "created_at": datetime.now().astimezone().isoformat(),
            "reason": (
                "Related Tomato and Pepper (Capsicum) evidence was retained but not automatically pooled "
                "across food, dietary-component, biomarker, and supplement subtypes."
            ),
            "records": subtype_review,
        },
    )
    del subtype_review

    for (exposure, cancer), items in grouped.items():
        safe_exposure = re.sub(r"[^a-zA-Z0-9]+", "_", exposure.lower()).strip("_")
        safe_cancer = re.sub(r"[^a-zA-Z0-9]+", "_", cancer.lower()).strip("_")
        cache_paths = [
            CACHE_DIR / safe_exposure / f"{safe_cancer}_incidence_true_{suffix}.json"
            for suffix in ("all", "core")
        ]
        existing_path = next((path for path in cache_paths if path.exists()), None)
        # A clean MetaHeart repository intentionally starts with no inherited
        # caches. The first accepted cardiovascular record must therefore bootstrap
        # both canonical cache variants instead of requiring a legacy seed.
        source_cache = load_json(existing_path, {}) if existing_path else {}
        studies = list(source_cache.get("studies", []))
        window_start = final_packet.get("publication_date_start")
        window_end = final_packet.get("publication_date_end")
        recorded_added = {
            str(pmid)
            for update in source_cache.get("monthly_updates", [])
            if update.get("publication_date_start") == window_start
            and update.get("publication_date_end") == window_end
            for pmid in update.get("added_pmids", [])
        }
        index_by_effect = {
            str(study.get("Effect ID") or f"legacy:{study.get('PMID')}"): index
            for index, study in enumerate(studies)
        }
        legacy_direct_by_pmid = {
            str(study.get("PMID")): index
            for index, study in enumerate(studies)
            if not study.get("Effect ID")
        }
        appended = []
        refreshed = []
        for item in items:
            new_row = study_row(item)
            effect_id = str(new_row["Effect ID"])
            pmid = str(item.get("pmid"))
            if (
                effect_id not in index_by_effect
                and not item.get("hierarchy_inherited")
                and not item.get("disease_hierarchy_inherited")
                and pmid in legacy_direct_by_pmid
            ):
                # Migrate one legacy direct row in place. Inherited child rows
                # remain separate estimates and never overwrite a parent row.
                index = legacy_direct_by_pmid.pop(pmid)
                studies[index] = new_row
                index_by_effect[effect_id] = index
                refreshed.append(pmid)
                continue
            if effect_id in index_by_effect:
                index = index_by_effect[effect_id]
                if studies[index] != new_row:
                    studies[index] = new_row
                    refreshed.append(pmid)
                continue
            studies.append(new_row)
            index_by_effect[effect_id] = len(studies) - 1
            appended.append(pmid)
        unfiltered_count = len(studies)
        studies = _filter_curated_saved_studies(studies, cancer, exposure)
        curator_rows_removed = unfiltered_count - len(studies)
        if not appended and not refreshed and not curator_rows_removed:
            # Consolidate duplicate audit entries from an interrupted/replayed
            # run without recomputing an unchanged meta-analysis.  The first
            # existing path is the authoritative recovery source: a hard stop
            # may have replaced ``all`` while leaving an older ``core`` file.
            recovery_writes = []
            for path in cache_paths:
                cache = load_json(path, dict(source_cache))
                for key in (
                    "studies",
                    "summary_html",
                    "headline",
                    "screening_stats",
                    "plot_url",
                    "funnel_plot_url",
                    "baujat_plot_url",
                ):
                    cache[key] = studies if key == "studies" else source_cache.get(key)
                if "last_run" in source_cache:
                    cache["last_run"] = source_cache["last_run"]
                cache["exposure"] = exposure
                cache["cancer"] = cancer
                cache["disease"] = cancer
                cache["outcome"] = "Incidence"
                cache["canonical_track"] = "chatgpt"
                cache["screening_models"] = dict(screening_models)
                cache["screening_input_digests"] = dict(screening_input_digests)
                cache["screening_protocol_version"] = final_packet["protocol_version"]
                cache["disease_hierarchy_sha256"] = disease_hierarchy_digest()
                other_updates = [
                    update for update in cache.get("monthly_updates", [])
                    if not (
                        update.get("publication_date_start") == window_start
                        and update.get("publication_date_end") == window_end
                    )
                ]
                if recorded_added:
                    other_updates.append(
                        {
                            "publication_date_start": window_start,
                            "publication_date_end": window_end,
                            "added_pmids": sorted(recorded_added),
                        }
                    )
                cache["monthly_updates"] = other_updates
                recovery_writes.append((path, cache, 4, True))
            _transactional_json_writes(recovery_writes)
            changes.append(
                {
                    "exposure": exposure,
                    "cancer": cancer,
                    "status": "previously_applied" if recorded_added else "already_present",
                    "added_pmids": sorted(recorded_added),
                }
            )
            continue

        frame = pd.DataFrame(studies)
        for column in ("Effect Size", "Lower CI", "Upper CI", "SE", "Cases", "Sample Size", "Estimated Cases"):
            if column in frame:
                frame[column] = pd.to_numeric(
                    frame[column].astype(str).str.replace(",", "", regex=False).str.strip(), errors="coerce"
                )
        screening_stats = _curator_adjusted_screening_stats(
            source_cache.get("screening_stats"),
            studies,
            {**default_screening_stats, "extracted": len(studies)},
        )
        if not meta_analysis.poolable_meta_analysis_rows(frame).empty:
            result = meta_analysis.perform_meta_analysis(
                frame,
                cancer,
                exposure,
                outcome="Incidence",
                exclude_meta=True,
                df_all=frame,
                screening_stats=screening_stats,
            )
        else:
            result = {
                "success": True,
                "studies": json_compatible(studies),
                "summary_html": (
                    "<p>Screened evidence is listed for review and is not pooled. No studies currently "
                    "meet the pooling criteria for this category.</p>"
                ),
                "headline": None,
                "screening_stats": screening_stats,
                "plot_url": None,
                "funnel_plot_url": None,
                "baujat_plot_url": None,
            }
        if not result.get("success"):
            raise RuntimeError(f"Meta-analysis rebuild failed for {exposure}/{cancer}: {result}")
        result["screening_stats"] = _curator_adjusted_screening_stats(
            {**screening_stats, **(result.get("screening_stats") or {})}, studies
        )
        cache_writes = []
        for path in cache_paths:
            cache = load_json(path, dict(source_cache))
            for key in (
                "studies", "summary_html", "headline", "screening_stats",
                "plot_url", "funnel_plot_url", "baujat_plot_url",
            ):
                cache[key] = studies if key == "studies" else result.get(key)
            cache["exposure"] = exposure
            cache["cancer"] = cancer
            cache["disease"] = cancer
            cache["outcome"] = "Incidence"
            cache["canonical_track"] = "chatgpt"
            cache["screening_models"] = dict(screening_models)
            cache["screening_input_digests"] = dict(screening_input_digests)
            cache["screening_protocol_version"] = final_packet["protocol_version"]
            cache["disease_hierarchy_sha256"] = disease_hierarchy_digest()
            cache["last_run"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            all_added = sorted(recorded_added | set(appended))
            updates = [
                update for update in cache.get("monthly_updates", [])
                if not (
                    update.get("publication_date_start") == window_start
                    and update.get("publication_date_end") == window_end
                )
            ]
            updates.append(
                {
                    "publication_date_start": window_start,
                    "publication_date_end": window_end,
                    "added_pmids": all_added,
                }
            )
            cache["monthly_updates"] = updates
            cache_writes.append((path, cache, 4, True))
        _transactional_json_writes(cache_writes)
        changes.append(
            {
                "exposure": exposure,
                "cancer": cancer,
                "status": "updated",
                "added_pmids": sorted(recorded_added | set(appended)),
                "refreshed_pmids": refreshed,
                "studies_after": len(result.get("studies", [])),
                "headline": result.get("headline"),
            }
        )
    packet = {"created_at": datetime.now().astimezone().isoformat(), "changes": changes}
    save_json(output_dir / "applied_changes.json", json_compatible(packet))
    print(json.dumps(packet, indent=2, default=str))
    return packet


def _finite_float(value: Any) -> float | None:
    try:
        number = float(str(value).replace(",", "").strip())
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _close_reported_number(left: Any, right: Any) -> bool:
    first = _finite_float(left)
    second = _finite_float(right)
    if first is None or second is None:
        return False
    return math.isclose(first, second, rel_tol=1e-6, abs_tol=1e-8)


def _comparison_agrees(left: Any, right: Any) -> bool:
    first = _normalised_comparison(left)
    second = _normalised_comparison(right)
    if not first or not second:
        return False
    if first in second or second in first:
        return True
    first_tokens = set(first.split())
    second_tokens = set(second.split())
    return (
        len(first_tokens & second_tokens) / max(1, len(first_tokens | second_tokens))
        >= 0.5
    )


def _same_reported_effect(source_study: dict[str, Any], target_row: dict[str, Any]) -> bool:
    """Require a strong same-estimate match before deleting a source effect."""
    source_type = str(source_study.get("Effect Type") or "").strip().upper()
    target_type = str(target_row.get("Effect Type") or "").strip().upper()
    if not source_type or source_type != target_type:
        return False
    if not all(
        _close_reported_number(source_study.get(source_key), target_row.get(target_key))
        for source_key, target_key in (
            ("Effect Size", "Effect Size"),
            ("Lower CI", "Lower CI"),
            ("Upper CI", "Upper CI"),
        )
    ):
        return False
    source_comparison = source_study.get("comparison_type") or (
        source_study.get("extraction_supporting_text") or {}
    ).get("exposure_definition")
    target_comparison = target_row.get("comparison_type") or (
        target_row.get("extraction_supporting_text") or {}
    ).get("exposure_definition")
    return _comparison_agrees(source_comparison, target_comparison)


def _target_effect_is_persisted(
    target: str,
    cancer: str,
    target_item: dict[str, Any],
) -> bool:
    expected_row = study_row(target_item)
    pmid = str(expected_row.get("PMID") or "")
    for path in _canonical_cache_paths(target, cancer):
        if not path.exists():
            continue
        cached = load_json(path, {})
        for study in cached.get("studies", []):
            direct = str(study.get("Direct Exposure") or target).strip()
            direct_disease = str(study.get("Direct Disease") or cancer).strip()
            if (
                str(study.get("PMID") or "") == pmid
                and direct.casefold() == target.casefold()
                and direct_disease.casefold() == cancer.casefold()
                and _same_reported_effect(expected_row, study)
            ):
                return True
    return False


def _rebuild_reclassified_source_cache(
    path: Path,
    source: str,
    cancer: str,
    retained: list[dict[str, Any]],
    removed_record_ids: list[str],
    final_packet: dict[str, Any],
) -> None:
    """Persist one source-cache removal after its targets are safely present."""
    import pandas as pd

    cache = load_json(path, {})
    retained = _filter_curated_saved_studies(retained, cancer, source)
    cache["studies"] = retained
    cache["exposure"] = source
    cache["cancer"] = cancer
    cache["disease"] = cancer
    cache["outcome"] = "Incidence"
    cache["canonical_track"] = "chatgpt"
    cache["screening_models"] = dict(final_packet.get("screening_models") or {})
    cache["screening_input_digests"] = dict(
        final_packet.get("screening_input_digests") or {}
    )
    cache["screening_protocol_version"] = final_packet.get("protocol_version")
    cache["disease_hierarchy_sha256"] = disease_hierarchy_digest()
    cache["last_run"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    screening_stats = _curator_adjusted_screening_stats(
        cache.get("screening_stats"), retained
    )
    cache["screening_stats"] = screening_stats
    updates = list(cache.get("reclassification_updates") or [])
    updates.append(
        {
            "revision_date": revision_manifest().get("revision_date"),
            "removed_source_record_ids": sorted(removed_record_ids),
            "rule": "target_persisted_before_source_removal",
        }
    )
    cache["reclassification_updates"] = updates

    if retained:
        frame = pd.DataFrame(retained)
        for column in (
            "Effect Size", "Lower CI", "Upper CI", "SE", "Cases",
            "Sample Size", "Estimated Cases",
        ):
            if column in frame:
                frame[column] = pd.to_numeric(
                    frame[column]
                    .astype(str)
                    .str.replace(",", "", regex=False)
                    .str.strip(),
                    errors="coerce",
                )
        result = meta_analysis.perform_meta_analysis(
            frame,
            cancer,
            source,
            outcome="Incidence",
            exclude_meta=True,
            df_all=frame,
            screening_stats=screening_stats,
        )
        if not result.get("success"):
            raise RuntimeError(
                f"Source-cache rebuild failed for {source}/{cancer}: {result}"
            )
        result["screening_stats"] = _curator_adjusted_screening_stats(
            {**screening_stats, **(result.get("screening_stats") or {})}, retained
        )
        for key in (
            "summary_html", "headline", "screening_stats", "plot_url",
            "funnel_plot_url", "baujat_plot_url",
        ):
            cache[key] = result.get(key)
        cache["studies"] = retained
    else:
        cache["summary_html"] = (
            "<p>No directly included studies remain after the audited exposure "
            "reclassification.</p>"
        )
        cache["headline"] = None
        cache["plot_url"] = None
        cache["funnel_plot_url"] = None
        cache["baujat_plot_url"] = None
        stats = dict(cache.get("screening_stats") or {})
        stats["extracted"] = 0
        stats["canonical_track"] = "chatgpt"
        cache["screening_stats"] = stats
    save_json(path, json_compatible(cache), indent=4, ensure_ascii=True)


def apply_reclassification_results(output_dir: Path) -> dict[str, Any]:
    """Apply targets first, then transactionally remove matched source effects."""
    candidates = load_json(output_dir / "candidates.json", {})
    if candidates.get("run_mode") != "included_reclassification":
        raise RuntimeError(
            "Reclassification apply requires an included_reclassification candidate packet"
        )
    final_packet = load_json(output_dir / "final_screening.json", {})
    if final_packet.get("canonical_track") != "chatgpt":
        raise RuntimeError("Reclassification requires canonical ChatGPT final screening")
    # Fail closed before target or source cache mutation. This validates the
    # exact current source union, approved target roles, protocol, models,
    # candidate digest, and every Luna -> Sol -> conditional Luna stage packet.
    require_current_reclassification_apply(output_dir)

    # This mutation is intentionally ordered: accepted target rows (including
    # hierarchy roll-ups) must exist before any direct source row is considered.
    target_apply = apply_to_saved_results(output_dir)
    result_by_context = {
        str(item.get("context_id") or ""): item
        for item in final_packet.get("results", [])
    }
    targets = candidates.get("reclassification_targets") or {}
    source_records = candidates.get("reclassification_source_records") or []
    removal_ids: dict[tuple[str, str], set[str]] = defaultdict(set)
    audit_records: list[dict[str, Any]] = []

    for record in source_records:
        source = str(record.get("source_exposure") or "")
        cancer = str(record.get("cancer") or "")
        pmid = str(record.get("pmid") or "")
        source_study = record.get("source_study") or {}
        source_cid = dual_screening.context_id(pmid, source, cancer)
        source_result = result_by_context.get(source_cid)
        base_audit = {
            "source_record_id": record.get("source_record_id"),
            "pmid": pmid,
            "source_exposure": source,
            "cancer": cancer,
            "source_final_status": (
                source_result.get("final_status") if source_result else "MISSING"
            ),
            "source_exclusion_code": (
                source_result.get("exclusion_code") if source_result else None
            ),
            "source_screen_reason": (
                source_result.get("reason")
                if source_result
                else "The source screening context is missing from the final packet."
            ),
        }
        if source_result and source_result.get("full_text_status") == "INCLUDE_META":
            audit_records.append(
                {
                    **base_audit,
                    "action": "retained_source_reaffirmed",
                    "accepted_targets": [],
                    "reason": (
                        "The exact Luna-R1/Sol-R2/conditional-Luna-R3 pipeline "
                        "reaffirmed the direct "
                        "source exposure classification."
                    ),
                }
            )
            continue

        effect_matched: list[tuple[str, dict[str, Any]]] = []
        for target in targets.get(source, []):
            target_result = result_by_context.get(
                dual_screening.context_id(pmid, target, cancer)
            )
            if not target_result or target_result.get("full_text_status") != "INCLUDE_META":
                continue
            target_row = study_row(target_result)
            if _same_reported_effect(source_study, target_row):
                effect_matched.append((target, target_result))

        if not effect_matched:
            audit_records.append(
                {
                    **base_audit,
                    "action": "retained_for_adjudication",
                    "accepted_targets": [],
                    "reason": (
                        "No accepted target context matched the same PMID, effect, "
                        "95% confidence interval, effect type, and comparison."
                    ),
                }
            )
            continue

        persisted = [
            target
            for target, target_result in effect_matched
            if _target_effect_is_persisted(target, cancer, target_result)
        ]
        if not persisted:
            audit_records.append(
                {
                    **base_audit,
                    "action": "retained_for_adjudication",
                    "accepted_targets": [target for target, _item in effect_matched],
                    "reason": (
                        "A matching target was screened in, but its same-effect cache "
                        "record was not verified, so the source was not removed."
                    ),
                }
            )
            continue

        removal_ids[(source, cancer)].add(str(record.get("source_record_id") or ""))
        audit_records.append(
            {
                **base_audit,
                "action": "moved_to_verified_targets",
                "accepted_targets": persisted,
                "reason": (
                    "The source classification was not retained and the same "
                    "PMID/effect was verified in the listed accepted target cache(s)."
                ),
            }
        )

    cache_changes = []
    for (source, cancer), identifiers in sorted(removal_ids.items()):
        originals: dict[Path, dict[str, Any]] = {}
        pending_cache_changes: list[dict[str, Any]] = []
        try:
            for path in _canonical_cache_paths(source, cancer):
                if not path.exists():
                    continue
                cached = load_json(path, {})
                originals[path] = cached
                retained = []
                removed = []
                for study in cached.get("studies", []):
                    direct = str(study.get("Direct Exposure") or source).strip()
                    record_id = _source_record_id(source, cancer, study)
                    if (
                        direct.casefold() == source.casefold()
                        and record_id in identifiers
                    ):
                        removed.append(record_id)
                    else:
                        retained.append(study)
                if not removed:
                    continue
                _rebuild_reclassified_source_cache(
                    path,
                    source,
                    cancer,
                    retained,
                    removed,
                    final_packet,
                )
                try:
                    cache_label = str(path.relative_to(REPO_ROOT))
                except ValueError:
                    cache_label = str(path)
                pending_cache_changes.append(
                    {
                        "cache": cache_label,
                        "removed_source_record_ids": sorted(removed),
                        "studies_after": len(retained),
                    }
                )
        except Exception:
            # Accepted targets remain safely written, but every source cache in
            # this source/cancer unit is restored so no partial source removal
            # can escape an interrupted multi-file update.
            for written_path, original in originals.items():
                save_json(
                    written_path,
                    json_compatible(original),
                    indent=4,
                    ensure_ascii=True,
                )
            raise
        cache_changes.extend(pending_cache_changes)

    packet = {
        "schema_version": 1,
        "created_at": datetime.now().astimezone().isoformat(),
        "run_mode": "included_reclassification",
        "transaction_rule": "target_persisted_before_source_removal",
        "target_apply": target_apply,
        "records": audit_records,
        "cache_changes": cache_changes,
        "moved_source_effects": sum(
            item.get("action") == "moved_to_verified_targets"
            for item in audit_records
        ),
        "retained_source_effects": sum(
            item.get("action") != "moved_to_verified_targets"
            for item in audit_records
        ),
    }
    save_json(
        output_dir / "reclassification_applied_changes.json",
        json_compatible(packet),
    )
    print(json.dumps(packet, indent=2, default=str))
    return packet


def apply_screened_results(output_dir: Path) -> dict[str, Any]:
    require_candidate_generation_ready(output_dir)
    candidates = load_json(output_dir / "candidates.json", {})
    if candidates.get("run_mode") == "included_reclassification":
        return apply_reclassification_results(output_dir)
    return apply_to_saved_results(output_dir)


def write_run_cost_report(output_dir: Path, report_dir: Path) -> Path:
    """Write per-exposure GPT list-price estimates from actual usage metadata."""
    report_path = report_dir / "cost.txt"
    return cost_accounting.write_all_cost_reports(
        output_dir,
        REPO_ROOT,
        report_path=report_path,
    )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--start-date")
    parser.add_argument("--end-date")
    parser.add_argument("--previous-month", action="store_true")
    parser.add_argument(
        "--all-history-through",
        metavar="YYYY-MM-DD",
        help=(
            "search all indexed publication history through this inclusive end date; "
            "artifacts retain no lower limit while PubMed receives its earliest-date "
            "sentinel solely to make the upper bound effective"
        ),
    )
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument(
        "--catalog",
        choices=("current", "additional", "combined"),
        default="combined",
        help=(
            "choose current, both additional exposure catalogs, or their "
            "collision-checked union (default: all 446 exposures)"
        ),
    )
    parser.add_argument(
        "--revision-aware",
        action="store_true",
        help=(
            "search alias-expanded/new current exposures from the revision manifest "
            "plus every V1/V2 additional exposure; narrowed exposures are excluded "
            "from NCBI"
        ),
    )
    parser.add_argument(
        "--revision-reclassification",
        action="store_true",
        help=(
            "screen only already-included Fish oil/Omega-3/Tomato PMIDs against "
            "their approved targets; performs no PubMed ESearch and removes a "
            "source effect only after the same target effect is persisted"
        ),
    )
    parser.add_argument(
        "--exposure",
        action="append",
        help=(
            "limit discovery to an exact synonyms/additional catalog name; repeat "
            "for additional exposures"
        ),
    )
    parser.add_argument(
        "--rescreen-saved-contexts",
        action="store_true",
        help=(
            "include already saved PMID/exposure contexts; required for an "
            "alias-expanded historical rescreen and MetaFemina-style clean rerun"
        ),
    )
    parser.add_argument(
        "--stage",
        choices=(
            "discover", "refresh-metadata", "first-screen", "second-screen",
            "report", "full-text", "finalize", "apply", "cost-report", "all",
        ),
        default="discover",
    )
    parser.add_argument("--batch-size", type=int, default=20)
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--report-dir", type=Path, default=REPO_ROOT.parent)
    parser.add_argument(
        "--monthly-report-subdir",
        action="store_true",
        help="write human-readable reports under REPORT_DIR/YYYY-MM-DD_YYYY-MM-DD",
    )
    args = parser.parse_args()
    if (args.exposure or args.rescreen_saved_contexts or args.revision_aware) and (
        args.stage not in {"discover", "all"}
    ):
        parser.error(
            "--exposure, --rescreen-saved-contexts, and --revision-aware apply only "
            "to discover/all stages"
        )
    if args.revision_reclassification:
        conflicts = (
            args.start_date
            or args.end_date
            or args.previous_month
            or args.all_history_through
            or args.revision_aware
            or args.exposure
            or args.rescreen_saved_contexts
            or args.catalog != "combined"
        )
        if conflicts:
            parser.error(
                "--revision-reclassification cannot be combined with date-window, "
                "catalog, exposure, rescreen, or --revision-aware options"
            )
        revision_date = str(revision_manifest().get("revision_date") or "")
        try:
            date.fromisoformat(revision_date)
        except ValueError:
            parser.error("the revision manifest requires an ISO revision_date")
        args.start_date = None
        args.end_date = revision_date
    if args.all_history_through and (
        args.previous_month or args.start_date or args.end_date
    ):
        parser.error(
            "--all-history-through cannot be combined with --previous-month, "
            "--start-date, or --end-date"
        )
    if args.all_history_through:
        try:
            date.fromisoformat(args.all_history_through)
        except ValueError:
            parser.error("--all-history-through must be an ISO date (YYYY-MM-DD)")
        if args.force:
            parser.error(
                "--force is disabled for all-history runs; resume the immutable checkpoints instead"
            )
        args.start_date = None
        args.end_date = args.all_history_through
    if args.revision_aware and not args.all_history_through:
        parser.error(
            "--revision-aware requires --all-history-through so expanded/new "
            "exposures cannot accidentally receive a partial-date search"
        )
    if args.previous_month:
        args.start_date, args.end_date = previous_month()
    if (
        not args.revision_reclassification
        and not args.all_history_through
        and (not args.start_date or not args.end_date)
    ):
        parser.error(
            "provide --start-date and --end-date, use --previous-month, "
            "use --all-history-through, or use --revision-reclassification"
        )
    if args.output_dir is None:
        subdir = (
            f"included_reclassification_{args.end_date}"
            if args.revision_reclassification
            else (
                f"all_history_through_{args.end_date}"
                if args.all_history_through
                else f"{args.start_date}_{args.end_date}"
            )
        )
        args.output_dir = DATA_DIR / "monthly_updates" / subdir
    if args.monthly_report_subdir:
        subdir = (
            f"included_reclassification_{args.end_date}"
            if args.revision_reclassification
            else (
                f"all_history_through_{args.end_date}"
                if args.all_history_through
                else f"{args.start_date}_{args.end_date}"
            )
        )
        args.report_dir = args.report_dir / subdir
    return args


def main() -> int:
    args = parse_args()
    if args.stage == "all":
        if args.revision_reclassification:
            discover_reclassification(args.output_dir, force=args.force)
        else:
            discover(
                args.start_date,
                args.end_date,
                args.output_dir,
                force=args.force,
                selected_exposures=args.exposure,
                rescreen_saved_contexts=args.rescreen_saved_contexts,
                catalog=args.catalog,
                revision_aware=args.revision_aware,
            )
        first_screen(args.output_dir, batch_size=args.batch_size, force=args.force)
        second_screen(args.output_dir, batch_size=args.batch_size, force=args.force)
        # Preserve the requested pre-retrieval report before any full-text or
        # saved-result work changes the evidence state.
        write_reports(args.output_dir, args.report_dir)
        full_text_review(args.output_dir, force=args.force)
        finalize_evidence(args.output_dir, args.report_dir)
        apply_screened_results(args.output_dir)
        write_run_cost_report(args.output_dir, args.report_dir)
    elif args.stage == "discover":
        if args.revision_reclassification:
            discover_reclassification(args.output_dir, force=args.force)
        else:
            discover(
                args.start_date,
                args.end_date,
                args.output_dir,
                force=args.force,
                selected_exposures=args.exposure,
                rescreen_saved_contexts=args.rescreen_saved_contexts,
                catalog=args.catalog,
                revision_aware=args.revision_aware,
            )
    elif args.stage == "refresh-metadata":
        refresh_candidate_metadata(args.output_dir)
    elif args.stage == "first-screen":
        first_screen(args.output_dir, batch_size=args.batch_size, force=args.force)
    elif args.stage == "second-screen":
        second_screen(args.output_dir, batch_size=args.batch_size, force=args.force)
    elif args.stage == "report":
        write_reports(args.output_dir, args.report_dir)
    elif args.stage == "full-text":
        full_text_review(args.output_dir, force=args.force)
    elif args.stage == "finalize":
        finalize_evidence(args.output_dir, args.report_dir)
    elif args.stage == "apply":
        apply_screened_results(args.output_dir)
    elif args.stage == "cost-report":
        write_run_cost_report(args.output_dir, args.report_dir)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(f"Monthly evidence update failed: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
        raise
