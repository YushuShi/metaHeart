import unittest

import pandas as pd

from effect_measure import (
    DEFAULT_CARDIOVASCULAR_DISEASE,
    baseline_risk_for_disease,
    baseline_risk_from_percent,
    convert_ratio_to_rr,
    load_disease_registry,
    normalize_effect_type,
    resolve_disease,
)
from meta_analysis import add_estimated_cases_to_row, perform_meta_analysis


class EffectMeasureConversionTests(unittest.TestCase):
    def test_registry_uses_reported_overall_or_equal_sex_weighting(self):
        expected = {
            "Total cardiovascular disease (CVD)": 0.5795,
            "Atherosclerotic cardiovascular disease (ASCVD)": 0.281,
            "Coronary heart disease": 0.4015,
            "Myocardial infarction": 0.1392,
            "Atrial fibrillation": 0.37,
            "Heart failure": 0.2065,
            "Stroke": 0.17785,
            "Peripheral artery disease": 0.20,
            "Venous thromboembolism": 0.081,
        }
        self.assertEqual(DEFAULT_CARDIOVASCULAR_DISEASE, next(iter(expected)))
        self.assertEqual(
            [record["canonical_name"] for record in load_disease_registry()],
            list(expected),
        )
        for disease, risk in expected.items():
            with self.subTest(disease=disease):
                self.assertAlmostEqual(baseline_risk_for_disease(disease), risk)

        records = {
            record["canonical_name"]: record
            for record in load_disease_registry()
        }
        self.assertEqual(
            records["Atherosclerotic cardiovascular disease (ASCVD)"][
                "baseline_risk_basis"
            ],
            "reported_overall",
        )
        self.assertEqual(
            records["Stroke"]["baseline_risk_basis"],
            "equal_weight_male_female",
        )
        self.assertEqual(
            records["Myocardial infarction"]["baseline_risk_basis"],
            "equal_weight_male_female",
        )
        self.assertEqual(
            records["Myocardial infarction"]["source"],
            "https://doi.org/10.1161/CIRCOUTCOMES.109.930776",
        )
        self.assertEqual(
            records["Peripheral artery disease"]["baseline_risk_basis"],
            "protocol_pad_override",
        )

    def test_common_disease_aliases_resolve_without_fuzzy_matching(self):
        expected_aliases = {
            "CVD": 0.5795,
            "cardiovascular disease": 0.5795,
            "ASCVD": 0.281,
            "CHD": 0.4015,
            "CAD": 0.4015,
            "MI": 0.1392,
            "AMI": 0.1392,
            "heart attack": 0.1392,
            "acute myocardial infarction": 0.1392,
            "AF": 0.37,
            "AFib": 0.37,
            "HF": 0.2065,
            "CHF": 0.2065,
            "CVA": 0.17785,
            "PAD": 0.20,
            "peripheral arterial disease": 0.20,
            "VTE": 0.081,
            "DVT": 0.081,
            "PE": 0.081,
        }
        for alias, risk in expected_aliases.items():
            with self.subTest(alias=alias):
                self.assertAlmostEqual(baseline_risk_for_disease(alias), risk)

        self.assertEqual(
            resolve_disease("incidence of PAD")["canonical_name"],
            "Peripheral artery disease",
        )
        self.assertEqual(
            resolve_disease("heart attack")["canonical_name"],
            "Myocardial infarction",
        )
        with self.assertRaisesRegex(ValueError, "Unsupported cardiovascular disease"):
            baseline_risk_for_disease("stroke and heart failure")

    def test_lifetime_risk_percent_is_converted_to_probability(self):
        self.assertEqual(baseline_risk_from_percent(0.66), 0.0066)
        self.assertEqual(baseline_risk_from_percent(9.1), 0.091)

    def test_or_hr_and_irr_are_converted_to_rr(self):
        p0 = baseline_risk_for_disease("PAD")
        self.assertAlmostEqual(
            convert_ratio_to_rr(2.0, "OR", p0),
            5.0 / 3.0,
        )
        self.assertAlmostEqual(convert_ratio_to_rr(2.0, "HR", p0), 1.8)
        self.assertAlmostEqual(convert_ratio_to_rr(2.0, "IRR", p0), 1.8)
        self.assertEqual(convert_ratio_to_rr(2.0, "RR", p0), 2.0)
        self.assertEqual(normalize_effect_type("incidence rate ratio"), "IRR")

    def test_adjustment_qualifiers_normalize_to_base_ratio_measure(self):
        for label in ("adjusted odds ratio", "unadjusted OR", "multivariable OR"):
            self.assertEqual(normalize_effect_type(label), "OR")
        for label in ("adjusted risk ratio", "unadjusted relative risk", "adjusted RR"):
            self.assertEqual(normalize_effect_type(label), "RR")
        for label in ("age-adjusted hazard ratio", "unadjusted HR", "multivariable HR"):
            self.assertEqual(normalize_effect_type(label), "HR")
        for label in (
            "percent higher risk",
            "percent lower risk",
            "percent increase in risk",
            "32% higher risk",
        ):
            self.assertEqual(normalize_effect_type(label), "RR")
        self.assertEqual(normalize_effect_type("percent increase in odds"), "OR")
        self.assertEqual(normalize_effect_type("linear regression coefficient (β)"), "OR")
        self.assertEqual(normalize_effect_type("relative risk ratio (RRR)"), "RR")
        self.assertEqual(normalize_effect_type("RRR"), "RR")

    def test_missing_cases_are_estimated_from_combined_disease_risk(self):
        row = add_estimated_cases_to_row(
            {"Cases": None, "Sample Size": 1000},
            "Stroke",
        )
        self.assertEqual(row["Estimated Cases"], 178)

    def test_pad_meta_analysis_uses_twenty_percent(self):
        frame = pd.DataFrame([
            {"Study": "Study 1", "Effect Type": "RR", "Effect Size": 1.31, "Lower CI": 1.07, "Upper CI": 1.61},
            {"Study": "Study 2", "Effect Type": "OR", "Effect Size": 1.90, "Lower CI": 1.40, "Upper CI": 2.70},
            {"Study": "Study 3", "Effect Type": "OR", "Effect Size": 1.70, "Lower CI": 0.90, "Upper CI": 3.30},
            {"Study": "Study 4", "Effect Type": "OR", "Effect Size": 1.66, "Lower CI": 1.02, "Upper CI": 2.69},
        ])
        frame["SE"] = (frame["Upper CI"] - frame["Lower CI"]) / 3.92
        frame["Cases"] = 100
        frame["Sample Size"] = 1000

        result = perform_meta_analysis(
            frame,
            "Peripheral artery disease",
            "Iron",
            df_all=frame,
            generate_plots=False,
        )

        self.assertNotIn("error", result)
        self.assertEqual(result["headline"]["baseline_risk"], 0.20)
        self.assertEqual(result["headline"]["baseline_risk_percent"], 20.0)
        self.assertGreater(result["headline"]["pooled_es"], 1)

    def test_hierarchy_children_are_displayed_but_not_pooled_in_parent(self):
        frame = pd.DataFrame([
            {
                "Study": "Direct parent estimate",
                "PMID": "1",
                "Direct Exposure": "Omega-3 fatty acids",
                "Displayed Exposure": "Omega-3 fatty acids",
                "Hierarchy Inherited": False,
                "pool_in_parent_meta_analysis": True,
                "Effect Type": "RR",
                "Effect Size": 1.2,
                "Lower CI": 1.1,
                "Upper CI": 1.3,
                "SE": 0.04,
                "Cases": 100,
                "Sample Size": 1000,
            },
            {
                "Study": "Screened DHA child",
                "PMID": "2",
                "Direct Exposure": "Docosahexaenoic acid",
                "Displayed Exposure": "Omega-3 fatty acids",
                "Hierarchy Inherited": True,
                "pool_in_parent_meta_analysis": False,
                "Effect Type": "RR",
                "Effect Size": 4.0,
                "Lower CI": 3.0,
                "Upper CI": 5.0,
                "SE": 0.13,
                "Cases": 100,
                "Sample Size": 1000,
            },
        ])

        result = perform_meta_analysis(
            frame,
            "Peripheral artery disease",
            "Omega-3 fatty acids",
            df_all=frame,
            generate_plots=False,
        )

        self.assertNotIn("error", result)
        self.assertAlmostEqual(result["headline"]["pooled_es"], 1.2)
        self.assertEqual(len(result["studies"]), 2)
        child = next(
            row for row in result["studies"]
            if row["Direct Exposure"] == "Docosahexaenoic acid"
        )
        self.assertTrue(child["Hierarchy Inherited"])
        self.assertFalse(child["pool_in_parent_meta_analysis"])


if __name__ == "__main__":
    unittest.main()
