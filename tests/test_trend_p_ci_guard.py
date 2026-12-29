"""Trend-labelled uncertainty cannot enter deterministic completion or replay."""
import copy
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import relaxed_poolability
from scripts.p_value_guard import attach_context, trend_evidence


def extraction(**updates):
    row = {"effect_type": "RR", "effect_size": 1.5, "ci_lower": None, "ci_upper": None,
           "p_value": .03, "total_n": 1000, "wald_inputs_same_estimate": True,
           "p_value_targets_selected_estimate": True,
           "p_value_is_two_sided": True, "p_value_is_two_sided_wald": True,
           "p_value_sidedness_provenance": "All statistical tests were two-sided.",
           "wald_estimate_provenance": "Same adjusted exposure contrast and outcome.",
           "evidence": {"p_value": {"excerpt": "P=0.03"},
                        "effect_size": {"excerpt": "RR 1.5; P for trend=0.03."}}}
    row.update(updates)
    return row


def test_effect_excerpt_blocks_completion_even_when_p_excerpt_lost_its_trend_label():
    row = extraction()
    relaxed_poolability.complete(row)
    assert row["ci_lower"] is None and row["ci_upper"] is None
    assert row["effect_size"] == 1.5 and row["p_value"] == .03


@pytest.mark.parametrize("frozen", [False, True])
def test_saved_p_derived_interval_is_retracted_before_valid_ci_or_inversion_shortcut(frozen):
    row = extraction(ci_lower=1.05, ci_upper=2.14, standard_error=.18,
                     ci_method="95% Wald CI from effect and two-sided p value on the log scale",
                     ci_source_p_value=.03, ci_imputed=True, inversion_applied=frozen)
    relaxed_poolability.complete(row)
    assert row["ci_lower"] is None and row["ci_upper"] is None
    assert row["standard_error"] is None
    assert row["effect_size"] == 1.5 and row["p_value"] == .03
    receipt = copy.deepcopy(row["p_value_ci_retraction"])
    assert receipt["removed"]["ci_lower"] == 1.05
    assert any("P for trend=0.03" in item["excerpt"] for item in receipt["source_evidence"])
    relaxed_poolability.complete(row)
    assert row["p_value_ci_retraction"] == receipt
    assert row["ci_lower"] is None


def test_directly_reported_ci_survives_a_matching_trend_p_value():
    row = extraction(ci_lower=1.1, ci_upper=2.0, ci_imputed=False)
    relaxed_poolability.complete(row)
    assert (row["ci_lower"], row["ci_upper"]) == (1.1, 2.0)
    assert "p_value_ci_retraction" not in row


def test_different_p_value_in_the_same_excerpt_does_not_blame_the_target_p():
    row = extraction(evidence={"p_value": {"excerpt": "P=0.03"},
        "effect_size": {"excerpt": "Target RR 1.5, P=0.03; another analysis P for trend=0.2."}})
    relaxed_poolability.complete(row)
    assert row["ci_lower"] is not None and row["ci_upper"] is not None
    assert not trend_evidence(row)


def test_parent_saved_excerpt_is_carried_to_completion_without_altering_parent():
    parent = {"supporting_text": {"effect": "RR 1.5; p for trend = 0.03"}}
    original = copy.deepcopy(parent)
    row = extraction(evidence={})
    attach_context(row, parent)
    relaxed_poolability.complete(row)
    assert row["ci_lower"] is None and row["ci_upper"] is None
    assert parent == original


def test_explicit_trend_list_matches_second_value_but_not_later_unlabelled_p():
    text = "RRs 1.31 and 1.44 (p for trend: 0.05 and 0.017, respectively), 0.59 and 0.65 for another exposure (p: 0.016 and 0.024, respectively)."
    assert trend_evidence(extraction(p_value=.017, evidence={"effect_size": {"excerpt": text}}))
    assert not trend_evidence(extraction(p_value=.016, evidence={"effect_size": {"excerpt": text}}))


def test_screening_wald_entry_point_also_blocks_trend_ci():
    from scripts import dual_screening
    row = extraction()
    dual_screening.add_wald_derivations(row)
    assert row["ci_lower"] is None and row["ci_upper"] is None


def test_legacy_wald_entry_point_also_blocks_trend_ci():
    from scripts import dual_screening
    row = extraction()
    legacy = getattr(dual_screening, "_legacy_add_wald_derivations", None)
    legacy = legacy or dual_screening._original_add_wald_derivations
    legacy(row)
    assert row["ci_lower"] is None and row["ci_upper"] is None


def test_attached_context_is_stable_under_repeated_replay():
    row = extraction(evidence={})
    attach_context(row, {"supporting_text": {"effect": "RR 1.5; P for trend=0.03"}})
    expected = copy.deepcopy(row["p_value_context"])
    for _ in range(3):
        replay = copy.deepcopy(row)
        attach_context(row, replay)
    assert row["p_value_context"] == expected
    assert not any("p_value_context" in key for key in row["p_value_context"])
    assert trend_evidence(row)
