import unittest

from scripts import dual_screening as screening
from tests.test_dual_screening import extraction, evidence_entry


class WaldMergeTests(unittest.TestCase):
    def test_r3_corrected_p_recomputes_previously_derived_ci(self):
        raw = extraction()
        raw.update(ci_lower=None, ci_upper=None, p_value_is_two_sided_wald=True)
        raw["evidence"]["confidence_interval"] = None
        prior = screening._normalise_extraction(raw)
        update = {"p_value": .001, "p_value_reported_as": "0.001",
                  "p_value_is_exact": True, "wald_inputs_same_estimate": True,
                  "evidence": {"p_value": evidence_entry("The two-sided Wald p value was 0.001.")}}
        merged = screening._merge_extractions(prior, update)
        expected = screening.wald_ratio_ci_from_effect_p(.82, .001, "HR")
        self.assertEqual((merged["ci_lower"], merged["ci_upper"]), expected)
        self.assertEqual(merged["ci_source_p_value"], .001)
        self.assertEqual(len(merged["wald_derivations"]), 1)

    def test_r3_corrected_ci_recomputes_previously_derived_p(self):
        raw = extraction()
        raw["p_value"] = None
        raw["evidence"]["p_value"] = None
        prior = screening._normalise_extraction(raw)
        update = {"ci_lower": .8, "ci_upper": .9, "ci_confidence_level": 95,
                  "wald_inputs_same_estimate": True,
                  "evidence": {"confidence_interval": evidence_entry("The 95% CI was 0.8 to 0.9.")}}
        merged = screening._merge_extractions(prior, update)
        self.assertEqual(merged["p_value"], screening.wald_p_value_from_ratio_ci(.82, .8, .9, "HR"))
        self.assertEqual(len(merged["wald_derivations"]), 1)

    def test_r3_null_p_placeholder_preserves_abstract_reporting_semantics(self):
        prior = screening._normalise_extraction(extraction())
        merged = screening._merge_extractions(prior, {
            "total_n": 1100, "p_value": None, "p_value_reported_as": "",
            "p_value_is_exact": False, "evidence": {},
        })
        self.assertEqual(merged["p_value"], prior["p_value"])
        self.assertEqual(merged["p_value_reported_as"], prior["p_value_reported_as"])
        self.assertTrue(merged["p_value_is_exact"])

    def test_r3_reported_ci_removes_previous_computation_marker(self):
        raw = extraction()
        raw.update(ci_lower=None, ci_upper=None, p_value_is_two_sided_wald=True)
        raw["evidence"]["confidence_interval"] = None
        prior = screening._normalise_extraction(raw)
        merged = screening._merge_extractions(prior, {
            "ci_lower": .7, "ci_upper": .96, "ci_confidence_level": 95,
            "evidence": {"confidence_interval": evidence_entry("The 95% CI was 0.7 to 0.96.")},
        })
        self.assertNotIn("ci_method", merged)
        self.assertNotIn("ci_source_p_value", merged)
        self.assertNotIn("wald_derivations", merged)


if __name__ == "__main__":
    unittest.main()
