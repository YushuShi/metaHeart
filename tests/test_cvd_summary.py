"""Contract tests for the exposure-by-CVD summary matrices.

The fixtures deliberately contain only a few diseases and exposures.  They
exercise the public classification, selection, download, and vector-export
contracts without depending on the much larger checked-in evidence cache.
"""
from __future__ import annotations

import csv
import io
import math
import re
import sys
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

import pytest

import app as web
from cvd_summary import (
    COLORS,
    MIN_EVIDENCE,
    MIN_STUDIES,
    MIN_EXPOSURES,
    SummaryDataError,
    _pooled_estimate,
    _selected_records,
    as_csv,
    classify,
    exposure_labels,
    radius_px,
    select_matrix,
)
from scripts.exposure_taxonomy import CATEGORY_COLORS, exposure_category
from scripts.exposure_education import decorate_exposure_education_links
from scripts.plot_cvd_summary import build_figure, render_plot
from matplotlib import pyplot as plt


def estimate(
    rr=0.8,
    ci_low=0.7,
    ci_high=0.9,
    n_evidence=3,
    n_studies=2,
    **overrides,
):
    """Return one compact saved-summary estimate."""
    value = {
        "rr": rr,
        "ci_low": ci_low,
        "ci_high": ci_high,
        "n_evidence": n_evidence,
        "n_studies": n_studies,
        "n_selected": n_evidence,
        "source_count_mismatch": False,
        "evidence_pmids": [str(1000 + index) for index in range(n_studies or 0)],
        "pi_low": None,
        "pi_high": None,
        "i2": 12.5,
        "egger_p": 0.4,
        "baseline_risk": 0.1,
        "baseline_risk_percent": 10.0,
        "source_cache": "saved/source.json",
        "source_cache_sha256": "a" * 64,
        "source_record_numbers": [1, 2, 3],
        "source_effect_ids": ["effect-1", "effect-2", "effect-3"],
        "source_effect_types": ["RR"],
    }
    value.update(overrides)
    return value


@pytest.mark.parametrize(
    "saved, expected",
    [
        (None, (None, "missing")),
        (estimate(source_count_mismatch=True), (None, "source_count_mismatch")),
        (estimate(n_evidence=MIN_EVIDENCE - 1), (None, "insufficient_evidence")),
        (estimate(n_evidence=2, n_studies=2), ("lower_significant", None)),
        (estimate(n_evidence=2, n_studies=1), ("lower_significant", None)),
        (estimate(n_evidence=3, n_studies=1), ("lower_significant", None)),
        (estimate(n_studies=None), (None, "study_count_unavailable")),
        (estimate(n_studies=0), (None, "study_count_unavailable")),
        (estimate(n_studies=4), (None, "study_count_unavailable")),
        (estimate(rr=float("nan")), (None, "invalid_estimate")),
        (estimate(rr=0.8, ci_low=0.9, ci_high=1.1), (None, "invalid_estimate")),
        (estimate(rr=1.0, ci_low=0.8, ci_high=1.2), (None, "neutral")),
        (estimate(rr=0.8, ci_low=0.7, ci_high=1.0), ("lower", None)),
        (estimate(rr=0.8, ci_low=0.7, ci_high=0.99), ("lower_significant", None)),
        (estimate(rr=1.2, ci_low=1.0, ci_high=1.4), ("higher", None)),
        (estimate(rr=1.2, ci_low=1.01, ci_high=1.4), ("higher_significant", None)),
    ],
)
def test_classification_enforces_counts_valid_intervals_and_strict_ci_thresholds(saved, expected):
    assert classify(saved) == expected


def test_radius_uses_logarithmic_area_and_caps_at_one_hundred_studies():
    assert radius_px(None) == 0
    assert radius_px(0) == 0
    assert radius_px(1) == radius_px(2) == radius_px(3) == 4
    expected_area = 16 + 128 * math.log(10 / 3) / math.log(100 / 3)
    assert radius_px(10) ** 2 == pytest.approx(expected_area)
    assert radius_px(3) < radius_px(10) < radius_px(100)
    assert radius_px(100) == 12
    assert radius_px(1_000) == radius_px(100)


def test_olive_oil_uses_display_label_and_lipid_category_without_changing_its_id():
    assert exposure_labels()["olive_oil_intake"] == "Olive oil"
    assert exposure_category("olive_oil_intake") == "Fatty Acids & Lipids"
    assert exposure_category("olive_oil") == "Fatty Acids & Lipids"
    assert exposure_category("olive") == "Fruits & Vegetables"
    assert CATEGORY_COLORS[exposure_category("olive_oil_intake")] == "#B5001F"


def matrix_payload():
    """Build a matrix where only d1 passes the combined-view column rule."""
    exposures = [
        {"id": "e2", "label": "Exposure 2", "category": "Other", "color": "#555555"},
        {"id": "e4", "label": "Exposure 4", "category": "Other", "color": "#555555"},
        {"id": "e1", "label": "Exposure 1", "category": "Other", "color": "#555555"},
        {"id": "e3", "label": "Exposure 3", "category": "Other", "color": "#555555"},
        {"id": "e5", "label": "Excluded-disease only", "category": "Other", "color": "#555555"},
    ]
    diseases = [
        {"id": "d2", "label": "Disease 2", "parent": None, "baseline": {
            "available": True, "p0": .1, "risk_percent": 10, "source": "csv",
            "source_disease": "Disease 2", "age": 60, "years": 10, "sex": "both",
            "source_details": {"filename": "incidence.csv"}}},
        {"id": "d1", "label": "Disease 1", "parent": None, "baseline": {
            "available": True, "p0": .1, "risk_percent": 10, "source": "csv",
            "source_disease": "Disease 1", "age": 60, "years": 10, "sex": "both",
            "source_details": {"filename": "incidence.csv"}}},
        {"id": "d3", "label": "Disease 3", "parent": "Disease 1", "baseline": {
            "available": True, "p0": .1, "risk_percent": 10, "source": "csv",
            "source_disease": "Disease 3", "age": 60, "years": 10, "sex": "both",
            "source_details": {"filename": "incidence.csv"}}},
    ]
    results = [
        # Three eligible combined cells make d1 a matrix column.  e4 is retained
        # as a shared row because its dietary result is eligible.
        {"exposure_id": "e1", "disease_id": "d1", "combined": estimate(), "dietary": None},
        {"exposure_id": "e2", "disease_id": "d1", "combined": estimate(1.2, 1.05, 1.4), "dietary": None},
        {"exposure_id": "e3", "disease_id": "d1", "combined": estimate(0.8, 0.7, 1.0), "dietary": None},
        {"exposure_id": "e4", "disease_id": "d1", "combined": estimate(1.0, 0.9, 1.1),
         "dietary": estimate(1.1, 0.95, 1.3)},
        # Dietary results cannot independently admit a disease column.
        {"exposure_id": "e1", "disease_id": "d2", "combined": estimate(), "dietary": estimate()},
        {"exposure_id": "e2", "disease_id": "d2", "combined": estimate(), "dietary": estimate()},
        {"exposure_id": "e3", "disease_id": "d2", "combined": None, "dietary": estimate()},
        {"exposure_id": "e5", "disease_id": "d2", "combined": None, "dietary": estimate()},
        # A source-count mismatch is an omission and cannot satisfy the threshold.
        {"exposure_id": "e1", "disease_id": "d3", "combined": estimate(), "dietary": None},
        {"exposure_id": "e2", "disease_id": "d3", "combined": estimate(), "dietary": None},
        {"exposure_id": "e3", "disease_id": "d3",
         "combined": estimate(source_count_mismatch=True), "dietary": None},
    ]
    return {
        "schema_version": 2,
        "snapshot_id": "fixture-snapshot",
        "source_snapshot_id": "fixture-source",
        "settings_id": "fixture-settings",
        "generated_at": "2026-09-19T00:00:00Z",
        "include_subexposures": "yes",
        "effect_measure": "RR",
        "analysis_settings": {"baseline_source": "csv", "age": 60, "years": 10,
                              "sex": "both", "manual_risk_percent": None},
        "estimate_basis": "Request-time fixture estimates.",
        "policy": {
            "minimum_evidence": MIN_EVIDENCE,
            "minimum_studies": MIN_STUDIES,
            "minimum_combined_exposures": MIN_EXPOSURES,
            "study_count_basis": "Distinct PMIDs",
            "study_size_cap": 100,
        },
        "categories": [{"label": "Other", "color": "#555555"}],
        "exposures": exposures,
        "diseases": diseases,
        "results": results,
        "sources": [], "incidence_sources": [],
    }


def selected_payload():
    return select_matrix(deepcopy(matrix_payload()))


def test_matrix_columns_come_from_combined_results_and_rows_are_shared_between_views():
    payload = selected_payload()

    diseases = {disease["id"]: disease for disease in payload["diseases"]}
    assert diseases["d1"]["combined_exposures"] == MIN_EXPOSURES
    assert diseases["d1"]["in_matrix"] is True
    assert diseases["d2"]["combined_exposures"] == MIN_EXPOSURES - 1
    assert diseases["d2"]["in_matrix"] is False
    assert diseases["d3"]["combined_exposures"] == MIN_EXPOSURES - 1
    assert diseases["d3"]["in_matrix"] is False

    assert payload["matrix"] == {
        "disease_ids": ["d1"],
        "exposure_ids": ["e2", "e4", "e1", "e3"],
        "dot_counts": {"combined": 3, "dietary": 1},
    }

    pairs = {(pair["exposure_id"], pair["disease_id"]): pair for pair in payload["results"]}
    assert pairs[("e1", "d1")]["combined"]["direction"] == "lower_significant"
    assert pairs[("e1", "d1")]["combined"]["color"] == COLORS["lower_significant"]
    assert pairs[("e1", "d1")]["combined"]["radius_px"] == radius_px(2)
    assert pairs[("e4", "d1")]["combined"]["omission_reason"] == "neutral"
    assert pairs[("e3", "d3")]["combined"]["omission_reason"] == "source_count_mismatch"


def test_csv_is_long_form_and_keeps_unplotted_numeric_results_with_provenance():
    payload = selected_payload()
    rows = list(csv.DictReader(io.StringIO(as_csv(payload))))

    # Every non-null measurement is exported, including excluded diseases and
    # estimates omitted from the visual matrix.
    expected_rows = sum(pair[mode] is not None for pair in payload["results"] for mode in ("combined", "dietary"))
    assert len(rows) == expected_rows
    assert set(rows[0]) >= {
        "exposure", "category", "disease", "dataset", "rr", "ci_low", "ci_high",
        "n_studies", "n_evidence", "direction", "omission_reason", "disease_in_matrix",
        "evidence_pmids", "include_subexposures",
        "estimate_basis", "starting_age", "observation_years", "sex",
        "baseline_risk", "baseline_source_file", "source_cache", "source_cache_sha256",
        "source_record_numbers", "snapshot_id", "settings_id",
    }

    neutral = next(row for row in rows if row["exposure"] == "Exposure 4" and row["dataset"] == "combined")
    assert neutral["rr"] == "1.0"
    assert neutral["direction"] == ""
    assert neutral["omission_reason"] == "neutral"
    assert neutral["disease_in_matrix"] == "True"
    assert neutral["evidence_pmids"] == "1000;1001"
    assert neutral["source_cache"] == "saved/source.json"
    assert neutral["source_record_numbers"] == "1;2;3"
    assert neutral["starting_age"] == "60"
    assert neutral["observation_years"] == "10"
    assert neutral["sex"] == "both"
    assert neutral["estimate_basis"] == payload["estimate_basis"]

    excluded = next(row for row in rows if row["exposure"] == "Excluded-disease only")
    assert excluded["disease"] == "Disease 2"
    assert excluded["disease_in_matrix"] == "False"


def saved_ratio_rows(effect_type):
    values = ((2.0, 1.5, 2.6), (1.8, 1.3, 2.4), (2.2, 1.6, 3.0))
    return [{
        "Study": f"Study {index}", "PMID": str(2000 + index), "Effect ID": f"effect-{index}",
        "Effect Type": effect_type, "Effect Size": effect, "Lower CI": low, "Upper CI": high,
        "Quality Score": "Good", "exposure_measurement_type": "dietary_intake",
    } for index, (effect, low, high) in enumerate(values, 1)]


@pytest.mark.parametrize("effect_type", ["OR", "HR", "IRR"])
def test_exact_saved_rows_are_reconverted_and_repooled_for_the_active_baseline(effect_type):
    source = {"filename": "saved/context.json", "sha256": "f" * 64}
    rows = _selected_records(saved_ratio_rows(effect_type))
    low_risk = {"available": True, "p0": .1, "risk_percent": 10}
    high_risk = {"available": True, "p0": .5, "risk_percent": 50}

    low = _pooled_estimate(rows, "Cardiovascular disease", "Fixture", low_risk, source)
    high = _pooled_estimate(rows, "Cardiovascular disease", "Fixture", high_risk, source)

    assert low["rr"] > high["rr"]
    assert low["baseline_risk"] == .1
    assert high["baseline_risk"] == .5
    assert low["source_record_numbers"] == [1, 2, 3]
    assert low["source_effect_types"] == [effect_type]
    assert low["n_evidence"] == 3
    assert low["n_studies"] == 3


def test_rr_rows_are_invariant_to_baseline_while_retaining_settings_provenance():
    source = {"filename": "saved/context.json", "sha256": "f" * 64}
    rows = _selected_records(saved_ratio_rows("RR"))
    estimates = [
        _pooled_estimate(rows, "Cardiovascular disease", "Fixture",
                         {"available": True, "p0": risk, "risk_percent": risk * 100}, source)
        for risk in (.1, .5)
    ]
    assert [(item["rr"], item["ci_low"], item["ci_high"]) for item in estimates] == [
        (estimates[0]["rr"], estimates[0]["ci_low"], estimates[0]["ci_high"]),
    ] * 2
    assert [item["baseline_risk"] for item in estimates] == [.1, .5]


@pytest.fixture
def client():
    previous = web.app.config["TESTING"]
    web.app.config.update(TESTING=True)
    try:
        yield web.app.test_client()
    finally:
        web.app.config.update(TESTING=previous)


def test_summary_page_exposes_matrix_controls_downloads_and_selected_subexposure_mode(client):
    response = client.get("/summary-across-cvds?include_subexposures=no")
    html = response.get_data(as_text=True)

    assert response.status_code == 200
    assert '<main class="cvd-main" id="cvd-summary"' in html
    assert 'data-subexposures="no"' in html
    assert '/api/summary-across-cvds?include_subexposures=no' in html
    assert '/summary-across-cvds/downloads/csv?include_subexposures=no' in html
    assert 'data-measurement="combined"' in html
    assert 'data-measurement="dietary"' in html
    assert 'aria-label="Exposure by CVD dot plot"' in html
    assert 'Summary across CVS' in html
    assert "Dots require at least 2 evidence estimates, which may come from one paper." in html
    assert 'starting age 60 over 10 years' not in html
    assert 'data-cvd-download' in html


def test_api_and_data_downloads_share_the_exact_snapshot(client):
    payload = selected_payload()
    with patch("app.current_cvd_summary", return_value=payload) as load:
        api = client.get("/api/summary-across-cvds?include_subexposures=yes")
        json_download = client.get("/summary-across-cvds/downloads/json")
        csv_download = client.get("/summary-across-cvds/downloads/csv")

    assert load.call_count == 3
    assert api.status_code == 200
    decorated = decorate_exposure_education_links(payload, "en")
    assert api.get_json() == decorated
    assert all("education_link" in exposure for exposure in api.get_json()["exposures"])
    assert api.headers["Cache-Control"].startswith("no-store")

    assert json_download.status_code == 200
    assert json_download.get_json() == decorated
    assert json_download.headers["Content-Disposition"] == (
        'attachment; filename="metaheart_across_cvds_both_age60_10y_subexposures_yes.json"'
    )
    assert csv_download.status_code == 200
    assert csv_download.mimetype == "text/csv"
    assert csv_download.get_data(as_text=True) == as_csv(payload)
    assert csv_download.headers["Content-Disposition"] == (
        'attachment; filename="metaheart_across_cvds_both_age60_10y_subexposures_yes.csv"'
    )


def test_api_normalizes_explicit_settings_before_building_the_snapshot(client):
    payload = selected_payload()
    with patch("app.current_cvd_summary", return_value=payload) as load:
        response = client.get(
            "/api/summary-across-cvds?baseline_source=manual&manual_risk_percent=7.5"
            "&age=65&years=15&sex=female&include_subexposures=no"
        )

    assert response.status_code == 200
    settings = load.call_args.args[0]
    assert settings == {"baseline_source": "manual", "manual_risk_percent": 7.5,
                        "age": 65, "years": 15, "sex": "female", "keep_latest_cohort": True,"include_preprints":False}


def test_api_rejects_an_unsupported_education_link_language_without_loading_evidence(client):
    with patch("app.current_cvd_summary") as load:
        response = client.get("/api/summary-across-cvds?lang=fr")

    assert response.status_code == 400
    assert response.get_json() == {"error": "Unsupported education-link language."}
    load.assert_not_called()


def test_api_returns_json_when_summary_code_raises_an_unexpected_error(client):
    with patch("app.current_cvd_summary", side_effect=RuntimeError("unexpected")):
        response = client.get("/api/summary-across-cvds")

    assert response.status_code == 500
    assert response.is_json
    assert response.get_json() == {
        "error": "The summary service encountered an unexpected error. Please reload the page and try again."
    }


def test_api_returns_json_when_education_module_is_missing(client):
    with patch.dict(sys.modules, {"scripts.exposure_education": None}):
        response = client.get("/api/summary-across-cvds")

    assert response.status_code == 503
    assert response.is_json
    assert response.get_json() == {
        "error": "The summary service is temporarily unavailable. Please reload the page after the application restarts."
    }


@pytest.mark.parametrize("query", [
    "sex=unknown", "age=61", "years=11",
    "baseline_source=manual", "baseline_source=manual&manual_risk_percent=100",
])
def test_invalid_summary_settings_return_400_without_loading_evidence(client, query):
    with patch("app.current_cvd_summary") as load:
        response = client.get(f"/api/summary-across-cvds?{query}")
    assert response.status_code == 400
    assert response.get_json()["error"]
    load.assert_not_called()


def test_browser_sends_settings_refreshes_and_updates_all_download_urls():
    script = (web.BASE_DIR and (Path(web.BASE_DIR) / "static" / "cvd-summary.js")).read_text()
    assert "window.AnalysisSettings?.get?.()" in script
    assert "window.addEventListener('analysissettingschange', loadSummary)" in script
    assert "for (const field of ['baseline_source', 'age', 'years', 'sex', 'manual_risk_percent', 'keep_latest_cohort','include_preprints'])" in script
    assert "root.querySelectorAll('a[data-cvd-download]')" in script
    assert "signal: activeRequest.signal, cache: 'no-store'" in script
    assert "window.MetaHeartI18n?.getLanguage?.()" in script
    assert "education_link" in script
    assert "cvd-exposure-education-link" in script
    assert "target = '_blank'" in script
    assert "rel = 'noopener noreferrer'" in script
    assert "content-type" in script
    assert "settingsReady = true" in script
    assert "requestLocale !== language" in script
    assert "requestLocale = window.MetaHeartI18n?.getLanguage?.() || 'en'" in script
    assert "const payload = await jsonResponse(response)" in script


@pytest.mark.parametrize(
    "url, status, message",
    [
        ("/summary-across-cvds/downloads/xml", 404, "Summary download not found."),
        ("/summary-across-cvds/plots/unknown.svg", 404, "Summary plot not found."),
        ("/summary-across-cvds/plots/combined.png", 404, "Summary plot not found."),
        ("/summary-across-cvds/plots/combined.svg?lang=../../en", 400, "Unsupported plot language."),
    ],
)
def test_invalid_download_and_plot_parameters_are_rejected_before_loading_data(client, url, status, message):
    with patch("app.current_cvd_summary") as load:
        response = client.get(url)
    assert response.status_code == status
    assert response.get_json() == {"error": message}
    load.assert_not_called()


@pytest.mark.parametrize(
    "failure",
    [
        SummaryDataError("declared workbook is missing"),
        SummaryDataError("source evidence cache is missing"),
        OSError("unreadable workbook"),
        ValueError("malformed saved data"),
    ],
)
def test_saved_data_failures_return_sanitized_retryable_response(client, failure):
    with patch("app.current_cvd_summary", side_effect=failure):
        response = client.get("/api/summary-across-cvds")

    assert response.status_code == 503
    assert response.get_json() == {
        "error": "The saved summary data could not be loaded. Please retry after the summary tables are rebuilt."
    }
    assert str(failure) not in response.get_data(as_text=True)


def test_data_failure_is_propagated_by_download_and_plot_routes(client):
    failure = SummaryDataError("missing cache packet")
    with patch("app.current_cvd_summary", side_effect=failure):
        for url in (
            "/summary-across-cvds/downloads/csv",
            "/summary-across-cvds/plots/combined.svg",
        ):
            response = client.get(url)
            assert response.status_code == 503
            assert "could not be loaded" in response.get_json()["error"]


def test_plot_route_rejects_an_empty_matrix_without_rendering(client):
    payload = selected_payload()
    payload["matrix"]["exposure_ids"] = []
    with (
        patch("app.current_cvd_summary", return_value=payload),
        patch("scripts.plot_cvd_summary.render_plot") as render,
    ):
        response = client.get("/summary-across-cvds/plots/combined.svg")

    assert response.status_code == 404
    assert response.get_json() == {"error": "No eligible exposure estimates are available for this matrix."}
    render.assert_not_called()


@pytest.mark.parametrize(
    "dataset, format, language, content, mimetype",
    [
        ("combined", "svg", "zh-CN", b"<svg id='fixture'/>", "image/svg+xml"),
        ("dietary", "pdf", "en", b"%PDF-fixture", "application/pdf"),
    ],
)
def test_plot_route_returns_requested_vector_export_with_a_safe_filename(
    client, dataset, format, language, content, mimetype
):
    payload = selected_payload()
    with (
        patch("app.current_cvd_summary", return_value=payload),
        patch("scripts.plot_cvd_summary.render_plot", return_value=content) as render,
    ):
        response = client.get(f"/summary-across-cvds/plots/{dataset}.{format}?lang={language}")

    assert response.status_code == 200
    assert response.data == content
    assert response.mimetype == mimetype
    assert response.headers["Content-Language"] == language
    assert response.headers["Cache-Control"].startswith("no-store")
    assert response.headers["Content-Disposition"] == (
        f'attachment; filename="metaheart_across_cvds_{dataset}_both_age60_10y_subexposures_yes_{language}.{format}"'
    )
    render.assert_called_once_with(
        decorate_exposure_education_links(payload, language), dataset, format, language
    )


def test_svg_export_contains_exactly_the_classified_combined_cells():
    payload = selected_payload()
    content = render_plot(payload, "combined", "svg", "en")

    assert b"<svg" in content
    assert content.count(b'id="cell-') == payload["matrix"]["dot_counts"]["combined"]
    assert b'id="cell-e1-d1"' in content
    assert b'id="cell-e2-d1"' in content
    assert b'id="cell-e3-d1"' in content
    assert b'id="cell-e4-d1"' not in content  # neutral in the combined view
    assert b'At least 2 exact saved evidence estimates per dot.' in content
    assert b'Request-time RR pooling' in content
    assert b'starting age 60' in content
    assert b'disease-specific incidence tables' in content


@pytest.mark.parametrize(
    "language, rotation, alignment, translated_label",
    [
        ("en", 55.0, "left", "Cardiovascular disease"),
        ("zh-CN", 305.0, "right", "心血管疾病"),
        ("zh-TW", 305.0, "right", "心血管疾病"),
        ("ko", 305.0, "right", "심혈관질환"),
    ],
)
def test_exported_disease_scope_labels_read_top_to_bottom_for_cjk(
    language, rotation, alignment, translated_label
):
    payload = selected_payload()
    next(disease for disease in payload["diseases"] if disease["id"] == "d1")["label"] = (
        "Cardiovascular disease"
    )
    ids = set(payload["matrix"]["exposure_ids"])
    rows = [exposure for exposure in payload["exposures"] if exposure["id"] in ids]
    figure = build_figure(payload, "combined", rows, language)
    try:
        label = figure.axes[0].get_xticklabels()[0]
        assert label.get_text() == translated_label
        assert label.get_rotation() == rotation
        assert label.get_ha() == alignment
    finally:
        plt.close(figure)


def test_browser_cjk_disease_scope_labels_read_top_to_bottom():
    root = Path(web.BASE_DIR)
    stylesheet = (root / "static" / "cvd-summary.css").read_text()
    template = (root / "templates" / "summary_across_cvds.html").read_text()

    rule = re.search(
        r"html:lang\(zh\).*?html:lang\(ko\).*?\{(?P<body>[^}]+)\}",
        stylesheet,
        re.DOTALL,
    )
    assert rule
    assert "transform: none" in rule.group("body")
    assert "text-orientation: upright" in rule.group("body")
    assert "cvd-summary.css') }}?v=3" in template


def test_pdf_export_is_a_single_valid_page_for_the_compact_fixture():
    content = render_plot(selected_payload(), "dietary", "pdf", "en")

    assert content.startswith(b"%PDF-")
    assert content.rstrip().endswith(b"%%EOF")
    assert len(re.findall(rb"/Type\s*/Page\b", content)) == 1


@pytest.mark.parametrize("dataset, format", [("unknown", "svg"), ("combined", "png")])
def test_vector_renderer_rejects_unsupported_parameters(dataset, format):
    with pytest.raises(ValueError, match="Unsupported matrix export"):
        render_plot(selected_payload(), dataset, format)


@pytest.mark.parametrize("dataset", ["combined", "dietary"])
@pytest.mark.parametrize("paper_count", [1, 2])
def test_matrix_and_vector_export_admit_two_estimates_from_one_or_two_papers(dataset, paper_count):
    payload = matrix_payload()
    pair = next(item for item in payload["results"] if item["exposure_id"] == "e4")
    pair[dataset] = estimate(n_evidence=2, n_studies=paper_count)
    selected = select_matrix(payload)
    assert pair[dataset]["direction"] == "lower_significant"
    assert b'id="cell-e4-d1"' in render_plot(selected, dataset, "svg", "en")

    pair[dataset] = estimate(n_evidence=1, n_studies=1)
    selected = select_matrix(payload)
    assert pair[dataset]["direction"] is None
    assert pair[dataset]["omission_reason"] == "insufficient_evidence"
    assert b'id="cell-e4-d1"' not in render_plot(selected, dataset, "svg", "en")


@pytest.mark.parametrize("paper_count", [1, 2])
def test_overlapping_estimates_from_one_paper_count_once(paper_count):
    source = {"filename": "saved/context.json", "sha256": "f" * 64}
    baseline = {"available": True, "p0": .1, "risk_percent": 10}
    rows = saved_ratio_rows("RR")[:2]
    if paper_count == 1:
        rows[1]["PMID"] = rows[0]["PMID"]
    eligible = _pooled_estimate(_selected_records(rows), "Cardiovascular disease", "Fixture", baseline, source)
    assert eligible["n_evidence"] == paper_count
    assert eligible["n_studies"] == paper_count
    assert (classify(eligible)[0] is not None) == (paper_count == 2)


def test_latest_cohort_dot_pooling_retains_distinct_numbered_rounds():
    rows = [
        {'PMID': '1', 'Cohort Name': 'NHS II', 'Publication Date': '2010-01-01',
         'Effect Type': 'RR', 'Effect Size': .7, 'Lower CI': .5, 'Upper CI': .9, '_source_record_number': 1},
        {'PMID': '2', 'Cohort Name': "Nurses' Health Study II", 'Publication Date': '2020-01-01',
         'Effect Type': 'RR', 'Effect Size': 1.5, 'Lower CI': 1.1, 'Upper CI': 2, '_source_record_number': 2},
        {'PMID': '3', 'Cohort Name': 'NHS III', 'Publication Date': '2015-01-01',
         'Effect Type': 'RR', 'Effect Size': 1.3, 'Lower CI': 1.1, 'Upper CI': 1.8, '_source_record_number': 3},
    ]
    before = deepcopy(rows)
    source = {'filename': 'fixture.json', 'sha256': '0' * 64}
    baseline = {'available': True, 'p0': .1, 'risk_percent': 10}
    with patch('cvd_summary._eligible_pool_rows', side_effect=lambda values, *args: values):
        all_rows = _pooled_estimate(rows, 'CVD', 'X', baseline, source)
        latest = _pooled_estimate(rows, 'CVD', 'X', baseline, source, True)
    assert all_rows['n_evidence'] == 2
    assert latest['evidence_pmids'] == ['2', '3']
    assert latest['source_record_numbers'] == [2, 3]
    assert latest['rr'] == all_rows['rr']
    assert latest['cohort_selection']['excluded_rows'] == 1
    assert rows == before
