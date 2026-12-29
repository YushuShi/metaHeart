"""Regression tests for optional N and source-bound Wald completion in metaHeart."""
import copy
import math
import unittest

from automation import monthly_parallel
from scripts import dual_screening as screening
from scripts import fair_quality_selection as fair
from scripts import monthly_evidence_update as monthly
from scripts import screening_comparison as comparison
from scripts.relaxed_poolability import (
    complete,
    exact_two_sided_wald_p,
    wald_ci_from_extraction,
)
from tests.test_dual_screening import extraction
from tests.test_screening_comparison import final_record


def missing_ci(**changes):
    raw = extraction(cases=None)
    raw.update(ci_lower=None, ci_upper=None, total_n=None,
               p_value_is_two_sided_wald=True)
    for field in ("sample_size", "confidence_interval"):
        raw["evidence"][field] = None
    raw.update(changes)
    return raw


class OptionalSampleSize(unittest.TestCase):
    def test_sample_size_can_be_unavailable_without_promoting_other_holds(self):
        for key_present in [True, False]:
            raw = extraction(cases=None)
            raw["total_n"] = None
            if not key_present:
                raw.pop("total_n")
            raw["evidence"]["sample_size"] = None
            row = screening._normalise_extraction(raw)
            self.assertIsNone(row["total_n"])
            self.assertTrue(screening.is_poolable(row, {"grade": "Moderate"}))
            self.assertFalse(screening.needs_full_text(row, {"grade": "Good"}))
            self.assertFalse(screening.is_poolable(row, {"grade": "Fair"}))
            self.assertTrue(screening.needs_full_text(row, {"grade": "Fair"}))
            self.assertFalse(screening.is_poolable(missing_ci(p_value=None), {"grade": "Good"}))
            for invalid in (0, -1, 12.5, True):
                self.assertIn("total_n", screening.required_quantitative_issues(dict(row, total_n=invalid)))

    def test_fair_opt_in_still_checks_scientific_and_manual_restrictions(self):
        fair_row = {
            "Quality Score": "Fair", "Effect Type": "RR", "Effect Size": .8, "Lower CI": .7,
            "Upper CI": .95, "Sample Size": None, "display_only": True,
            "pooling_exclusion_reason": "Fair JBI: displayed for review; not included in pooled estimates.",
        }
        for n in (None, "", "NA", "N/A", float("nan")):
            self.assertTrue(fair.eligible_for_user_selection({**fair_row, "Sample Size": n}))
        self.assertTrue(fair.eligible_for_user_selection(dict(fair_row, missing_quantities=["total_n"])))
        for hold in ({"manual_review_pending": True}, {"scientific_hold": True},
                     {"missing_quantities": ["total_n", "effect_size"]}, {"Sample Size": -1},
                     {"Upper CI": None}, {"invalid_key_fields": ["total_n"]}):
            self.assertFalse(fair.eligible_for_user_selection({**fair_row, **hold}))

    def test_missing_n_does_not_itself_create_a_disagreement(self):
        first = final_record()
        second = copy.deepcopy(first)
        second["extraction"]["total_n"] = None
        def compare():
            result = comparison.compare_final_packets({"results": [first]}, {"results": [second]})
            independent = monthly_parallel.differences(
                monthly_parallel.claim(first, "a", "R2"), monthly_parallel.claim(second, "b", "R2"))
            return result["records"], independent
        self.assertEqual(compare(), ([], []))
        second["extraction"]["total_n"] = 502
        records, independent = compare()
        self.assertEqual(records[0]["discrepancy_fields"], "total_n")
        self.assertEqual(independent, ["extraction.total_n"])


class ExplicitWaldUncertainty(unittest.TestCase):
    def test_provenance_and_monthly_mapping(self):
        iteration = screening._normalise_extraction(missing_ci())
        self.assertTrue(screening.is_poolable(iteration, {"grade": "Good"}))
        self.assertTrue(iteration["ci_imputed"])
        self.assertEqual(iteration["ci_source_p_value"], .03)
        bounds = screening.wald_ratio_ci_from_effect_p(.82, .03, "HR")
        self.assertEqual((iteration["ci_lower"], iteration["ci_upper"]), bounds)
        self.assertAlmostEqual(screening.wald_p_value_from_ratio_ci(.82, *bounds, "HR"), .03)
        row = monthly.study_row(final_record(extraction=iteration, jbi={"grade": "Good"}))
        self.assertIsNone(row["Sample Size"])
        self.assertIsNone(row.get("Estimated Cases"))
        self.assertTrue(row["ci_imputed"])
        self.assertTrue(row["p_value_is_two_sided_wald"])
        self.assertEqual(row["ci_method"], screening.WALD_CONFIDENCE_INTERVAL_METHOD)

    def test_authoritative_ci_always_wins_and_boxes_do_not_mix(self):
        original = missing_ci(ci_lower=.70, ci_upper=.96)
        self.assertIsNone(wald_ci_from_extraction(original))
        self.assertFalse(complete(original).get("ci_imputed"))
        self.assertIsNone(wald_ci_from_extraction(missing_ci(ci_lower=.70)))
        derived = screening._normalise_extraction(missing_ci())
        prior = screening._normalise_extraction(original)
        retained = screening._merge_extractions(prior, derived)
        self.assertEqual((retained["ci_lower"], retained["ci_upper"]), (.70, .96))
        self.assertFalse(retained.get("ci_imputed"))
        # Replacing the effect cannot borrow the abstract P value.
        merged = screening._merge_extractions(derived, {"effect_size": .70})
        self.assertIsNone(merged.get("ci_lower"))
        self.assertFalse(merged.get("ci_imputed"))
        self.assertIsNone(merged.get("standard_error"))
        # A new P value needs its own test provenance.
        merged = screening._merge_extractions(derived, {"effect_size": .70, "p_value": .04})
        self.assertIsNone(merged.get("ci_lower"))
        self.assertIsNone(merged.get("ci_source_p_value"))
        merged = screening._merge_extractions(derived, {"ci_lower": .74, "ci_upper": .95})
        self.assertFalse(merged.get("ci_imputed"))
        self.assertEqual((merged["ci_lower"], merged["ci_upper"]), (.74, .95))

    def test_explicit_method_and_extreme_tail(self):
        raw = missing_ci(p_value="P = 1e-30", p_value_is_two_sided_wald=None,
                         p_value_method="two-sided Wald test")
        raw["evidence"]["p_value"] = None
        self.assertTrue(exact_two_sided_wald_p(raw))
        patch = wald_ci_from_extraction(raw)
        self.assertTrue(math.isfinite(patch["standard_error"]))
        self.assertGreater(patch["ci_lower"], 0)
        self.assertGreater(patch["ci_upper"], raw["effect_size"])
        self.assertIsNone(raw["ci_upper"])

    def test_ambiguous_unsupported_or_noninvertible_tests(self):
        for options in [
            {"p_value": .4, "p_value_is_two_sided_wald": None},
            {"p_value": "p < .03"}, {"p_value_relation": "<"}, {"p_value_is_exact": False},
            {"p_value_imputed": True}, {"p_value_is_two_sided": False},
            {"p_value_reported_as": "P=.2"}, {"p_value_test": "likelihood ratio"},
            {"p_value_method": "one-sided Wald"}, {"p_value_method": "global Wald test"},
            {"p_value_type": "P for trend"}, {"p_value_type": "interaction"},
            {"p_value_targets_selected_estimate": False}, {"wald_inputs_same_estimate": False},
            {"wald_inputs_same_estimate": None}, {"p_value": 1.}, {"p_value": 0.},
            {"effect_type": "BETA"}, {"effect_size": 1.}, {"p_value": 5e-324},
        ]:
            with self.subTest(options=options):
                row = missing_ci(**options)
                self.assertIsNone(wald_ci_from_extraction(row))
                complete(row)
                self.assertIsNone(row["ci_upper"])
