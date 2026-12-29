#!/usr/bin/env python3
"""Build cross-exposure summary workbooks and plots from saved UI caches."""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import math
import re
import sys
import warnings
from collections import defaultdict
from contextlib import redirect_stdout
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import matplotlib
import numpy as np
import pandas as pd
from openpyxl import load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from matplotlib.lines import Line2D

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib import patheffects  # noqa: E402
from matplotlib.gridspec import GridSpec  # noqa: E402
from matplotlib.ticker import FuncFormatter, LogLocator, NullFormatter  # noqa: E402
from matplotlib.transforms import Bbox  # noqa: E402


REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))
from cohort_pooling import latest_cohort_pooling
import meta_analysis  # noqa: E402
from effect_measure import resolve_disease  # noqa: E402
from scripts.plot_localization import (  # noqa: E402
    category_label,
    disease_label,
    exposure_label,
    font_family,
    supported_languages,
    text as plot_text,
    validate_localizations,
)


COLUMNS = [
    "Exposure",
    "number studies",
    "Pooled RR",
    "lower CI RR",
    "upper CI RR",
    "lower PI RR",
    "upper PI RR",
    "I^2 (%)",
    "eggers p-value",
    "total N",
    "total Cases",
]

from scripts.exposure_taxonomy import CATEGORY_MEMBERS, CATEGORY_COLORS, exposure_category as shared_exposure_category


def safe_component(value: Any) -> str:
    return re.sub(r"_+", "_", re.sub(r"[^a-z0-9]", "_", str(value).lower())).strip("_")


def _plain_log_tick(value: float, _position: int) -> str:
    """Format logarithmic ticks without math-text minus glyphs."""
    if not math.isfinite(value) or value <= 0:
        return ""
    return f"{value:g}"


def _use_plain_log_ticks(axis: Any) -> None:
    axis.xaxis.set_major_locator(LogLocator(base=10, subs=(1.0, 2.0, 5.0)))
    axis.xaxis.set_major_formatter(FuncFormatter(_plain_log_tick))
    axis.xaxis.set_minor_formatter(NullFormatter())


def exposure_category(slug: str) -> str:
    return shared_exposure_category(slug, REPO_ROOT)


KEEP_LATEST_COHORT = False
INCLUDE_PREPRINTS = False
FOREST_PLOTS = {
    "forest-protective": ("combined", "protective", False),
    "forest-harmful": ("combined", "harmful", False),
    "forest-protective-dietary": ("dietary", "protective", True),
    "forest-harmful-dietary": ("dietary", "harmful", True),
}
DIAGNOSTIC_PLOTS = {"effect-heterogeneity": "effect", "egger-heterogeneity": "egger"}


def _render_settings(path, context):
    """Live requests supply explicit settings. Preserve the offline CLI defaults."""
    if context is not None:
        return context["include_subexposures"], context["analysis_settings"]
    parts = set(Path(path).parts)
    mode = 'yes' if 'subexposures_yes' in parts else 'no' if 'subexposures_no' in parts else None
    return mode, {"include_preprints": INCLUDE_PREPRINTS, "keep_latest_cohort": KEEP_LATEST_COHORT}


def draw_hierarchy_mode(fig, path, locale, *, context=None):
    mode, settings = _render_settings(path, context)
    if context is not None:
        risk = context["baseline"].get("risk_percent")
        source = "Manual" if settings.get("baseline_source") == "manual" else "Reference"
        risk_label = f"{source} risk {risk}%" if risk is not None else "Reference risk unavailable"
        sex = "Both sexes" if settings["sex"] == "both" else settings["sex"].title()
        annotation = (f"{sex} · Starting age {settings['age']} · "
                      f"{settings['years']} years · {risk_label}")
        fig.text(0.5, 0.982, annotation, ha="center", va="bottom", fontsize=8, color="#37474F")
    if settings.get("include_preprints"):
        fig.text(.5,1.005,"Reviewed preprint recoveries included",ha="center",va="bottom",fontsize=8,color="#37474F")
    if settings.get("keep_latest_cohort"):
        fig.text(0.005, 1.005, "Latest publication per cohort", ha="left", va="bottom", fontsize=8, color="#37474F")
    if mode is None:
        return
    labels = {'en': ('Include subexposures', 'Yes', 'No'),
              'zh-CN': ('纳入子营养因子', '是', '否'), 'zh-TW': ('納入子營養因子', '是', '否'),
              'nl': ('Subblootstellingen opnemen', 'Ja', 'Nee'),
              'ko': ('하위 노출 포함', '예', '아니요'),
              'es': ('Incluir subexposiciones', 'Sí', 'No'),
              'fr': ('Inclure les sous-expositions', 'Oui', 'Non')}
    label, yes, no = labels.get(locale, labels['en'])
    fig.text(0.995, 1.005, f"{label}: {yes if mode == 'yes' else no}",
             ha='right', va='bottom', fontsize=8, color='#37474F')


def _numeric(frame: pd.DataFrame, column: str) -> pd.Series:
    values = frame.get(column, pd.Series(np.nan, index=frame.index))
    return pd.to_numeric(
        values.astype(str).str.replace(",", "", regex=False).str.strip(),
        errors="coerce",
    )


def analysis_cases(frame: pd.DataFrame, disease: str) -> pd.Series:
    from case_counts import effective_cases, project_cases
    from incidence_settings import DEFAULTS, resolve_incidence
    baseline = resolve_incidence(disease, DEFAULTS)
    return pd.Series(
        [effective_cases(project_cases(row, baseline)) for row in frame.to_dict(orient="records")],
        index=frame.index, dtype="Int64",
    )


def eligible_effect_type(value: Any) -> bool:
    helper = getattr(meta_analysis, "is_eligible_effect_type", None)
    if callable(helper):
        return bool(helper(value))
    normalizer = getattr(meta_analysis, "normalize_effect_type", None)
    normalized = normalizer(value) if callable(normalizer) else str(value or "").upper()
    return str(normalized or "").upper() in {"OR", "RR", "IRR", "HR"}


def selected_summary_rows(payload: dict[str, Any], dietary: bool) -> pd.DataFrame:
    """The saved summary's pre-pooling selection, also used to audit dot counts."""
    from scripts.measurement import classified_rows
    frame = pd.DataFrame(classified_rows(payload.get("studies", [])))
    if frame.empty:
        return frame
    frame = meta_analysis.poolable_meta_analysis_rows(frame)
    if frame.empty:
        return frame
    from scripts.subexposure_views import selected_pooling_rows
    frame = pd.DataFrame(selected_pooling_rows(frame.to_dict(orient="records")))
    if frame.empty:
        return frame
    if dietary:
        measurement = frame.get(
            "exposure_measurement_type", pd.Series("", index=frame.index)
        ).fillna("").astype(str).str.strip().str.lower()
        frame = frame.loc[measurement.eq("dietary_intake")].copy()
    if frame.empty:
        return frame

    for column in (
        "Effect Size", "Lower CI", "Upper CI", "Cases", "Sample Size", "Estimated Cases"
    ):
        frame[column] = _numeric(frame, column)
    quality = frame.get("Quality Score", pd.Series("", index=frame.index)).fillna("").astype(str).str.strip().str.lower()
    effects = frame.get("Effect Type", pd.Series("", index=frame.index)).map(eligible_effect_type)
    return frame.loc[
        (frame["Effect Size"] > 0)
        & (frame["Lower CI"] > 0)
        & (frame["Upper CI"] > frame["Lower CI"])
        & effects
        & quality.isin({"good", "moderate"})
    ].copy()


def summarize_cache(path: Path, disease: str, exposure: str, dietary: bool, keep_latest_cohort: bool = False) -> dict[str, Any] | None:
    payload = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    if INCLUDE_PREPRINTS:
        from preprint_ui import compose_preprint_view
        mode=next((part for part in reversed(path.parts) if part in {"yes","no"}),"yes")
        rows,_=compose_preprint_view(payload.get("studies") or [],REPO_ROOT,True,selector={"source_repo":"metaHeart","disease":disease,"exposure":meta_analysis.get_canonical_name(exposure),"outcome":"Incidence","include_subexposures":mode,"source_variant":"combined","_cache_path":str(path.resolve().relative_to(REPO_ROOT.resolve()))},allow_additions=True)
        payload={**payload,"studies":rows}
    frame = pd.DataFrame(payload.get("studies", []))
    if frame.empty:
        return None
    frame = meta_analysis.filter_curated_meta_analysis_exclusions(
        frame, disease, exposure, "Incidence"
    )
    if frame.empty:
        return None
    payload = {**payload, "studies": frame.to_dict(orient="records")}
    evidence_records = int(len(frame))
    unique_articles = int(
        frame.get("PMID", pd.Series(index=frame.index, dtype=object))
        .fillna("").astype(str).replace({"": np.nan, "None": np.nan, "nan": np.nan})
        .nunique(dropna=True)
    )
    inherited_endpoint_records = int(
        frame.get("Disease Hierarchy Inherited", pd.Series(False, index=frame.index))
        .map(lambda value: str(value).strip().casefold() in {"true", "1", "yes"})
        .sum()
    )
    valid = selected_summary_rows(payload, dietary)
    if valid.empty:
        return None
    with latest_cohort_pooling(keep_latest_cohort) as cohort_context, warnings.catch_warnings(), redirect_stdout(io.StringIO()):
        warnings.simplefilter("ignore")
        result = meta_analysis.perform_meta_analysis(
            valid,
            disease,
            exposure,
            outcome="Incidence",
            exclude_meta=True,
            df_all=valid,
            generate_plots=False,
        )
    headline = result.get("headline") if isinstance(result, dict) else None
    if not isinstance(headline, dict) or headline.get("pooled_es") is None:
        return None
    if "rows" in cohort_context:
        valid = pd.DataFrame(cohort_context["rows"])
        if valid.empty:
            return None
    from case_counts import count
    sample_sizes = [count(row.get("Sample Size"), allow_zero=False) for row in valid.to_dict(orient="records")]
    case_counts = analysis_cases(valid, disease)
    return {
        "Exposure": exposure,
        "number studies": int(len(valid)),
        "Pooled RR": float(headline["pooled_es"]),
        "lower CI RR": float(headline["ci_low"]),
        "upper CI RR": float(headline["ci_upp"]),
        "lower PI RR": headline.get("pi_low"),
        "upper PI RR": headline.get("pi_upp"),
        "I^2 (%)": round(float(headline.get("i2") or 0), 1),
        "eggers p-value": headline.get("eggers_p"),
        "total N": sum(sample_sizes) if None not in sample_sizes else None,
        "total Cases": int(case_counts.sum()) if case_counts.notna().all() else None,
        "evidence records": evidence_records,
        "unique articles": unique_articles,
        "inherited endpoint records": inherited_endpoint_records,
        "category": exposure_category(exposure),
        "cohort_selection": cohort_context.get("audit", {}),
        **({"Preprint sources":sum(row.get("preprint_derived") is True for row in cohort_context.get("rows",[]))} if INCLUDE_PREPRINTS else {}),
    }


def inventory(cache_root: Path) -> dict[str, list[tuple[Path, str]]]:
    """Group non-empty incidence caches by canonical cardiovascular disease.

    The monthly pipeline retains the legacy ``cancer`` key for artifact
    compatibility, while newer MetaHeart caches may use ``disease``. Accepting
    both keeps old evidence usable and lets all 16 disease scopes coexist in
    one summary manifest.
    """

    grouped: dict[str, list[tuple[Path, str]]] = defaultdict(list)
    for path in sorted(cache_root.glob("*/*_incidence_true_all.json")):
        payload = json.loads(path.read_text(encoding="utf-8"))
        # Zero-inclusion authoritative caches are durable audit state, not
        # visible summary evidence.
        studies = payload.get("studies")
        if not isinstance(studies, list) or not studies:
            continue
        disease = str(payload.get("disease") or payload.get("cancer") or "").strip()
        if not disease:
            continue
        try:
            disease = str(resolve_disease(disease)["canonical_name"])
        except ValueError:
            # Keep the builder reusable for audited legacy caches. Localization
            # validation will still reject an unsupported visible label before
            # a translated PDF is rendered.
            pass
        grouped[disease].append((path, path.parent.name))
    return dict(grouped)


def _live_workbook_details(book, metadata, rows, context):
    settings = context["analysis_settings"]
    baseline = context["baseline"]
    for key, value in (
        ("Disease", context["label"]),
        ("Measurements", "Dietary intake or supplement" if context["dataset"] == "dietary" else "All measurements"),
        ("Sex", settings["sex"].title()),
        ("Starting age", settings["age"]),
        ("Years", settings["years"]),
        ("Baseline source", settings["baseline_source"]),
        ("Cumulative risk (%)", baseline.get("risk_percent")),
        ("Reference disease", baseline.get("source_disease")),
        ("Reference", baseline.get("source_citation")),
        ("Reference URL", baseline.get("source_url")),
        ("Reference measure", baseline.get("source_measure")),
        ("Include reviewed preprints", "Yes" if settings.get("include_preprints") else "No"),
        ("Snapshot", context.get("snapshot_id")),
        ("Evidence snapshot", context.get("source_snapshot_id")),
        ("Settings", context.get("settings_id")),
        ("Preprint manifest SHA-256", context.get("preprint_recovery_manifest_sha256")),
        ("Cases", "Reported counts take priority. Estimates use the selected baseline risk."),
        ("Blank totals", "At least one contributing estimate lacks a usable count."),
    ):
        metadata.append([key, value])
    metadata.column_dimensions["B"].width = 80
    audit = book.create_sheet("Source evidence")
    audit.append(["Rank by RR", "Exposure", "Group", "Estimates", "PMIDs", "Cohorts",
                  "Cache", "Cache SHA-256", "Source record numbers", "Effect IDs",
                  "Effect types", "Preprint sources", "Preprint details", "Derived confidence intervals",
                  "Combined sex estimates", "Provisional ChatGPT decisions"])
    def group(values):
        return json.dumps(values, ensure_ascii=False) if values else None

    for row in rows:
        source = row["source"]
        audit.append([row["rank"], row["label"], row["category"], source["n_evidence"],
                      group(source["evidence_pmids"]), group(source["cohort_names"]),
                      source["source_cache"], source["source_cache_sha256"],
                      group(source["source_record_numbers"]), group(source["source_effect_ids"]),
                      group(source["source_effect_types"]), row["Preprint sources"],
                      group(source["preprint_sources"]), group(source.get("derived_intervals")),
                      group([pair for pair in row["cohort_selection"].get("population_selection", {}).get("combined", [])
                             if pair.get("retained")]), group(source.get("provisional_chatgpt"))])
    audit.freeze_panes = "C2"
    audit.auto_filter.ref = audit.dimensions
    for cell in audit[1]:
        audit.column_dimensions[cell.column_letter].width = max(18, len(cell.value) + 4)
        cell.font = Font(bold=True)


def workbook(path: Path, rows: list[dict[str, Any]], *, context=None) -> None:
    export = pd.DataFrame(rows, columns=COLUMNS)
    export.to_excel(path, index=False)
    book = load_workbook(path)
    mode, settings = _render_settings(path, context)
    if settings.get("keep_latest_cohort"):
        cohort_info = book.create_sheet('Cohort selection')
        cohort_info.append(['Keep latest record from same cohort', 'Yes'])
        cohort_info.append(['Policy', 'Use the latest eligible publication for each identified cohort and comparison.'])
        cohort_info.append(['Uncertain publication order', 'Use the preferred eligible contrast and adjustment model to break ties.'])
        cohort_info.append(['Source evidence', 'All records remain saved in original caches.'])
        cohort_info.append([])
        cohort_info.append(['Exposure', 'Excluded PMID', 'Retained PMID', 'Cohort identifiers', 'Excluded publication interval', 'Reason'])
        for row in rows:
            for excluded in row.get('cohort_selection', {}).get('excluded', []):
                cohort_info.append([row['Exposure'], excluded.get('pmid'), excluded.get('retained_pmid'), '; '.join(excluded.get('cohort_ids', [])), ' to '.join(excluded.get('publication_date_interval', [])), excluded.get('reason')])
    if mode:
        metadata = book.create_sheet('Analysis mode')
        metadata.append(['Include subexposures', mode.title()])
        metadata.append(['Evidence rule', 'Transitive child evidence included' if mode == 'yes' else 'Direct exposure evidence only'])
        metadata.append(['Pooling rule', 'Eligible independent populations counted once'])
        metadata.column_dimensions['A'].width = 26
        metadata.column_dimensions['B'].width = 55
        if context is not None:
            _live_workbook_details(book, metadata, rows, context)
    sheet = book.active
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions
    sheet.sheet_view.showGridLines = False
    sheet.row_dimensions[1].height = 30
    widths = [28, 15, 13, 14, 14, 14, 14, 12, 16, 15, 15]
    for cell in sheet[1]:
        cell.fill = PatternFill("solid", fgColor="1A1A2E")
        cell.font = Font(color="FFFFFF", bold=True)
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    for index, width in enumerate(widths, start=1):
        sheet.column_dimensions[sheet.cell(1, index).column_letter].width = width
    for row in sheet.iter_rows(min_row=2):
        for index, cell in enumerate(row, start=1):
            if index in {2, 10, 11}:
                cell.number_format = "#,##0"
            elif index == 8:
                cell.number_format = "0.0"
            elif index == 9:
                cell.number_format = "0.0000"
            elif index > 2:
                cell.number_format = "0.00"
    book.save(path)


def forest_rows(rows: list[dict[str, Any]], direction: str) -> list[dict[str, Any]]:
    eligible = [
        row for row in rows
        if (row["number studies"] or 0) > 1
        and ((row["Pooled RR"] < 1) if direction == "protective" else (row["Pooled RR"] >= 1))
    ]
    order = list(CATEGORY_MEMBERS) + ["Other"]
    return sorted(
        eligible,
        key=lambda row: (
            order.index(row["category"]) if row["category"] in order else len(order),
            row["Pooled RR"],
        ),
    )


_ordered_plot_rows = forest_rows  # Compatibility for the offline refresh scripts.


def _forest_caption(
    direction: str,
    disease: str,
    locale: str,
    interval_truncated: bool = False,
    has_significant: bool = False,
) -> str:
    disease_text = disease_label(disease, locale)
    association_key = "inverse_caption" if direction == "protective" else "positive_caption"
    parts = [
        plot_text(association_key, locale, disease=disease_text),
        plot_text("pooled_marker_caption", locale),
        *([plot_text("significant_caption", locale)] if has_significant else []),
        plot_text("nonsignificant_caption", locale),
        plot_text("prediction_interval_caption", locale),
    ]
    if interval_truncated:
        parts.append(plot_text("interval_truncation_caption", locale))
    return " | ".join(parts)


def _draw_bounded_interval(
    axis: Any,
    low: Any,
    high: Any,
    y: float,
    x_min: float,
    x_max: float,
    *,
    color: str,
    linewidth: float,
    linestyle: str = "-",
    alpha: float = 1.0,
    zorder: float = 2.0,
) -> bool:
    """Draw an interval within a log axis and mark either truncated end."""
    try:
        low_value = float(low)
        high_value = float(high)
    except (TypeError, ValueError):
        return False
    if math.isnan(low_value) or math.isnan(high_value):
        return False
    extends_left = not math.isfinite(low_value) or low_value <= 0 or low_value < x_min
    extends_right = not math.isfinite(high_value) or high_value > x_max
    visible_low = x_min if extends_left else low_value
    visible_high = x_max if extends_right else high_value
    if visible_low <= visible_high:
        axis.plot(
            [visible_low, visible_high],
            [y, y],
            color=color,
            linewidth=linewidth,
            linestyle=linestyle,
            alpha=alpha,
            solid_capstyle="round",
            zorder=zorder,
        )
    marker_size = 22 if linewidth >= 1 else 12
    if extends_left:
        axis.scatter(
            x_min,
            y,
            s=marker_size,
            marker="<",
            color=color,
            alpha=alpha,
            linewidths=0,
            clip_on=False,
            zorder=zorder + 0.1,
        )
    if extends_right:
        axis.scatter(
            x_max,
            y,
            s=marker_size,
            marker=">",
            color=color,
            alpha=alpha,
            linewidths=0,
            clip_on=False,
            zorder=zorder + 0.1,
        )
    return extends_left or extends_right


def prediction_interval_bounds(row: dict[str, Any]) -> tuple[float, float] | None:
    """Return an estimable saved ratio PI, without deriving missing bounds."""
    try:
        low, high = float(row.get("lower PI RR")), float(row.get("upper PI RR"))
    except (TypeError, ValueError):
        return None
    if not (math.isfinite(low) and math.isfinite(high) and 0 < low <= high):
        return None
    return low, high


def _draw_prediction_interval(axis, row, y, x_min, x_max, *, color):
    """Separate the PI from the CI so coincident intervals remain visible."""
    bounds = prediction_interval_bounds(row)
    if bounds is None:
        return False
    pi_y = y + 0.20
    truncated = _draw_bounded_interval(
        axis, *bounds, pi_y, x_min, x_max, color=color,
        linewidth=1.1, linestyle="--", alpha=0.95, zorder=2.5,
    )
    for bound in bounds:
        if x_min <= bound <= x_max:
            axis.plot([bound, bound], [pi_y - 0.055, pi_y + 0.055],
                      color=color, linewidth=1.1, alpha=0.95, zorder=2.5)
    return truncated


def forest_plot(
    path: Path,
    rows: list[dict[str, Any]],
    disease: str,
    direction: str,
    dietary: bool,
    locale: str = "en",
    *, context=None,
) -> int:
    rows = forest_rows(rows, direction)
    if not rows:
        path.unlink(missing_ok=True)
        return 0
    display_rows: list[tuple[str, dict[str, Any] | None]] = []
    for category in dict.fromkeys(row["category"] for row in rows):
        display_rows.append((category, None))
        display_rows.extend((category, row) for row in rows if row["category"] == category)

    height = max(5.8, 0.38 * len(display_rows) + 3.0)
    family = font_family(locale)
    with plt.rc_context({
        "font.family": family,
        "axes.unicode_minus": False,
        "mathtext.fontset": "dejavusans",
    }):
        fig = plt.figure(figsize=(13.5, height))
        grid = GridSpec(
            1,
            2,
            figure=fig,
            width_ratios=[2.25, 1.0],
            wspace=0.02,
            left=0.025,
            right=0.985,
            top=0.90,
            bottom=min(0.24, max(0.12, 1.25 / height)),
        )
        table_ax = fig.add_subplot(grid[0, 0])
        forest_ax = fig.add_subplot(grid[0, 1])
        table_ax.set_xlim(0, 1)
        table_ax.set_ylim(len(display_rows) + 0.7, -1.2)
        forest_ax.set_ylim(len(display_rows) + 0.7, -1.2)
        table_ax.axis("off")
        forest_ax.set_xscale("log")
        _use_plain_log_ticks(forest_ax)
        prediction_bounds = [bounds for row in rows
                             if (bounds := prediction_interval_bounds(row)) is not None]
        low = min([float(row["lower CI RR"]) for row in rows]
                  + [bounds[0] for bounds in prediction_bounds])
        high = max([float(row["upper CI RR"]) for row in rows]
                   + [bounds[1] for bounds in prediction_bounds])
        x_min = max(0.05, 10 ** math.floor(math.log10(low)))
        x_max = min(20.0, 10 ** math.ceil(math.log10(high)))
        if x_min >= 1:
            x_min = 0.5
        if x_max <= 1:
            x_max = 2.0
        forest_ax.set_xlim(x_min, x_max)
        forest_ax.axvline(1, color="#1A1A2E", linestyle="--", linewidth=1)
        forest_ax.grid(axis="x", color="#D7DEE5", linestyle=":", linewidth=0.6)
        forest_ax.set_yticks([])
        forest_ax.set_xlabel(plot_text("pooled_rr", locale), fontweight="bold")
        for spine in ("top", "left", "right"):
            forest_ax.spines[spine].set_visible(False)

        headers = [
            (0.01, plot_text("exposure", locale)),
            (0.49, plot_text("number_of_studies", locale)),
            (0.62, plot_text("sample_size", locale)),
            (0.75, plot_text("cases", locale)),
            (0.98, plot_text("pooled_rr_ci", locale)),
        ]
        for x, label in headers:
            table_ax.text(
                x,
                -0.55,
                label,
                ha="right" if x > 0.8 else ("left" if x < 0.1 else "center"),
                va="center",
                color="white",
                fontweight="bold",
                fontsize=8.4,
            )
        table_ax.axhspan(-1.05, -0.05, color="#1A1A2E")
        forest_ax.axhspan(-1.05, -0.05, color="#1A1A2E")
        forest_ax.text(
            1,
            -0.55,
            plot_text("effect_size", locale),
            ha="center",
            va="center",
            color="white",
            fontweight="bold",
            fontsize=8.4,
        )

        interval_truncated = False
        for y, (category, row) in enumerate(display_rows, start=1):
            color = CATEGORY_COLORS.get(category, CATEGORY_COLORS["Other"])
            if row is None:
                table_ax.axhspan(y - 0.48, y + 0.48, color=color, alpha=0.16)
                forest_ax.axhspan(y - 0.48, y + 0.48, color=color, alpha=0.16)
                table_ax.text(
                    0.01,
                    y,
                    category_label(category, locale).upper(),
                    color=color,
                    fontweight="bold",
                    fontstyle="italic",
                    fontsize=8.2,
                    va="center",
                )
                continue
            if row.get("Preprint sources",0)>0:color="#000080"
            if y % 2 == 0:
                table_ax.axhspan(y - 0.48, y + 0.48, color="#F5F7FA")
                forest_ax.axhspan(y - 0.48, y + 0.48, color="#F5F7FA")
            table_ax.text(
                0.02,
                y,
                exposure_label(REPO_ROOT, row["Exposure"], locale)+(" [preprint]" if row.get("Preprint sources",0)>0 else ""),
                color=color,
                fontweight="bold",
                fontsize=8.3,
                va="center",
            )
            table_ax.text(0.49, y, f'{row["number studies"]:,}', ha="center", va="center", fontsize=8.0, color=color)
            for x, field in ((0.62, "total N"), (0.75, "total Cases")):
                value = row.get(field)
                text = "" if pd.isna(value) else f"{value:,.0f}"
                table_ax.text(x, y, text, ha="center", va="center", fontsize=8.0, color=color)
            table_ax.text(0.98, y, f'{row["Pooled RR"]:.2f} ({row["lower CI RR"]:.2f}-{row["upper CI RR"]:.2f})', ha="right", va="center", fontsize=8.0, color=color, fontstyle="italic")
            interval_truncated = _draw_prediction_interval(
                forest_ax, row, y, x_min, x_max, color=color,
            ) or interval_truncated
            interval_truncated = _draw_bounded_interval(
                forest_ax,
                row["lower CI RR"],
                row["upper CI RR"],
                y,
                x_min,
                x_max,
                color=color,
                linewidth=1.5,
                zorder=2.2,
            ) or interval_truncated
            significant = row["upper CI RR"] < 1 or row["lower CI RR"] > 1
            marker_size = 24 + row["number studies"] * 4
            if significant:
                forest_ax.scatter(row["Pooled RR"], y, s=marker_size * 1.7, marker="D", color="white", alpha=0.65, linewidths=0, zorder=3)
            forest_ax.scatter(
                row["Pooled RR"],
                y,
                s=marker_size,
                marker="D",
                color=color,
                alpha=1.0 if significant else 0.38,
                edgecolors="#CC0000" if significant else "none",
                linewidths=1.1 if significant else 0,
                zorder=4,
            )

        disease_text = disease_label(disease, locale)
        title_key = "protective_title" if direction == "protective" else "harmful_title"
        title = plot_text(title_key, locale, disease=disease_text)
        if dietary:
            title += "\n" + plot_text("dietary_subtitle", locale)
        fig.suptitle(title, fontsize=13, fontweight="bold", color="#1A1A2E", y=0.96)

        categories_present = list(dict.fromkeys(row["category"] for row in rows))
        legend_handles = [
            Line2D(
                [0],
                [0],
                marker="s",
                linestyle="none",
                markerfacecolor=CATEGORY_COLORS.get(category, CATEGORY_COLORS["Other"]),
                markeredgecolor="none",
                markersize=7,
                label=category_label(category, locale),
            )
            for category in categories_present
        ]
        fig.legend(
            handles=legend_handles,
            title=plot_text("exposure_group", locale),
            loc="lower center",
            bbox_to_anchor=(0.5, 0.052),
            ncol=min(5, max(1, len(legend_handles))),
            frameon=False,
            fontsize=7.3,
            title_fontsize=8.0,
            columnspacing=1.1,
            handletextpad=0.35,
        )
        fig.text(
            0.02,
            0.012,
            _forest_caption(direction, disease, locale, interval_truncated,
                            has_significant=any((row["upper CI RR"] < 1 or row["lower CI RR"] > 1)
                                                and x_min <= row["Pooled RR"] <= x_max for row in rows)),
            ha="left",
            va="bottom",
            fontsize=6.8,
            color="#607D8B",
            fontstyle="italic",
            wrap=True,
        )
        path.parent.mkdir(parents=True, exist_ok=True)
        draw_hierarchy_mode(fig, path, locale, context=context)
        fig.savefig(path, format="pdf", bbox_inches="tight", metadata={"CreationDate": None})
        plt.close(fig)
    return len(rows)


def _intersection_area(first: Bbox, second: Bbox) -> float:
    width = max(0.0, min(first.x1, second.x1) - max(first.x0, second.x0))
    height = max(0.0, min(first.y1, second.y1) - max(first.y0, second.y0))
    return width * height


def _close_label_candidates(
    point: tuple[float, float],
    width: float,
    height: float,
    marker_size: float,
    dpi: float,
) -> list[tuple[float, float, str, str, Bbox, float]]:
    """Return compact, line-free positions surrounding a scatter marker."""

    point_x, point_y = point
    point_to_pixel = dpi / 72.0
    marker_radius = math.sqrt(max(marker_size, 1.0)) / 2.0
    base_gap = marker_radius + 2.4
    angles = (
        0, 180, 90, 270, 45, 135, 315, 225,
        22.5, 157.5, 337.5, 202.5, 67.5, 112.5, 292.5, 247.5,
    )
    candidates = []
    distance = base_gap
    for angle in angles:
        radians = math.radians(angle)
        dx = distance * math.cos(radians)
        dy = distance * math.sin(radians)
        horizontal_alignment = "left" if dx > 1 else "right" if dx < -1 else "center"
        vertical_alignment = "bottom" if dy > 1 else "top" if dy < -1 else "center"
        anchor_x = point_x + dx * point_to_pixel
        anchor_y = point_y + dy * point_to_pixel
        if horizontal_alignment == "left":
            x0 = anchor_x
        elif horizontal_alignment == "right":
            x0 = anchor_x - width
        else:
            x0 = anchor_x - width / 2.0
        if vertical_alignment == "bottom":
            y0 = anchor_y
        elif vertical_alignment == "top":
            y0 = anchor_y - height
        else:
            y0 = anchor_y - height / 2.0
        candidates.append(
            (
                dx,
                dy,
                horizontal_alignment,
                vertical_alignment,
                Bbox.from_bounds(x0, y0, width, height),
                distance,
            )
        )
    return candidates


def _place_close_labels(fig: Any, ax: Any, labels: list[dict[str, Any]]) -> None:
    """Keep every exposure name at its marker's edge, even when labels overlap."""

    if not labels:
        return
    fig.canvas.draw()
    renderer = fig.canvas.get_renderer()
    axes_box = ax.get_window_extent(renderer=renderer)
    for label in labels:
        annotation = label["annotation"]
        bounds = annotation.get_window_extent(renderer=renderer)
        point = tuple(ax.transData.transform((label["x"], label["y"])))
        candidates = _close_label_candidates(
            point,
            max(bounds.width, 1.0),
            max(bounds.height, 1.0),
            label["marker_size"],
            fig.dpi,
        )
        # Change sides only to keep text inside the axes. Crowding must never
        # push a name away from its own dot or hide an exposure's label.
        placement = min(
            candidates,
            key=lambda candidate: max(
                0.0,
                candidate[4].width * candidate[4].height
                - _intersection_area(candidate[4], axes_box),
            ),
        )
        dx, dy, horizontal_alignment, vertical_alignment, _, _ = placement
        annotation.set_position((dx, dy))
        annotation.set_ha(horizontal_alignment)
        annotation.set_va(vertical_alignment)


def heterogeneity_rows(rows, kind):
    """Use the existing diagnostic eligibility without recomputing results."""
    eligible = []
    minimum_studies = 10 if kind == "egger" else 3
    for row in rows:
        try:
            heterogeneity = float(row["I^2 (%)"])
        except (KeyError, TypeError, ValueError):
            continue
        if (
            (row["number studies"] or 0) >= minimum_studies
            and math.isfinite(heterogeneity)
            and heterogeneity >= 0
        ):
            eligible.append(row)
    if kind == "egger":
        eligible = [row for row in eligible if row.get("eggers p-value") not in (None, 0) and 0 < float(row["eggers p-value"]) <= 1]
    return eligible if len(eligible) >= 2 else []


def heterogeneity_plot(
    path: Path,
    rows: list[dict[str, Any]],
    disease: str,
    kind: str,
    locale: str = "en",
    *, context=None,
) -> int:
    from scripts.diagnostic_style import finish_diagnostic, save_diagnostic
    eligible = heterogeneity_rows(rows, kind)
    if len(eligible) < 2:
        path.unlink(missing_ok=True)
        return 0

    family = font_family(locale)
    with plt.rc_context({
        "font.family": family,
        "axes.unicode_minus": False,
        "mathtext.fontset": "dejavusans",
    }):
        fig, ax = plt.subplots(figsize=(15, 15))
        x_values = [
            math.log10(float(row["eggers p-value"])) if kind == "egger" else float(row["Pooled RR"])
            for row in eligible
        ]
        labels = []
        for index, row in enumerate(eligible):
            category = row["category"]
            color = "#000080" if row.get("Preprint sources",0)>0 else CATEGORY_COLORS.get(category, CATEGORY_COLORS["Other"])
            x = x_values[index]
            y = float(row["I^2 (%)"])
            marker_size = 24 + 220 * row["number studies"] / max(r["number studies"] for r in eligible)
            ax.scatter(
                x,
                y,
                s=marker_size,
                color=color,
                alpha=0.85,
                edgecolors="none",
                linewidths=0.9,
                zorder=3,
            )
            labels.append({
                "x": x,
                "y": y,
                "marker_size": marker_size,
                "color": color,
                "text": exposure_label(REPO_ROOT, row["Exposure"], locale),
            })

        ax.set_ylim(0, 102)
        ax.set_ylabel(plot_text("heterogeneity_y", locale), fontweight="bold")
        ax.grid(color="#D7DEE5", linestyle=":", linewidth=0.7)
        disease_text = disease_label(disease, locale)
        if kind == "egger":
            ax.axvline(math.log10(0.05), color="#1A1A2E", linestyle="--", linewidth=1)
            x_min = min(x_values)
            x_max = max(x_values)
            padding = max(0.35, (x_max - x_min) * 0.28)
            ax.set_xlim(x_min - padding, x_max + padding)
            ax.set_xlabel(plot_text("egger_x", locale), fontweight="bold")
            title = plot_text("egger_heterogeneity_title", locale, disease=disease_text)
            caption = plot_text("egger_diagnostic_caption", locale)
        else:
            ax.axvline(1, color="#1A1A2E", linestyle="--", linewidth=1)
            ax.set_xscale("log")
            _use_plain_log_ticks(ax)
            ax.set_xlim(
                min(min(x_values) * 0.72, 0.82),
                max(max(x_values) * 1.38, 1.22),
            )
            ax.set_xlabel(plot_text("effect_heterogeneity_x", locale), fontweight="bold")
            title = plot_text("effect_heterogeneity_title", locale, disease=disease_text)
            caption = plot_text("effect_diagnostic_caption", locale)
        ax.set_title(title, fontweight="bold", fontsize=15, color="#1A1A2E", pad=14)
        ax.tick_params(axis="both", labelsize=10)
        for tick in (*ax.get_xticklabels(), *ax.get_yticklabels()):
            tick.set_fontweight("bold")
        for spine in ("top", "right"):
            ax.spines[spine].set_visible(False)
        fig.text(0.5, 0.022, caption, ha="center", va="bottom", fontsize=8.0, color="#607D8B", fontstyle="italic", wrap=True)
        fig.subplots_adjust(left=0.09, right=0.98, top=0.91, bottom=0.12)
        font_size = 10.5
        for label in labels:
            label["annotation"] = ax.annotate(
                label["text"],
                xy=(label["x"], label["y"]),
                xycoords="data",
                xytext=(0, 0),
                textcoords="offset points",
                ha="center",
                va="center",
                fontsize=font_size,
                fontweight="bold",
                color=label["color"],
                path_effects=[patheffects.withStroke(linewidth=2.5, foreground="white")],
                annotation_clip=True,
                zorder=4,
            )
        finish_diagnostic(fig, ax, labels)
        path.parent.mkdir(parents=True, exist_ok=True)
        draw_hierarchy_mode(fig, path, locale, context=context)
        save_diagnostic(fig, path)
        plt.close(fig)
    return len(eligible)


def _localized_plot_path(plot_root: Path, filename: str, locale: str) -> Path:
    return plot_root / filename if locale == "en" else plot_root / "locales" / locale / filename


def build(
    cache_root: Path,
    plot_root: Path,
    languages: tuple[str, ...] | None = None,
    only_scopes: set[str] | None = None,
    keep_latest_cohort: bool = False,
    include_preprints: bool = False,
) -> dict[str, Any]:
    global KEEP_LATEST_COHORT,INCLUDE_PREPRINTS
    INCLUDE_PREPRINTS=bool(include_preprints)
    if INCLUDE_PREPRINTS:
        from preprint_ui import preprint_variant_root
        from scripts.preprint_summary_paths import output_root
        plot_root=preprint_variant_root(output_root(REPO_ROOT,cache_root,plot_root),True)
    KEEP_LATEST_COHORT = bool(keep_latest_cohort)
    plot_root.mkdir(parents=True, exist_ok=True)
    prior_manifest = None
    if only_scopes is not None and (plot_root / "summary_manifest.json").exists():
        prior_manifest = json.loads(
            (plot_root / "summary_manifest.json").read_text(encoding="utf-8")
        )
    cache_inventory = inventory(cache_root)
    if INCLUDE_PREPRINTS:
        from preprint_ui import applicable_preprint_contexts
        mode=next((part for part in reversed(cache_root.parts) if part in {"yes","no"}),"yes")
        for context in applicable_preprint_contexts(REPO_ROOT,{"source_repo":"metaHeart","include_subexposures":mode}):
            selector=context["selector"];paths=context.get("source_cache_paths") or list(context.get("baseline_files") or {})
            source=next((REPO_ROOT/name for name in paths if name.endswith("_incidence_true_all.json")),None)
            if source is not None and (source,selector["exposure"]) not in cache_inventory.setdefault(selector["disease"],[]):cache_inventory[selector["disease"]].append((source,selector["exposure"]))
    if only_scopes is not None:
        wanted = {safe_component(scope) for scope in only_scopes}
        cache_inventory = {
            disease: caches for disease, caches in cache_inventory.items()
            if safe_component(disease) in wanted
        }
    languages = tuple(languages or supported_languages(REPO_ROOT))
    if "en" not in languages:
        languages = ("en", *languages)
    unsupported = set(languages).difference(supported_languages(REPO_ROOT))
    if unsupported:
        raise ValueError(f"Unsupported plot languages: {sorted(unsupported)}")
    all_exposures = {exposure for caches in cache_inventory.values() for _, exposure in caches}
    all_categories = {exposure_category(exposure) for exposure in all_exposures}
    validate_localizations(
        REPO_ROOT,
        exposures=all_exposures,
        diseases=cache_inventory,
        categories=all_categories,
        locales=languages,
    )
    manifest: dict[str, Any] = {
        "schema_version": 2,
        "keep_latest_cohort": KEEP_LATEST_COHORT,
        "cohort_selection_audits": [],
        "producing_code_sha256": {str(path.relative_to(REPO_ROOT)): hashlib.sha256(path.read_bytes()).hexdigest() for path in (Path(__file__), REPO_ROOT / "meta_analysis.py", REPO_ROOT / "cohort_pooling.py", REPO_ROOT / "cohort_identity.py")},
        "cohort_record_metadata_sha256": hashlib.sha256((REPO_ROOT / "data/cohort_record_metadata.json").read_bytes()).hexdigest() if (REPO_ROOT / "data/cohort_record_metadata.json").is_file() else None,
        "cohort_registry_sha256": hashlib.sha256((REPO_ROOT / "data/cohort_registry.json").read_bytes()).hexdigest() if (REPO_ROOT / "data/cohort_registry.json").is_file() else None,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "eligibility_note": "Good or Moderate JBI and an eligible ratio with usable uncertainty. Sample size is optional. Only the latest eligible publication per identified cohort contributes. Forest summaries require at least two studies per exposure.",
        "languages": list(languages),
        "scopes": dict((prior_manifest or {}).get("scopes", {})),
    }
    for disease, caches in sorted(cache_inventory.items()):
        scope_slug = safe_component(disease)
        datasets: dict[str, list[dict[str, Any]]] = {}
        workbook_entries = {}
        for name, dietary in (("combined", False), ("dietary", True)):
            rows = []
            for path, exposure in caches:
                try:
                    row = summarize_cache(path, disease, exposure, dietary, keep_latest_cohort=KEEP_LATEST_COHORT)
                except Exception as exc:
                    if INCLUDE_PREPRINTS:raise
                    print(f"Skipped {path}: {exc}", file=sys.stderr)
                    continue
                if row:
                    rows.append(row)
                    if KEEP_LATEST_COHORT:
                        manifest["cohort_selection_audits"].append({"disease": disease, "exposure": exposure, "dataset": name, "source_cache": str(path), **row.get("cohort_selection", {})})
            rows.sort(key=lambda row: row["Pooled RR"])
            datasets[name] = rows
            filename = f"exposures_meta_analysis_{scope_slug}_{name}.xlsx"
            workbook(plot_root / filename, rows)
            workbook_entries[name] = {"filename": filename, "available": bool(rows), "exposure_count": len(rows)}

        plots = {}
        for name, (dataset, direction, dietary) in FOREST_PLOTS.items():
            suffix = f"{scope_slug}_dietary" if dietary else scope_slug
            filename = f"forest_{direction}_{suffix}.pdf"
            localized_files = {}
            count = 0
            for locale in languages:
                target = _localized_plot_path(plot_root, filename, locale)
                locale_count = forest_plot(
                    target,
                    datasets[dataset],
                    disease,
                    direction,
                    dietary,
                    locale,
                )
                if locale_count:
                    localized_files[locale] = str(target.relative_to(plot_root))
                if locale == "en":
                    count = locale_count
            plots[name] = {
                "filename": filename,
                "available": count > 0,
                "exposure_count": count,
                "locales": localized_files,
            }
        for name, kind in DIAGNOSTIC_PLOTS.items():
            filename = f"plot_{'es' if kind == 'effect' else 'eggers'}_vs_heterogeneity_{scope_slug}.pdf"
            localized_files = {}
            count = 0
            for locale in languages:
                target = _localized_plot_path(plot_root, filename, locale)
                locale_count = heterogeneity_plot(
                    target,
                    datasets["combined"],
                    disease,
                    kind,
                    locale,
                )
                if locale_count:
                    localized_files[locale] = str(target.relative_to(plot_root))
                if locale == "en":
                    count = locale_count
            plots[name] = {
                "filename": filename,
                "available": count > 0,
                "exposure_count": count,
                "locales": localized_files,
            }

        manifest["scopes"][scope_slug] = {
            "label": disease,
            "cache_count": len(caches),
            "workbooks": workbook_entries,
            "plots": plots,
        }
    if INCLUDE_PREPRINTS:
        from preprint_ui import preprint_manifest_stamp
        manifest["include_preprints"]=True
        manifest["include_subexposures"]=next((part for part in reversed(cache_root.parts) if part in {"yes","no"}),"yes")
        manifest["preprint_recovery_manifest_sha256"]=preprint_manifest_stamp(REPO_ROOT)
    (plot_root / "summary_manifest.json").write_text(
        json.dumps(manifest, indent=2) + "\n", encoding="utf-8"
    )
    if INCLUDE_PREPRINTS:
        from preprint_ui import write_preprint_summary_seal
        namespace=next(parent for parent in (plot_root,*plot_root.parents) if parent.name=="preprints_included")
        write_preprint_summary_seal(namespace,REPO_ROOT,{relative:hashlib.sha256((REPO_ROOT/relative).read_bytes()).hexdigest() for relative in ('app.py', 'cvd_summary.py', 'incidence_settings.py', 'case_counts.py', 'effect_measure.py', 'meta_analysis.py', 'cohort_pooling.py', 'cohort_identity.py', 'scripts/build_summary_plots.py', 'scripts/interactive_plot_layout.py', 'scripts/plot_cvd_summary.py', 'scripts/preprint_summary_paths.py', 'scripts/subexposure_views.py', 'scripts/fair_quality_selection.py')})
    return manifest


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--cache-root", type=Path, default=REPO_ROOT / "Cached_results")
    parser.add_argument("--plot-root", type=Path, default=REPO_ROOT / "Plot")
    parser.add_argument("--include-preprints",action="store_true")
    parser.add_argument("--keep-latest-cohort", action="store_true", help="Write separate cohort_latest summaries using the latest publication per named cohort.")
    parser.add_argument(
        "--languages",
        nargs="+",
        choices=supported_languages(REPO_ROOT),
        help="Generate only these supported language variants (default: all).",
    )
    args = parser.parse_args()
    if args.include_preprints:
        if args.plot_root.resolve()==(REPO_ROOT/'Plot').resolve() or args.plot_root.resolve().is_relative_to(REPO_ROOT/'data/local_screening_views'):
            args.plot_root=REPO_ROOT/'Plot/preprint_recovery'
    if 'Subexposure_views' not in args.cache_root.parts:
        from scripts.subexposure_views import build_views, view_root
        if not args.keep_latest_cohort and not args.include_preprints:
            build_views(args.cache_root, generate_plots=True)
        summary = {}
        for mode in ('yes', 'no'):
            destination = args.plot_root / ('subexposures_' + mode)
            if args.keep_latest_cohort:
                destination = destination / 'cohort_latest'
            manifest = build(view_root(args.cache_root, mode == 'yes'), destination,
                             tuple(args.languages) if args.languages else None, keep_latest_cohort=args.keep_latest_cohort,include_preprints=args.include_preprints)
            manifest['include_subexposures'] = mode
            if args.include_preprints:
                from preprint_ui import preprint_variant_root
                destination=preprint_variant_root(destination,True)
            (destination / 'summary_manifest.json').write_text(json.dumps(manifest, indent=2) + '\n')
            summary[mode] = {'scopes': len(manifest['scopes']), 'plot_root': str(destination)}
        print(json.dumps(summary, indent=2))
        return 0
    manifest = build(
        args.cache_root,
        args.plot_root / "cohort_latest" if args.keep_latest_cohort else args.plot_root,
        tuple(args.languages) if args.languages else None,
        keep_latest_cohort=args.keep_latest_cohort,include_preprints=args.include_preprints,
    )
    print(json.dumps({
        "scopes": len(manifest["scopes"]),
        "combined_exposures": sum(scope["workbooks"]["combined"]["exposure_count"] for scope in manifest["scopes"].values()),
        "available_plots": sum(plot["available"] for scope in manifest["scopes"].values() for plot in scope["plots"].values()),
    }, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
