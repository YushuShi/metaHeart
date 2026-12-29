import copy
import json
from io import BytesIO
from unittest.mock import patch

import pytest
from openpyxl import load_workbook

import summary_projection as projection
from incidence_settings import DEFAULTS, resolve_incidence
from scripts import build_summary_plots as plots


DISEASE = "Cardiovascular disease"
SCOPE = "cardiovascular_disease"


def estimate(rr, studies=10, **kwargs):
    return {
        "rr": rr, "ci_low": rr - .15, "ci_high": rr + .15,
        "pi_low": rr - .25, "pi_high": rr + .25, "i2": 30, "egger_p": .12,
        "n_evidence": studies, "n_studies": studies, "total_n": 200, "total_cases": 0,
        "cohort_selection": {"excluded": [{"pmid": "246", "retained_pmid": "999"}]},
        "source_cache": "evidence.json", "source_cache_sha256": "digest",
        "source_record_numbers": [2, 8], "source_effect_ids": ["effect-A", "effect-B"],
        "evidence_pmids": ["999", "998"], **kwargs,
    }


def payload():
    return {
        "analysis_settings": {**DEFAULTS, "include_preprints": True, "sex": "female"},
        "include_subexposures": "no", "snapshot_id": "snap",
        "diseases": [{"id": "d1", "label": DISEASE, "baseline": {"risk_percent": 12.5}},
                     {"id": "d2", "label": "Stroke"}, {"id": "d3", "label": "Heart failure"}],
        "exposures": [{"id": name, "label": name.title(), "category": "Other"}
                      for name in ("coffee", "alcohol", "tea")],
        "matrix": {"disease_ids": []},
        "results": [
            {"disease_id": "d1", "exposure_id": "coffee", "combined": estimate(1.2),
             "dietary": estimate(.7, studies=1)},
            {"disease_id": "d1", "exposure_id": "alcohol",
             "combined": estimate(.8, total_n=None, total_cases=None,
                                  preprint_sources=[{"pmid": "999", "source": "preprint"}]),
             "dietary": estimate(.85, studies=2)},
            {"disease_id": "d1", "exposure_id": "tea", "combined": estimate(1, studies=1)},
            {"disease_id": "d2", "exposure_id": "tea", "combined": estimate(.9, n_studies=None)},
        ],
    }


def test_scope_uses_single_disease_without_matrix_omissions():
    source = payload()
    before = copy.deepcopy(source)
    scope = projection.scope_for(source, SCOPE)
    assert scope["label"] == DISEASE and scope["cache_count"] == 3
    assert scope["workbooks"]["combined"]["exposure_count"] == 3
    assert scope["workbooks"]["dietary"]["exposure_count"] == 2
    assert scope["plots"]["forest-protective-dietary"]["exposure_count"] == 1
    assert not scope["plots"]["forest-harmful-dietary"]["available"]
    assert scope["plots"]["effect-heterogeneity"]["exposure_count"] == 2
    assert scope["plots"]["egger-heterogeneity"]["exposure_count"] == 2
    assert scope["plots"]["forest-protective"]["locales"]["nl"].startswith("locales/nl/")
    assert [(r["rank"], r["Exposure"]) for r in scope["_datasets"]["combined"]] == [
        (1, "alcohol"), (2, "tea"), (3, "coffee")]
    assert source == before
    assert projection.scope_for(source, "heart_failure") is None
    assert projection.scope_for(source, "../unknown") is None
    other = projection.scope_for(source, "stroke")
    assert not any(plot["available"] for plot in other["plots"].values())
    assert not other["workbooks"]["dietary"]["available"]
    with pytest.raises(ValueError):
        projection.render(other, "dietary", workbook=True)
    with pytest.raises(ValueError):
        projection.render(scope, "forest-protective", "unsupported")


def test_workbook_uses_requested_settings_and_selected_sources():
    scope = projection.scope_for(payload(), SCOPE)
    with patch.object(plots, "KEEP_LATEST_COHORT", False), patch.object(plots, "INCLUDE_PREPRINTS", False):
        data = projection.render(scope, "combined", workbook=True)
        assert not plots.KEEP_LATEST_COHORT and not plots.INCLUDE_PREPRINTS
    book = load_workbook(BytesIO(data))
    assert book.active["A2"].value == "alcohol"
    assert book.active["J2"].value is None and book.active["K2"].value is None
    assert book.active["J3"].value == 200 and book.active["K3"].value == 0
    settings = dict(book["Analysis mode"].values)
    assert settings["Include subexposures"] == "No"
    assert settings["Include reviewed preprints"] == "Yes"
    assert settings["Sex"] == "Female" and settings["Cumulative risk (%)"] == 12.5
    assert settings["Snapshot"] == "snap"
    assert any(row[1:3] == ("246", "999") for row in book["Cohort selection"].values)
    header, first, *_ = book["Source evidence"].values
    audit = dict(zip(header, first))
    assert audit["Rank by RR"] == 1 and audit["Cache SHA-256"] == "digest"
    assert json.loads(audit["Source record numbers"]) == [2, 8]
    assert json.loads(audit["Preprint details"])[0]["pmid"] == "999"
    assert audit["Preprint sources"] == 1
    book.close()


def test_pdfs_are_request_specific_cached_and_temporary():
    scope = projection.scope_for(payload(), SCOPE)
    projection._render.cache_clear()
    with patch.object(plots, "forest_plot", wraps=plots.forest_plot) as draw:
        first = projection.render(scope, "forest-protective")
        assert first.startswith(b"%PDF")
        assert projection.render(scope, "forest-protective") == first
        assert draw.call_count == 1 and not draw.call_args.args[0].parent.exists()
        scope["include_subexposures"] = "yes"
        scope["analysis_settings"]["sex"] = "both"
        assert projection.render(scope, "forest-protective") != first
        assert draw.call_count == 2
        assert projection.render(scope, "forest-protective-dietary", "nl").startswith(b"%PDF")
    assert projection.render(scope, "effect-heterogeneity").startswith(b"%PDF")
    assert projection._render.cache_info().maxsize == 16


def test_offline_count_totals_do_not_reuse_legacy_estimates(tmp_path):
    rows = [
        {"PMID": str(index), "Study": f"Source {index}", "Effect ID": f"E{index}",
         "Quality Score": "Good", "Effect Type": "RR", "Effect Size": rr,
         "Lower CI": rr - .15, "Upper CI": rr + .15, "Sample Size": size,
         "Cases": cases, "Estimated Cases": 900}
        for index, (rr, size, cases) in enumerate(((.9, 1000, 0), (.8, None, None)), 1)
    ]
    path = tmp_path / "cache.json"
    path.write_text(json.dumps({"studies": rows}))
    summary = plots.summarize_cache(path, DISEASE, "coffee", False, True)
    assert summary["number studies"] == 2
    assert summary["total N"] is None and summary["total Cases"] is None
    rows[1]["Sample Size"] = 1000
    path.write_text(json.dumps({"studies": rows}))
    summary = plots.summarize_cache(path, DISEASE, "coffee", False, True)
    assert summary["total N"] == 2000
    assert summary["total Cases"] == round(1000 * resolve_incidence(DISEASE, DEFAULTS)["p0"])
