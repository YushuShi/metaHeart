"""Protocol regressions for optional descriptors and explicit imputation."""
import copy
from pathlib import Path
import tempfile
import unittest

from scripts import dual_screening as screening
from scripts import monthly_evidence_update as monthly
from tests.test_dual_screening import candidate, extraction, evidence_entry, jbi_answers, second_include_payload


class RelaxedScreeningTests(unittest.TestCase):
    def test_reported_zero_cases_are_valid_optional_metadata(self):
        raw = extraction(cases=0)
        raw["evidence"]["cases"] = evidence_entry("There were 0 cases.")
        normalized = screening._normalise_extraction(raw)
        self.assertEqual(normalized["cases"], 0)
        self.assertTrue(screening.is_poolable(normalized, {"grade": "Good"}))

    def test_missing_optional_fields_do_not_trigger_r3_or_prevent_pooling(self):
        raw = extraction(cases=None, subtype="mixed_or_unclear")
        raw["comparison_type"] = None
        raw["exposure_measurement_type"] = "NA"
        raw["evidence"]["comparison"] = None
        raw["evidence"]["exposure_measurement"] = None
        raw["p_value"] = None
        raw["evidence"]["p_value"] = None
        result = screening._normalise_extraction(raw)
        quality = screening._strict_jbi(jbi_answers(yes=6))
        self.assertTrue(screening.is_poolable(result, quality))
        self.assertFalse(screening.needs_full_text(result, quality))
        self.assertTrue(result["effect_direction_imputed"])
        self.assertIsNone(result["cases"])
        self.assertIsNotNone(result["p_value"])
        self.assertEqual(result["p_value_method"], screening.WALD_P_VALUE_METHOD)

    def test_missing_total_sample_is_optional_when_cases_reported(self):
        result = screening._normalise_extraction(extraction())
        result["total_n"] = None
        self.assertNotIn("total_n", screening.required_quantitative_issues(result))
        self.assertTrue(screening.is_poolable(result, {"grade": "Good"}))
        self.assertFalse(screening.needs_full_text(result, {"grade": "Good"}))

    def test_ci_is_sufficient_when_p_cannot_be_derived(self):
        result = screening._normalise_extraction(extraction())
        result["p_value"] = None
        result["wald_inputs_same_estimate"] = False
        self.assertTrue(screening.is_poolable(result, {"grade": "Good"}))

    def test_bounded_p_cannot_replace_missing_ci(self):
        raw = extraction()
        raw.update(ci_lower=None, ci_upper=None, p_value="<0.05")
        raw["evidence"]["confidence_interval"] = None
        raw["evidence"]["p_value"] = evidence_entry("The result had p < 0.05.")
        result = screening._normalise_extraction(raw)
        self.assertFalse(screening.is_poolable(result, {"grade": "Good"}))
        self.assertTrue(screening.needs_full_text(result, {"grade": "Good"}))

    def test_extreme_exact_p_wald_roundtrip(self):
        interval = screening.wald_ratio_ci_from_effect_p(2, 1e-30, "RR")
        p = screening.wald_p_value_from_ratio_ci(2, *interval, "RR")
        self.assertAlmostEqual(p / 1e-30, 1, places=10)

    def test_explicit_reverse_comparison_is_not_imputed(self):
        raw = extraction()
        raw.update(comparison_type="Lowest versus highest", needs_inversion=True)
        raw["evidence"]["comparison"] = evidence_entry("Lowest versus highest intake.")
        result = screening._normalise_extraction(raw)
        self.assertFalse(result["effect_direction_imputed"])
        self.assertTrue(result["needs_inversion"])

    def test_unsupported_binary_direction_gets_labeled_default(self):
        raw = extraction()
        raw["comparison_type"] = "use versus nonuse"
        raw["evidence"]["comparison"] = None
        result = screening._normalise_extraction(raw)
        self.assertEqual(result["comparison_type"], "Yes versus no")
        self.assertTrue(result["effect_direction_imputed"])

    def test_numeric_quote_alone_does_not_establish_direction(self):
        raw = extraction()
        raw["evidence"]["comparison"] = evidence_entry("The hazard ratio was 0.82.")
        result = screening._normalise_extraction(raw)
        self.assertTrue(result["effect_direction_imputed"])

    def test_outcome_or_significance_prose_does_not_establish_exposure_direction(self):
        for quote in (
            "There was no significant association.",
            "The hazard ratio was 0.82, indicating lower risk.",
            "The rate was 20 per 1000 person-years.",
            "Higher risk was observed, and there was no evidence of interaction.",
        ):
            with self.subTest(quote=quote):
                raw = extraction()
                raw.update(comparison_type="Lowest versus highest", needs_inversion=True)
                raw["evidence"]["comparison"] = evidence_entry(quote)
                result = screening._normalise_extraction(raw)
                self.assertTrue(result["effect_direction_imputed"])
                self.assertFalse(result["needs_inversion"])
                self.assertEqual(result["comparison_type"], "Higher versus lower")

    def test_explicit_exposure_contrasts_are_not_imputed(self):
        for quote in (
            "The lowest versus highest tea intake was compared.",
            "Compared with the lowest quartile, the highest quartile had an HR of 0.82.",
            "Tea users versus nonusers had an HR of 0.82.",
            "Q1 versus Q4 of tea intake was compared.",
            "The HR per 10 mg/day increase in tea intake was 0.82.",
            "The HR per SD increase in concentration was 0.82.",
            "The HR per doubling in concentration was 0.82.",
        ):
            with self.subTest(quote=quote):
                raw = extraction()
                raw["comparison_type"] = quote
                raw["evidence"]["comparison"] = evidence_entry(quote)
                result = screening._normalise_extraction(raw)
                self.assertFalse(result["effect_direction_imputed"])

    def test_r2_shard_roundtrip_retains_computed_ci_and_rejects_tampered_bounds(self):
        candidates = candidate()
        expected = screening.expected_contexts(candidates)
        raw = extraction()
        raw.update(ci_lower=None, ci_upper=None, p_value_is_two_sided_wald=True)
        raw["evidence"]["confidence_interval"] = None
        normalised = screening.validate_second(
            second_include_payload("123", extracted=raw), expected,
        )
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary)
            stored = screening._write_screening_result_shard(
                output, track="chatgpt", stage="second",
                model=screening.CHATGPT_SECOND_MODEL, input_digest="a" * 64,
                results=normalised, expected=expected,
            )
            replayed = screening._load_screening_result_shards(
                output, track="chatgpt", stage="second",
                model=screening.CHATGPT_SECOND_MODEL, input_digest="a" * 64,
                expected=expected,
            )
        self.assertEqual(stored, normalised)
        self.assertEqual(replayed[normalised[0]["context_id"]], normalised[0])
        self.assertEqual(
            stored[0]["extraction"]["ci_method"], screening.WALD_CONFIDENCE_INTERVAL_METHOD,
        )
        tampered = copy.deepcopy(normalised)
        tampered[0]["extraction"]["ci_lower"] *= 0.99
        with self.assertRaisesRegex(screening.ScreeningValidationError, "extraction audit"):
            screening._validate_durable_screening_results("second", tampered, expected)

    def test_full_text_reported_direction_replaces_imputation(self):
        raw = extraction()
        raw["comparison_type"] = None
        raw["evidence"]["comparison"] = None
        prior = screening._normalise_extraction(raw)
        revised = copy.deepcopy(prior)
        revised.update(comparison_type="Lowest versus highest", needs_inversion=True)
        revised["evidence"]["comparison"] = evidence_entry("Lowest versus highest intake.")
        merged = screening._merge_extractions(prior, revised)
        self.assertFalse(merged["effect_direction_imputed"])
        self.assertTrue(merged["needs_inversion"])

    def test_app_row_keeps_cases_estimated_and_direction_marked(self):
        raw = extraction(cases=None)
        raw["comparison_type"] = None
        raw["evidence"]["comparison"] = None
        result = screening._normalise_extraction(raw)
        item = {"pmid": "123", "exposure": "Tea", "cancer": "Stroke",
                "extraction": result, "jbi": {"grade": "Good"}}
        row = monthly.study_row(item)
        self.assertIsNone(row["Cases"])
        self.assertIsInstance(row["Estimated Cases"], int)
        self.assertTrue(row["Cases Estimated"])
        self.assertTrue(row["Effect Direction Imputed"])
        self.assertTrue(row["Case Estimation"]["source"])


if __name__ == "__main__":
    unittest.main()
