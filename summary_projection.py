"""Render one disease from the exact estimates used by the live CVD summary."""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from tempfile import TemporaryDirectory

from cvd_summary import MODES, integer, number
from scripts import build_summary_plots as plots
from scripts.plot_localization import supported_languages


def _summary_row(exposure, estimate):
    if not estimate or estimate.get("source_count_mismatch"):
        return None
    rr, lo, hi = (number(estimate.get(key)) for key in ("rr", "ci_low", "ci_high"))
    if None in (lo, rr, hi) or not 0 < lo <= rr <= hi:
        return None
    # Keep single-study rows in the workbook. Each plot applies its own
    # eligibility criteria, independent of the across-disease matrix filter.
    return {
        "Exposure": exposure["id"],
        "label": exposure["label"],
        "category": exposure["category"],
        "number studies": integer(estimate.get("n_studies")),
        "Pooled RR": rr,
        "lower CI RR": lo,
        "upper CI RR": hi,
        "lower PI RR": number(estimate.get("pi_low")),
        "upper PI RR": number(estimate.get("pi_high")),
        "I^2 (%)": number(estimate.get("i2")),
        "eggers p-value": number(estimate.get("egger_p")),
        "total N": integer(estimate.get("total_n")) or None,
        "total Cases": integer(estimate.get("total_cases")),
        "Preprint sources": len(estimate.get("preprint_sources") or []),
        "cohort_selection": estimate.get("cohort_selection") or {},
        "source": {key: estimate.get(key) for key in (
            "n_evidence", "n_selected", "evidence_pmids", "cohort_names",
            "source_cache", "source_cache_sha256", "source_record_numbers",
            "source_effect_ids", "source_effect_types", "preprint_sources", "derived_intervals", "provisional_chatgpt",
        )},
    }


def _entry(filename, count, *, localized=False):
    item = {"filename": filename, "available": bool(count), "exposure_count": count}
    if localized:
        item["locales"] = {
            lang: filename if lang == "en" else f"locales/{lang}/{filename}"
            for lang in supported_languages(plots.REPO_ROOT) if count
        }
    return item


def scope_for(payload, scope_key):
    """Return a manifest-compatible scope with private inputs for render()."""
    disease = next((item for item in payload["diseases"]
                    if plots.safe_component(item["label"]) == scope_key), None)
    if not disease:
        return None
    exposures = {item["id"]: item for item in payload["exposures"]}
    datasets = {dataset: [] for dataset in MODES}
    for pair in payload["results"]:
        if pair["disease_id"] != disease["id"]:
            continue
        exposure = exposures[pair["exposure_id"]]
        for dataset, rows in datasets.items():
            row = _summary_row(exposure, pair.get(dataset))
            if row:
                rows.append(row)
    if not any(datasets.values()):
        return None
    workbooks = {}
    for dataset, rows in datasets.items():
        rows.sort(key=lambda row: (row["Pooled RR"], row["Exposure"]))
        for rank, row in enumerate(rows, 1):
            row["rank"] = rank
        workbooks[dataset] = _entry(
            f"exposures_meta_analysis_{scope_key}_{dataset}.xlsx", len(rows))

    figures = {}
    for name, (dataset, direction, dietary) in plots.FOREST_PLOTS.items():
        suffix = f"{scope_key}_dietary" if dietary else scope_key
        count = len(plots.forest_rows(datasets[dataset], direction))
        figures[name] = _entry(f"forest_{direction}_{suffix}.pdf", count, localized=True)
    for name, kind in plots.DIAGNOSTIC_PLOTS.items():
        prefix = "es" if kind == "effect" else "eggers"
        count = len(plots.heterogeneity_rows(datasets["combined"], kind))
        figures[name] = _entry(f"plot_{prefix}_vs_heterogeneity_{scope_key}.pdf", count, localized=True)

    return {
        "label": disease["label"], "baseline": disease.get("baseline") or {},
        "cache_count": len({row["Exposure"] for rows in datasets.values() for row in rows}),
        "plots": figures, "workbooks": workbooks, "_datasets": datasets,
        "analysis_settings": dict(payload["analysis_settings"]),
        **{key: payload.get(key) for key in (
            "snapshot_id", "source_snapshot_id", "settings_id", "generated_at",
            "include_subexposures", "preprint_recovery_manifest_sha256",
        )},
    }


def render(scope, name, language="en", workbook=False):
    """Render bytes without installing any assets or changing CLI settings."""
    entries = (scope or {}).get("workbooks" if workbook else "plots", {})
    if not entries.get(name, {}).get("available"):
        raise ValueError("This summary is unavailable.")
    if workbook:
        dataset = name
        language = "en"
    else:
        if language not in entries[name]["locales"]:
            raise ValueError("Unsupported summary language.")
        dataset = plots.FOREST_PLOTS[name][0] if name in plots.FOREST_PLOTS else "combined"
    context = {k: v for k, v in scope.items() if k not in {"plots", "workbooks", "_datasets"}}
    context["dataset"] = dataset
    rows = scope["_datasets"][dataset]
    # Keep the cache bounded and independent of the mutable source snapshot.
    # Plots need only the counts and point estimates, not the full source audit.
    if not workbook:
        rows = [{k: v for k, v in row.items() if k not in {"source", "cohort_selection"}}
                for row in rows]
    return _render(name, language, workbook, json.dumps((context, rows), sort_keys=True))


@lru_cache(maxsize=16)
def _render(name, language, workbook, serialized):
    context, rows = json.loads(serialized)
    with TemporaryDirectory(prefix="metaheart-summary-") as folder:
        path = Path(folder) / ("summary.xlsx" if workbook else "summary.pdf")
        if workbook:
            plots.workbook(path, rows, context=context)
        elif name in plots.FOREST_PLOTS:
            _, direction, dietary = plots.FOREST_PLOTS[name]
            plots.forest_plot(path, rows, context["label"], direction, dietary,
                              language, context=context)
        else:
            plots.heterogeneity_plot(path, rows, context["label"], plots.DIAGNOSTIC_PLOTS[name],
                                     language, context=context)
        return path.read_bytes()
