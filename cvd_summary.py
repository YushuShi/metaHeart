"""Request-specific exposure-by-CVD matrices from the saved evidence rows.

The disease-specific Summary workbooks remain publication artifacts. The
across-CVD matrix deliberately does not reuse their pooled effects: every
request selects the exact saved evidence records, converts eligible OR/HR/IRR
estimates with the requested finite-interval incidence, and pools them on the
RR scale. The browser, data downloads, and vector exports all consume this
same payload.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import re
import threading
import warnings
from collections import Counter
from functools import lru_cache
from pathlib import Path

import numpy as np
from scipy.stats import t as student_t
from statsmodels.stats.meta_analysis import combine_effects

import meta_analysis
from scripts.measurement import effective_measurement
from preprint_ui import compose_preprint_view,preprint_manifest_path,preprint_manifest_stamp
from cohort_identity import RANK_FIELDS, select_latest_cohort_records, enrich_cohort_records
from population_selection import RISK_FIELDS, prepare_population, attach_population
from pooling_inputs import independently_held, prepare_rows
from effect_measure import (
    convert_ratio_to_rr,
    load_disease_registry,
    normalize_effect_type,
    resolve_disease,
    uses_rare_event_approximation,
)
from incidence_settings import incidence_catalog, normalize_settings, resolve_incidence
from scripts.exposure_taxonomy import CATEGORY_COLORS, CATEGORY_MEMBERS, exposure_category, key
from scripts.subexposure_views import view_root

ROOT = Path(__file__).resolve().parent
MODES = ("combined", "dietary")
MIN_EVIDENCE = 2
MIN_STUDIES = 1
MIN_EXPOSURES = 3
COLORS = {
    "lower": "#8DC9E8", "lower_significant": "#2475C0",
    "higher": "#EEA4BC", "higher_significant": "#C9354C",
}
LABELS = {
    "lower": "Lower risk association",
    "lower_significant": "Lower risk association, 95% CI excludes 1",
    "higher": "Higher risk association",
    "higher_significant": "Higher risk association, 95% CI excludes 1",
}
OMISSIONS = {
    "missing": "No eligible estimate",
    "insufficient_evidence": "Fewer than 2 evidence estimates",
    "neutral": "Recomputed RR equals 1",
    "invalid_estimate": "A valid RR and 95% CI are unavailable",
    "study_count_unavailable": "Contributing study count could not be verified",
    "source_count_mismatch": "Saved and source evidence counts do not match",
}
_LOCK = threading.RLock()
CATALOG_FILES = ("static/exposures.json", "data/additionalExposure.json", "data/additionalExposureV2.json")
EXPOSURE_DISPLAY_LABELS = {"olive_oil_intake": "Olive oil"}
_POOLING_GATES = (
    "pool_in_exposure_parent_meta_analysis",
    "pool_in_disease_parent_meta_analysis",
    "pool_in_parent_meta_analysis",
)
_POOL_FIELDS = (
    *RANK_FIELDS, *RISK_FIELDS, 'exposure_measurement_type', 'Sample Size', 'Cases',
    'ci_method', 'ci_imputed', 'ci_source_p_value', 'provisional_chatgpt', 'r3_matched_contrast', 'r3_sex_cohorts',
    'unit', 'scale', 'follow_up', 'time_point', 'followup_years', 'exposure_unit',
    "Population", "population", "Direct Exposure", "direct_exposure", "Exposure", "exposure",
    "Direct Disease", "direct_disease", "Disease", "disease", "cancer", "Outcome", "outcome", "Outcome Type", "outcome_type",
    "Original Effect Type", "original_effect_type", "Original Effect Size", "original_effect_size",
    "Original Lower CI", "original_lower_ci", "Original Upper CI", "original_upper_ci",
    "independent_population_id", "Independent Population ID", "population_id", "Population ID", "independent_population",
    "Stratum", "stratum", "Subgroup", "subgroup", "subgroup_name",
    "Study", "study", "PMID", "Effect ID", "effect_record_id", "Screening Record ID", "record_id", "context_id", "Effect Type",
    "Design", "design", "Reference", "reference", "Title", "title",
    "exposure_measurement_supporting_text", "extraction_supporting_text",
    "Cohort", "cohort", "Cohort Name", "cohort_name", "Study Name", "study_name",
    "preprint_derived", "preprint_source", "preprint_context_id", "preprint_manifest_sha256",
    "cohort_names", "Sex", "sex", "Gender", "gender", "Endpoint", "endpoint", "Publication Date", "publication_date", "pub_date", "Year", "year",
)


class SummaryDataError(ValueError):
    pass


def number(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (ValueError, TypeError):
        return None
    return result if math.isfinite(result) else None


def integer(value):
    result = number(value)
    return int(result) if result is not None and result.is_integer() and result >= 0 else None


def radius_px(n):
    """Match metaOnco: logarithmic circle area, capped at 100 distinct studies."""
    if n is None or n < 1:
        return 0.0
    fraction = min(1.0, max(0.0, math.log(n / 3) / math.log(100 / 3)))
    return math.sqrt(16 + 128 * fraction)


def classify(estimate):
    if not estimate:
        return None, "missing"
    if estimate.get("source_count_mismatch"):
        return None, "source_count_mismatch"
    n, studies = integer(estimate.get("n_evidence")), integer(estimate.get("n_studies"))
    if n is None or n < MIN_EVIDENCE:
        return None, "insufficient_evidence"
    if studies is None or not MIN_STUDIES <= studies <= n:
        return None, "study_count_unavailable"
    rr, lo, hi = (number(estimate.get(field)) for field in ("rr", "ci_low", "ci_high"))
    if None in (rr, lo, hi) or not (0 < lo <= rr <= hi and lo < hi):
        return None, "invalid_estimate"
    if rr == 1:
        return None, "neutral"
    if rr < 1:
        return ("lower_significant" if hi < 1 else "lower"), None
    return ("higher_significant" if lo > 1 else "higher"), None


def select_matrix(payload):
    """Both measurements retain columns from the complete combined matrix."""
    counts = Counter()
    for pair in payload["results"]:
        for mode in MODES:
            estimate = pair.get(mode)
            if estimate is not None:
                direction, reason = classify(estimate)
                estimate.update(direction=direction, omission_reason=reason,
                                color=COLORS.get(direction),
                                radius_px=radius_px(estimate.get("n_studies")) if direction else 0)
        if pair.get("combined", {}) and pair["combined"]["direction"]:
            counts[pair["disease_id"]] += 1
    for disease in payload["diseases"]:
        disease["combined_exposures"] = counts[disease["id"]]
        disease["in_matrix"] = counts[disease["id"]] >= MIN_EXPOSURES
    disease_ids = {d["id"] for d in payload["diseases"] if d["in_matrix"]}
    exposure_ids = {p["exposure_id"] for p in payload["results"] if p["disease_id"] in disease_ids
                    and any(p.get(mode) and p[mode]["direction"] for mode in MODES)}
    payload["matrix"] = {
        "disease_ids": [d["id"] for d in payload["diseases"] if d["in_matrix"]],
        "exposure_ids": [e["id"] for e in payload["exposures"] if e["id"] in exposure_ids],
        "dot_counts": {mode: sum(bool(p.get(mode) and p[mode]["direction"])
                                 for p in payload["results"] if p["disease_id"] in disease_ids)
                       for mode in MODES},
    }
    return payload


def _number_from_row(value):
    return number(str(value).replace(",", "").strip()) if value is not None else None


def _selected_records(studies, *, dietary=False):
    """Mirror ``selected_summary_rows`` while retaining JSON record numbers.

    This pure-record implementation avoids constructing roughly two thousand
    DataFrames for each settings change. The order of gates and Effect-ID
    deduplication is intentionally the same as the audited summary builder.
    """
    candidates = []
    seen_effect_ids = set()
    rows = prepare_rows([r if isinstance(r, dict) else {} for r in studies])
    for position, raw in enumerate(rows, 1):
        if not raw or independently_held(raw):
            continue
        quality = str(raw.get("Quality Score") or "").strip().casefold()
        opted_in = raw.get("fair_quality_opted_in") is True
        if quality == "fair" and not opted_in:
            continue
        if raw.get("subexposure_pooling_selected") in (False, 0):
            continue
        if any(not meta_analysis.is_parent_pooling_eligible(raw.get(gate)) for gate in _POOLING_GATES):
            continue
        effect_id = str(raw.get("Effect ID") or "").strip()
        if effect_id not in {"", "-", "None", "nan"}:
            if effect_id in seen_effect_ids:
                continue
            seen_effect_ids.add(effect_id)
        measurement = effective_measurement(raw)
        if dietary and measurement != "dietary_intake":
            continue
        effect = _number_from_row(raw.get("Effect Size"))
        lower = _number_from_row(raw.get("Lower CI"))
        upper = _number_from_row(raw.get("Upper CI"))
        if (quality not in {"good", "moderate"} or normalize_effect_type(raw.get("Effect Type")) is None
                or None in (effect, lower, upper) or effect <= 0 or lower <= 0 or upper <= lower):
            continue
        # Retain only fields used by request-time conversion, provenance, and
        # the two audited exclusion checks. This keeps both hierarchy modes
        # comfortably cacheable without holding duplicate 200+ MB packets.
        row = {field: raw.get(field) for field in _POOL_FIELDS if field in raw}
        row["exposure_measurement_type"] = measurement
        row.update({"Effect Size": effect, "Lower CI": lower, "Upper CI": upper,
                    "_source_record_number": None if raw.get("preprint_derived") is True else raw.get("_preprint_base_record_number",position)})
        candidates.append(row)
    return candidates


def _eligible_pool_rows(rows, disease, exposure, baseline):
    selected = []
    for row in rows:
        if meta_analysis.is_curated_meta_analysis_exclusion(
            row.get("PMID"), disease, exposure, "Incidence",
            direct_disease=row.get("Direct Disease"),
            direct_exposure=row.get("Direct Exposure"),
            sample_size=row.get("Sample Size"),
            effect_type=row.get("Effect Type"),
            effect_size=row.get("Effect Size"),
        ):
            continue
        if meta_analysis.is_mendelian_randomization_study(row):
            continue
        if not (row["Lower CI"] <= row["Effect Size"] <= row["Upper CI"]):
            continue
        selected.append(row)
    return selected


def _summary_row(result, random_effect=True):
    """Select the same rounded statsmodels row as ``perform_meta_analysis``."""
    summary = result.summary_frame().round(4)
    preferred = (
        ("random effect", "random effect wls", "Random-effects meta-analysis (WLS)")
        if random_effect else
        ("fixed effect", "fixed effect wls", "Fixed-effect meta-analysis (WLS)")
    )
    for label in preferred:
        if label in summary.index:
            return summary.loc[label]
    return summary.iloc[-1]


def _scalar(row, field):
    value = row[field]
    if hasattr(value, "iloc"):
        value = value.iloc[0]
    return float(value)


def _round_finite(value, digits=2):
    value = number(value)
    return None if value is None else float(round(value, digits))


def _pooled_estimate(rows, disease, exposure, baseline, source, keep_latest_cohort=False):
    """Convert and pool one exact saved-record selection for one dataset."""
    rows = _eligible_pool_rows(rows, disease, exposure, baseline)
    rows = enrich_cohort_records(rows, repo_root=ROOT)
    from cohort_pooling import record_key
    inputs = {record_key(row): row for row in rows}
    eligible_rows, population = prepare_population(rows, disease, baseline)
    rows, cohort_selection = select_latest_cohort_records(eligible_rows, enabled=True, repo_root=ROOT, group_fields=[])
    kept = {record_key(row) for row in rows}
    cohort_selection['evaluated_record_keys'] = [key for r in eligible_rows
                                                 for key in r.get('_sex_source_keys', [record_key(r)])]
    cohort_selection['excluded_record_keys'] = [key for r in eligible_rows if record_key(r) not in kept
                                                  for key in r.get('_sex_source_keys', [record_key(r)])]
    attach_population(cohort_selection, population)
    if cohort_selection.get('excluded'):
        for excluded in cohort_selection.get("excluded", []):
            excluded["source_record_number"] = eligible_rows[excluded["row_index"]].get("_source_record_number")
    if not rows:
        return None
    p0 = number(baseline.get("p0"))
    rare = uses_rare_event_approximation(disease)
    converted = []
    try:
        for row in rows:
            converted.append(tuple(convert_ratio_to_rr(
                row[field], row.get("Effect Type"), p0,
                rare_event_approximation=rare,
            ) for field in ("Effect Size", "Lower CI", "Upper CI")))
    except ValueError:
        return None

    effects = np.asarray([values[0] for values in converted], dtype=float)
    lowers = np.asarray([values[1] for values in converted], dtype=float)
    uppers = np.asarray([values[2] for values in converted], dtype=float)
    log_effects = np.log(effects)
    log_se = (np.log(uppers) - np.log(lowers)) / 3.92
    variances = log_se ** 2
    pi_low = pi_high = i2 = eggers_p = None
    if len(rows) == 1:
        rr, ci_low, ci_high = (_round_finite(value) for value in converted[0])
    else:
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                result = combine_effects(log_effects, variances, method_re="dl")
                use_random = not (number(getattr(result, "tau2", None)) is None or result.tau2 < 0)
                pooled = _summary_row(result, use_random)
                log_rr = _scalar(pooled, "eff")
                log_low = _scalar(pooled, "ci_low")
                log_high = _scalar(pooled, "ci_upp")
                rr, ci_low, ci_high = (
                    _round_finite(math.exp(value)) for value in (log_rr, log_low, log_high)
                )
                i2 = _round_finite(max(0, number(getattr(result, "i2", 0)) or 0) * 100)
                tau2 = max(0, number(getattr(result, "tau2", 0)) or 0)
                if len(rows) >= 3:
                    sd_effect = _scalar(pooled, "sd_eff")
                    prediction_se = math.sqrt(tau2 + sd_effect ** 2)
                    critical = student_t.ppf(0.975, df=len(rows) - 2)
                    pi_low = _round_finite(math.exp(log_rr - critical * prediction_se))
                    pi_high = _round_finite(math.exp(log_rr + critical * prediction_se))
                    try:
                        _intercept, eggers_p = meta_analysis.eggers_test(log_effects, log_se)
                        eggers_p = number(eggers_p)
                    except (ValueError, FloatingPointError, np.linalg.LinAlgError):
                        eggers_p = None
        except (ValueError, ZeroDivisionError, FloatingPointError, np.linalg.LinAlgError):
            rr = ci_low = ci_high = None

    pmids = [str(row.get("PMID") or "").strip().removesuffix(".0") for row in rows]
    complete_pmids = all(re.fullmatch(r"[0-9]+", pmid) for pmid in pmids)
    unique_pmids = sorted({pmid for pmid in pmids if re.fullmatch(r"[0-9]+", pmid)})
    source_records = [n for row in rows for n in row.get('_sex_source_numbers', [row.get('_source_record_number')])]
    effect_ids = [key for row in rows for key in row.get('_sex_source_keys', [str(row.get('Effect ID') or '').strip()])]
    contributing = [inputs[key] for row in rows for key in row.get('_sex_source_keys', [record_key(row)])]
    derived_intervals = [
        {"record": record_key(row), "method": row.get("ci_method"), "p_value": row.get("ci_source_p_value"),
         "lower": row["Lower CI"], "upper": row["Upper CI"]}
        for row in contributing if row.get("ci_imputed") or row.get("ci_source_p_value") is not None
    ]
    from case_counts import count, effective_cases, project_cases
    sizes = [count(row.get('Sample Size'), allow_zero=False) for row in rows]
    cases = [effective_cases(project_cases(row, baseline)) for row in rows]
    return {
        "total_n": sum(sizes) if None not in sizes else None,
        "total_cases": sum(cases) if None not in cases else None,
        "rr": rr, "ci_low": ci_low, "ci_high": ci_high,
        "n_evidence": len(rows), "n_studies": len(unique_pmids) if complete_pmids else None,
        "n_selected": len(rows), "source_count_mismatch": False,
        "evidence_pmids": unique_pmids, "pi_low": pi_low, "pi_high": pi_high,
        "i2": i2, "egger_p": eggers_p, "cohort_selection": cohort_selection,
        "cohort_names": sorted({name.strip() for row in rows for name in row.get("Cohort Name", "").split(";") if name.strip()}),
        "baseline_risk": p0, "baseline_risk_percent": baseline.get("risk_percent"),
        "source_cache": source["filename"], "source_cache_sha256": source["sha256"],
        "source_record_numbers": source_records,
        "source_effect_ids": [value for value in effect_ids if value],
        "preprint_sources": [{"effect_id":row.get("Effect ID"),"pmid":row.get("PMID"),"source":row.get("preprint_source")} for row in rows if row.get("preprint_derived") is True],
        "source_effect_types": sorted({normalize_effect_type(row.get("Effect Type")) for row in contributing}),
        "derived_intervals": derived_intervals,
        "provisional_chatgpt": [row["provisional_chatgpt"]["context"] for row in contributing
                                if isinstance(row.get("provisional_chatgpt"),dict)],
    }


def _stamp(path):
    stat = path.stat()
    return str(path), stat.st_mtime_ns, stat.st_size


def exposure_labels():
    """Use the same three catalogues and removals as the evidence selector."""
    revision = json.loads((ROOT / "data/exposure_revision_manifest.json").read_text())
    removed = {key(label) for label in revision.get("removed_exposures", [])}
    labels = {}
    for filename in CATALOG_FILES:
        for label in json.loads((ROOT / filename).read_text()):
            exposure_id = key(label)
            if exposure_id not in removed:
                labels.setdefault(exposure_id, EXPOSURE_DISPLAY_LABELS.get(exposure_id, label))
    return labels


def _relative_source_name(path):
    try:
        return str(path.relative_to(ROOT))
    except ValueError:
        return path.name


@lru_cache(maxsize=4)
def _cached_sources(source_cache, mode, signature,include_preprints=False):
    """Read and validate invariant evidence once for repeated settings changes."""
    source_cache = Path(source_cache)
    labels = exposure_labels()
    contexts = []
    for path in sorted(source_cache.glob("*/*_incidence_true_all.json")):
        raw = path.read_bytes()
        packet = json.loads(raw)
        if packet.get("include_subexposures") != mode:
            raise SummaryDataError("Source evidence has a different subexposure setting.")
        if str(packet.get("outcome", "")).casefold() != "incidence":
            raise SummaryDataError("The summary source is not incidence evidence.")
        try:
            disease = str(resolve_disease(packet.get("disease") or packet.get("cancer"))["canonical_name"])
        except ValueError as exc:
            raise SummaryDataError("The summary source has an unsupported cardiovascular disease.") from exc
        exposure_id = key(packet.get("exposure"))
        if exposure_id not in labels or path.parent.name != exposure_id:
            raise SummaryDataError("The summary source has a different or unregistered exposure.")
        rows=packet.get('studies') or []
        if include_preprints:
            rows=[{**row,'_preprint_base_record_number':i} for i,row in enumerate(rows,1)]
            rows,_=compose_preprint_view(rows,ROOT,True,selector={'source_repo':'metaHeart','disease':disease,
                'exposure':meta_analysis.get_canonical_name(labels[exposure_id]),'outcome':'Incidence','include_subexposures':mode,'source_variant':'combined',
                '_cache_path':_relative_source_name(path)},allow_additions=True)
        combined = _selected_records(rows, dietary=False)
        dietary = _selected_records(rows, dietary=True)
        if not combined and not dietary:
            continue
        contexts.append({
            "disease": disease, "disease_id": key(disease),
            "exposure_id": exposure_id, "exposure": labels[exposure_id],
            "combined": combined, "dietary": dietary,
            "source": {"filename": _relative_source_name(path),
                       "sha256": hashlib.sha256(raw).hexdigest()},
        })
    return tuple(contexts)


def load_snapshot(plot_root, manifest_path, cache_root, include=True, settings=None):
    """Return a settings-specific matrix recomputed from immutable source rows."""
    del plot_root  # Kept in the public signature for callers shared with old releases.
    manifest_path = Path(manifest_path)
    mode = "yes" if include else "no"
    normalized = normalize_settings(settings or {})
    source_cache = view_root(cache_root, include)
    manifest = json.loads(manifest_path.read_text()) if manifest_path.is_file() else {"scopes": {}}
    declared_mode = manifest.get("include_subexposures")
    if declared_mode is not None and declared_mode != mode:
        raise SummaryDataError("Saved summary does not match the selected subexposure setting.")
    files = [ROOT / name for name in (*CATALOG_FILES, "data/exposure_hierarchy.json",
                                      "data/exposure_revision_manifest.json", "data/verifications.json")]
    registry = ROOT / "data/cohort_registry.json"
    if registry.is_file():
        files.append(registry)
    metadata = ROOT / "data/cohort_record_metadata.json"
    if metadata.is_file():
        files.append(metadata)
    if manifest_path.is_file():
        files.append(manifest_path)
    cache_files = sorted(source_cache.glob("*/*_incidence_true_all.json"))
    if not cache_files:
        raise SummaryDataError("No saved source evidence is available for this subexposure setting.")
    if normalized.get('include_preprints') and preprint_manifest_path(ROOT).is_file():files.append(preprint_manifest_path(ROOT))
    files.extend(cache_files)
    signature = tuple(sorted(_stamp(path) for path in files if path.is_file()))
    settings_json = json.dumps(normalized, sort_keys=True, separators=(",", ":"))
    with _LOCK:
        return _cached_snapshot(str(source_cache), mode, manifest.get("generated_at"), settings_json, signature)


@lru_cache(maxsize=12)
def _cached_snapshot(source_cache, mode, generated_at, settings_json, signature):
    settings = json.loads(settings_json)
    contexts = _cached_sources(source_cache, mode, signature,settings.get('include_preprints',False))
    source_signature = hashlib.sha256(repr(signature).encode()).hexdigest()
    settings_signature = hashlib.sha256(settings_json.encode()).hexdigest()
    payload = {
        "schema_version": 2, "generated_at": generated_at,
        "snapshot_id": hashlib.sha256(f"{source_signature}:{settings_signature}".encode()).hexdigest()[:20],
        "source_snapshot_id": source_signature[:20], "settings_id": settings_signature[:20],
        "include_subexposures": mode, "effect_measure": "RR",
        "analysis_settings": settings,
        "estimate_basis": "Request-time RR pooling from the exact saved evidence records using the selected disease-specific finite-interval cumulative incidence.",
        "policy": {"minimum_evidence": MIN_EVIDENCE, "minimum_studies": MIN_STUDIES,
                   "minimum_combined_exposures": MIN_EXPOSURES,
                   "study_count_basis": "Distinct PMIDs in the exact pooled record selection",
                   "source_record_basis": "One-based position in the source cache studies array",
                   "study_size_cap": 100},
        "categories": [{"label": c, "color": CATEGORY_COLORS[c]} for c in [*CATEGORY_MEMBERS, "Other"]],
        "exposures": [], "diseases": [], "results": [], "sources": [],
        "incidence_sources": incidence_catalog()["sources"],
    }
    if settings.get('include_preprints'):payload['preprint_recovery_manifest_sha256']=preprint_manifest_stamp(ROOT)
    baselines = {}
    for record in load_disease_registry():
        disease, disease_id = str(record["canonical_name"]), key(record["canonical_name"])
        baseline = resolve_incidence(disease, settings)
        baselines[disease_id] = baseline
        payload["diseases"].append({"id": disease_id, "label": disease,
                                    "parent": record.get("parent_disease"), "baseline": baseline})

    exposures, results = {}, []
    for context in contexts:
        disease_id, exposure_id = context["disease_id"], context["exposure_id"]
        baseline = baselines[disease_id]
        pair = {"exposure_id": exposure_id, "disease_id": disease_id}
        for dataset in MODES:
            pair[dataset] = _pooled_estimate(
                context[dataset], context["disease"], context["exposure"], baseline, context["source"],
                settings.get("keep_latest_cohort", False)
            )
        if pair["combined"] is None and pair["dietary"] is None:
            continue
        category = exposure_category(exposure_id, ROOT)
        exposures[exposure_id] = {"id": exposure_id, "label": context["exposure"],
                                  "category": category, "color": CATEGORY_COLORS[category]}
        results.append(pair)
        payload["sources"].append({"disease_id": disease_id, "exposure_id": exposure_id,
                                   **context["source"]})
    rank = {c["label"]: i for i, c in enumerate(payload["categories"])}
    payload["exposures"] = sorted(exposures.values(), key=lambda e: (rank[e["category"]], e["label"].casefold()))
    payload["results"] = results
    return select_matrix(payload)


def _json_cell(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")) if value else ""


def as_csv(payload):
    """Long-form numeric results, including cells omitted from the plots."""
    output = io.StringIO(newline="")
    fields = [
        "exposure", "category", "disease", "dataset", "rr", "ci_low", "ci_high",
        "n_studies", "n_evidence", "direction", "omission_reason", "disease_in_matrix",
        "pi_low", "pi_high", "i2", "egger_p", "evidence_pmids", "include_subexposures",
        "baseline_source", "starting_age", "observation_years", "sex", "manual_risk_percent",
        "baseline_available", "baseline_risk", "baseline_risk_percent", "baseline_source_disease",
        "baseline_source_file", "baseline_source_key", "baseline_source_row", "baseline_source_rows",
        "baseline_source_citation", "baseline_source_url", "source_cache", "source_cache_sha256",
        "source_record_numbers", "source_effect_ids", "source_effect_types", "derived_intervals", "provisional_chatgpt", "snapshot_id",
        "settings_id", "estimate_basis", "keep_latest_cohort", "cohort_selection", "cohort_names","include_preprints","preprint_sources",
    ]
    writer = csv.DictWriter(output, fields, extrasaction="ignore")
    writer.writeheader()
    exposures = {e["id"]: e for e in payload["exposures"]}
    diseases = {d["id"]: d for d in payload["diseases"]}
    settings = payload["analysis_settings"]
    for pair in payload["results"]:
        exposure, disease = exposures[pair["exposure_id"]], diseases[pair["disease_id"]]
        baseline = disease["baseline"]
        source_details = baseline.get("source_details") or {}
        for mode in MODES:
            if pair.get(mode):
                writer.writerow({
                    **pair[mode], "exposure": exposure["label"], "category": exposure["category"],
                    "disease": disease["label"], "dataset": mode,
                    "disease_in_matrix": disease["in_matrix"],
                    "evidence_pmids": ";".join(pair[mode]["evidence_pmids"]),
                    "include_subexposures": payload["include_subexposures"],
                    "baseline_source": settings["baseline_source"], "starting_age": settings["age"],
                    "observation_years": settings["years"], "sex": settings["sex"],
                    "manual_risk_percent": settings.get("manual_risk_percent"),
                    "baseline_available": baseline["available"], "baseline_risk": baseline["p0"],
                    "baseline_risk_percent": baseline["risk_percent"],
                    "baseline_source_disease": baseline.get("source_disease"),
                    "baseline_source_file": source_details.get("filename"),
                    "baseline_source_key": baseline.get("source_key"),
                    "baseline_source_row": baseline.get("source_row"),
                    "baseline_source_rows": _json_cell(baseline.get("source_rows")),
                    "baseline_source_citation": baseline.get("source_citation"),
                    "baseline_source_url": baseline.get("source_url"),
                    "source_record_numbers": ";".join(map(str, pair[mode]["source_record_numbers"])),
                    "source_effect_ids": ";".join(pair[mode]["source_effect_ids"]),
                    "source_effect_types": ";".join(pair[mode]["source_effect_types"]),
                    "derived_intervals": _json_cell(pair[mode].get("derived_intervals")),
                    "provisional_chatgpt": _json_cell(pair[mode].get("provisional_chatgpt")),
                    "keep_latest_cohort": settings.get("keep_latest_cohort", False),
                    "include_preprints":settings.get("include_preprints",False),
                    "preprint_sources":_json_cell(pair[mode].get("preprint_sources")),
                    "cohort_selection": _json_cell(pair[mode].get("cohort_selection")),
                    "cohort_names": "; ".join(pair[mode].get("cohort_names", [])),
                    "snapshot_id": payload["snapshot_id"], "settings_id": payload["settings_id"],
                    "estimate_basis": payload["estimate_basis"],
                })
    return output.getvalue()
