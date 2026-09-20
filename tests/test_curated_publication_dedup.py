import json
from pathlib import Path
from unittest.mock import patch

import pandas as pd

import meta_analysis
from scripts import (
    apply_curator_publication_dedup,
    build_summary_plots,
    monthly_evidence_update,
)


def test_curated_exclusions_support_multiple_contexts_and_inherited_rows(tmp_path):
    decisions = {
        "37162926": {
            "curated_exclusion": {
                "excluded_from_meta_analysis": True,
                "rules": [
                    {
                        "context": "cardiovascular_disease_non_nutritive_sweetener_intake_incidence",
                        "sample_size": 105148,
                        "effect_type": "HR",
                        "effect_size": 1.03,
                    },
                    {
                        "context": "cardiovascular_disease_sugar_sweetened_beverage_intake_incidence",
                        "sample_size": 105148,
                        "effect_type": "HR",
                        "effect_size": 1.21,
                    },
                ],
            }
        }
    }
    (tmp_path / "verifications.json").write_text(json.dumps(decisions))
    frame = pd.DataFrame(
        [
            {
                "PMID": "37162926",
                "Direct Disease": "Cardiovascular disease",
                "Direct Exposure": "Non-nutritive sweetener intake",
                "Sample Size": 105148,
                "Effect Type": "HR",
                "Effect Size": 1.03,
            },
            {
                "PMID": "38185281",
                "Direct Disease": "Cardiovascular disease",
                "Direct Exposure": "Non-nutritive sweetener intake",
                "Sample Size": 105148,
                "Effect Type": "HR",
                "Effect Size": 1.03,
            },
            {
                "PMID": "37162926",
                "Direct Disease": "Cardiovascular disease",
                "Direct Exposure": "Non-nutritive sweetener intake",
                "Sample Size": 105148,
                "Effect Type": "HR",
                "Effect Size": 1.2,
            },
        ]
    )

    meta_analysis.curated_meta_analysis_exclusions.cache_clear()
    with patch.object(meta_analysis, "DATA_DIR", str(tmp_path)):
        filtered = meta_analysis.filter_curated_meta_analysis_exclusions(
            frame,
            "Cardiovascular disease",
            "Artificial sweeteners",
        )
    meta_analysis.curated_meta_analysis_exclusions.cache_clear()

    assert filtered["PMID"].tolist() == ["38185281", "37162926"]


def test_legacy_single_context_curator_entry_remains_supported(tmp_path):
    (tmp_path / "verifications.json").write_text(json.dumps({
        "legacy": {
            "curated_exclusion": {
                "excluded_from_meta_analysis": True,
                "context": "stroke_alcohol_incidence",
            }
        }
    }))
    meta_analysis.curated_meta_analysis_exclusions.cache_clear()
    with patch.object(meta_analysis, "DATA_DIR", str(tmp_path)):
        assert meta_analysis.is_curated_meta_analysis_exclusion(
            "legacy", "Stroke", "Alcohol"
        )
    meta_analysis.curated_meta_analysis_exclusions.cache_clear()


def test_bundled_curator_decisions_keep_the_requested_publications():
    meta_analysis.curated_meta_analysis_exclusions.cache_clear()
    expected = {
        "10191615": ("Hemorrhagic stroke", "Alcohol", 12372, "RR", 4.3, "10776682"),
        "16479901": ("Hemorrhagic stroke", "Alcohol", 332, "OR", 2.1, "10878744"),
        "17158526": ("Cardiovascular disease", "Alcohol", 514, "HR", 1.87, "17121750"),
        "9229869": ("Coronary heart disease", "Alcohol", 2826, "RR", 0.2, "8605458"),
        "40236445": ("Atrial fibrillation", "Fish oil", 466169, "HR", 1.0, "41368832"),
        "37645766": ("Heart failure", "Glycine", 2526, "HR", 0.84, "38972029"),
    }
    verifications = json.loads(
        (Path(meta_analysis.DATA_DIR) / "verifications.json").read_text()
    )

    for rejected, (disease, exposure, sample_size, effect_type, effect_size, retained) in expected.items():
        # Monthly screening contexts remain materializable until extraction has
        # supplied the exact row signature; unrelated estimates from a PMID must
        # not be discarded at context level.
        assert not meta_analysis.is_curated_meta_analysis_exclusion(
            rejected, disease, exposure
        )
        assert meta_analysis.is_curated_meta_analysis_exclusion(
            rejected, disease, exposure, sample_size=sample_size,
            effect_type=effect_type, effect_size=effect_size,
        )
        assert not meta_analysis.is_curated_meta_analysis_exclusion(
            retained, disease, exposure
        )
        rule = verifications[rejected]["curated_exclusion"]["rules"][0]
        assert rule["retained_pmid"] == retained

    sweetener_rules = verifications["37162926"]["curated_exclusion"]["rules"]
    assert len(sweetener_rules) == 2
    assert meta_analysis.is_curated_meta_analysis_exclusion(
        "37162926",
        "Cardiovascular disease",
        "Non-nutritive sweetener intake",
        sample_size=105148,
        effect_type="HR",
        effect_size=1.03,
    )
    assert meta_analysis.is_curated_meta_analysis_exclusion(
        "37162926",
        "Cardiovascular disease",
        "Sugar-sweetened beverage intake",
        sample_size=105148,
        effect_type="HR",
        effect_size=1.21,
    )
    assert not meta_analysis.is_curated_meta_analysis_exclusion(
        "37162926",
        "Cardiovascular disease",
        "Non-nutritive sweetener intake",
        sample_size=105148,
        effect_type="HR",
        effect_size=1.21,
    )
    assert not meta_analysis.is_curated_meta_analysis_exclusion(
        "38185281", "Cardiovascular disease", "Non-nutritive sweetener intake"
    )


def test_monthly_cache_filter_is_exact_and_applies_to_inherited_rows():
    ruled_out = {
        "PMID": "10191615",
        "Direct Disease": "Hemorrhagic stroke",
        "Direct Exposure": "Alcohol",
        "Sample Size": 12372,
        "Effect Type": "RR",
        "Effect Size": 4.3,
        "audit_marker": "excluded",
    }
    unrelated_same_pmid = {**ruled_out, "Effect Size": 4.2, "audit_marker": "keep"}
    retained = {**ruled_out, "PMID": "10776682", "audit_marker": "retained"}

    filtered = monthly_evidence_update._filter_curated_saved_studies(
        [ruled_out, unrelated_same_pmid, retained], "Stroke", "Alcohol"
    )

    assert [row["audit_marker"] for row in filtered] == ["keep", "retained"]

    stats = monthly_evidence_update._curator_adjusted_screening_stats(
        {"extracted": 3, "pooling_records": 3}, filtered
    )
    assert stats["extracted"] == 2
    assert stats["pooling_records"] == 2


def test_curated_matcher_accepts_formatted_finite_numbers():
    assert meta_analysis.is_curated_meta_analysis_exclusion(
        "10191615",
        "Stroke",
        "Alcohol",
        direct_disease="Hemorrhagic stroke",
        direct_exposure="Alcohol",
        sample_size=" 12,372 ",
        effect_type=" rr ",
        effect_size=" 4.3 ",
    )
    assert not meta_analysis.is_curated_meta_analysis_exclusion(
        "10191615",
        "Stroke",
        "Alcohol",
        direct_disease="Hemorrhagic stroke",
        direct_exposure="Alcohol",
        sample_size="12,372",
        effect_type="RR",
        effect_size="NaN",
    )


def test_reclassification_rebuild_filters_curated_rows_before_persisting(tmp_path):
    ruled_out = {
        "PMID": "10191615",
        "Direct Disease": "Hemorrhagic stroke",
        "Direct Exposure": "Alcohol",
        "Sample Size": "12,372",
        "Effect Type": "RR",
        "Effect Size": "4.3",
        "Lower CI": "1.1",
        "Upper CI": "16.8",
        "SE": "0.69",
        "Cases": 3,
    }
    retained = {**ruled_out, "PMID": "10776682", "audit_marker": "raw-preserved"}
    path = tmp_path / "cache.json"
    path.write_text(json.dumps({
        "studies": [ruled_out, retained],
        "screening_stats": {"extracted": 2, "pooling_records": 2},
    }))

    calculated_row = {key: value for key, value in retained.items() if key != "audit_marker"}
    calculated = {
        "success": True,
        "studies": [calculated_row],
        "summary_html": "ok",
        "headline": {},
        "screening_stats": {"extracted": 1},
        "plot_url": None,
        "funnel_plot_url": None,
        "baujat_plot_url": None,
    }
    with (
        patch.object(meta_analysis, "perform_meta_analysis", return_value=calculated),
        patch.object(monthly_evidence_update, "revision_manifest", return_value={"revision_date": "2026-09-19"}),
        patch.object(monthly_evidence_update, "disease_hierarchy_digest", return_value="digest"),
    ):
        monthly_evidence_update._rebuild_reclassified_source_cache(
            path,
            "Alcohol",
            "Stroke",
            [ruled_out, retained],
            ["source-record"],
            {"screening_models": {}, "screening_input_digests": {}, "protocol_version": "test"},
        )

    saved = json.loads(path.read_text())
    assert [row["PMID"] for row in saved["studies"]] == ["10776682"]
    assert saved["studies"][0]["audit_marker"] == "raw-preserved"
    assert saved["screening_stats"]["extracted"] == 1
    assert saved["screening_stats"]["pooling_records"] == 1


def test_unchanged_pool_restore_removes_output_fields_absent_before():
    preserved = {
        "success": True,
        "headline": {"pooled_es": 1.1},
        "summary_html": "original",
        "plot_url": None,
        "funnel_plot_url": None,
        "baujat_plot_url": None,
    }
    plan = {
        "path": "cache.json",
        "preserved_result_fields": preserved,
        "preserved_result_sha256": apply_curator_publication_dedup.digest(preserved),
    }
    payload = {**preserved, "summary_html": "changed", "plot_layout_version": 2}

    apply_curator_publication_dedup.restore_preserved_pooling_result(
        plan, payload, recover_from_head=False
    )

    assert payload["summary_html"] == "original"
    assert "plot_layout_version" not in payload


def test_obsolete_plot_asset_is_removed(tmp_path):
    obsolete = tmp_path / "static" / "old-baujat.png"
    obsolete.parent.mkdir(parents=True)
    obsolete.write_bytes(b"old")
    removed = set()

    apply_curator_publication_dedup.remove_obsolete_plot_assets(
        {"prior_plot_assets": ["static/old-baujat.png"]},
        {"baujat_plot_url": None},
        removed,
        root=tmp_path,
    )

    assert not obsolete.exists()
    assert removed == {"static/old-baujat.png"}


def test_no_pool_early_return_cannot_restore_a_curated_row():
    base = {
        "Direct Disease": "Hemorrhagic stroke",
        "Direct Exposure": "Alcohol",
        "Displayed Disease": "Stroke",
        "Displayed Exposure": "Alcohol",
        "Sample Size": 12372,
        "Cases": 1,
        "Effect Type": "RR",
        "Effect Size": 4.3,
        "Lower CI": 1.1,
        "Upper CI": 16.8,
        "SE": 0.69,
        "Quality Score": "Moderate",
        "audit_marker": "preserve-me",
    }
    rows = pd.DataFrame([
        {**base, "PMID": "10191615", "Study": "duplicate"},
        {**base, "PMID": "10776682", "Study": "retained"},
    ])

    result = meta_analysis.perform_meta_analysis(
        rows,
        "Stroke",
        "Alcohol",
        min_cases=2,
        generate_plots=False,
    )

    assert [row["PMID"] for row in result["studies"]] == ["10776682"]
    assert result["studies"][0]["audit_marker"] == "preserve-me"


def test_early_curator_filter_does_not_move_the_mr_gate():
    row = {
        "PMID": "unrelated",
        "Study": "MR evidence",
        "Design": "Mendelian randomization",
        "Cases": 1,
        "Sample Size": 100,
        "Effect Type": "RR",
        "Effect Size": 1.1,
        "Lower CI": 0.9,
        "Upper CI": 1.3,
        "SE": 0.1,
    }
    result = meta_analysis.perform_meta_analysis(
        pd.DataFrame([row]),
        "Stroke",
        "Alcohol",
        min_cases=2,
        generate_plots=False,
    )

    assert [item["PMID"] for item in result["studies"]] == ["unrelated"]


def test_summary_counts_exclude_the_exact_curated_duplicate(tmp_path):
    base = {
        "Direct Disease": "Cardiovascular disease",
        "Direct Exposure": "Non-nutritive sweetener intake",
        "Displayed Disease": "Cardiovascular disease",
        "Displayed Exposure": "Non-nutritive sweetener intake",
        "Sample Size": 105148,
        "Cases": 100,
        "Effect Type": "HR",
        "Effect Size": 1.03,
        "Lower CI": 0.9,
        "Upper CI": 1.2,
        "SE": 0.07,
        "Quality Score": "Moderate",
        "exposure_measurement_type": "dietary_intake",
        "subexposure_pooling_selected": True,
    }
    path = tmp_path / "summary.json"
    path.write_text(json.dumps({"studies": [
        {**base, "PMID": "37162926", "Study": "duplicate"},
        {**base, "PMID": "38185281", "Study": "retained"},
    ]}))

    row = build_summary_plots.summarize_cache(
        path, "Cardiovascular disease", "Non-nutritive sweetener intake", False
    )

    assert row["number studies"] == 1
    assert row["evidence records"] == 1
    assert row["unique articles"] == 1
    assert row["total N"] == 105148
