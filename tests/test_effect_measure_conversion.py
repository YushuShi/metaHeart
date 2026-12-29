import unittest

import pandas as pd

from effect_measure import (
    DEFAULT_CARDIOVASCULAR_DISEASE,
    baseline_risk_details,
    baseline_risk_for_disease,
    baseline_risk_from_percent,
    convert_ratio_to_rr,
    disease_ancestors,
    disease_descendants,
    disease_hierarchy_digest,
    load_disease_registry,
    normalize_effect_type,
    resolve_disease,
)
from meta_analysis import add_estimated_cases_to_row, perform_meta_analysis


class EffectMeasureConversionTests(unittest.TestCase):
    def test_registry_uses_reported_overall_or_equal_sex_weighting(self):
        expected = {
            "Cardiovascular disease": 0.5795,
            "Atherosclerotic cardiovascular disease": 0.281,
            "Coronary heart disease": 0.4015,
            "Myocardial infarction": 0.15,
            "Non-ST elevation myocardial infarction": 0.10,
            "ST-elevation myocardial infarction": 0.05,
            "Stroke": 0.249,
            "Ischemic stroke": 0.183,
            "Hemorrhagic stroke": 0.082,
            "Heart failure": 0.2368,
            "Heart failure with reduced ejection fraction": 0.114,
            "Heart failure with preserved ejection fraction": 0.193,
            "Atrial fibrillation": 0.277,
            "Peripheral artery disease": 0.20,
            "Aortic stenosis": 0.0369,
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
            records["Atherosclerotic cardiovascular disease"][
                "baseline_risk_basis"
            ],
            "reported_overall",
        )
        self.assertEqual(
            records["Stroke"]["baseline_risk_basis"],
            "reported_overall",
        )
        self.assertEqual(
            records["Myocardial infarction"]["baseline_risk_basis"],
            "reported_overall",
        )
        self.assertIn(
            "https://doi.org/10.1161/CIRCOUTCOMES.109.930776",
            records["Myocardial infarction"]["source"],
        )
        self.assertEqual(
            records["Peripheral artery disease"]["baseline_risk_basis"],
            "protocol_pad_override",
        )
        self.assertEqual(
            records["Aortic stenosis"]["baseline_risk_basis"],
            "supplemental_overall_lifetime_prevalence",
        )

    def test_registry_preserves_all_reported_table_risks(self):
        expected = {
            "Cardiovascular disease": (None, 0.603, 0.556),
            "Atherosclerotic cardiovascular disease": (0.281, 0.301, 0.265),
            "Coronary heart disease": (None, 0.486, 0.317),
            "Myocardial infarction": (0.15, 0.1624, 0.116),
            "Non-ST elevation myocardial infarction": (0.10, None, None),
            "ST-elevation myocardial infarction": (0.05, None, None),
            "Stroke": (0.249, 0.247, 0.251),
            "Ischemic stroke": (0.183, None, None),
            "Hemorrhagic stroke": (0.082, None, None),
            "Heart failure": (0.2368, 0.2525, 0.2255),
            "Heart failure with reduced ejection fraction": (0.114, None, None),
            "Heart failure with preserved ejection fraction": (0.193, None, None),
            "Atrial fibrillation": (0.277, 0.299, 0.256),
            "Peripheral artery disease": (0.116, 0.128, 0.105),
            "Aortic stenosis": (None, 0.032, None),
            "Venous thromboembolism": (0.081, 0.077, 0.084),
        }
        records = {
            record["canonical_name"]: record for record in load_disease_registry()
        }

        self.assertEqual(set(records), set(expected))
        for disease, reported in expected.items():
            with self.subTest(disease=disease):
                observed = (
                    records[disease]["reported_overall_risk"],
                    records[disease]["reported_male_risk"],
                    records[disease]["reported_female_risk"],
                )
                for observed_value, expected_value in zip(observed, reported):
                    if expected_value is None:
                        self.assertIsNone(observed_value)
                    else:
                        self.assertAlmostEqual(observed_value, expected_value)

    def test_gender_specific_then_overall_then_equal_weight_priority(self):
        expected = {
            ("Cardiovascular disease", "male"): (0.603, "reported_male"),
            ("Cardiovascular disease", "female"): (0.556, "reported_female"),
            ("Cardiovascular disease", "mixed"): (
                0.5795,
                "equal_weight_male_female",
            ),
            ("Coronary heart disease", "NA"): (
                0.4015,
                "equal_weight_male_female",
            ),
            ("Myocardial infarction", "men"): (0.1624, "reported_male"),
            ("Myocardial infarction", "women"): (0.116, "reported_female"),
            ("Myocardial infarction", "mixed"): (0.15, "reported_overall"),
            ("Ischemic stroke", "female"): (0.183, "reported_overall"),
            ("Aortic stenosis", "male"): (0.032, "reported_male"),
            ("Aortic stenosis", "female"): (
                0.0369,
                "supplemental_overall_lifetime_prevalence",
            ),
            ("Aortic stenosis", "mixed"): (
                0.0369,
                "supplemental_overall_lifetime_prevalence",
            ),
        }
        for (disease, gender), (risk, basis) in expected.items():
            with self.subTest(disease=disease, gender=gender):
                details = baseline_risk_details(disease, gender)
                self.assertAlmostEqual(details["risk"], risk)
                self.assertEqual(details["basis"], basis)

        for gender in ("male", "female", "mixed", "NA"):
            with self.subTest(disease="PAD", gender=gender):
                details = baseline_risk_details("PAD", gender)
                self.assertEqual(details["risk"], 0.20)
                self.assertEqual(details["basis"], "protocol_pad_override")

    def test_registry_hierarchy_is_resolved_and_digestible(self):
        records = list(load_disease_registry())
        names = {record["canonical_name"] for record in records}
        self.assertTrue(
            all(
                not record["parent_disease"] or record["parent_disease"] in names
                for record in records
            )
        )
        self.assertEqual(
            disease_ancestors("NSTEMI"),
            (
                "Myocardial infarction",
                "Coronary heart disease",
                "Cardiovascular disease",
            ),
        )
        self.assertNotIn(
            "Atherosclerotic cardiovascular disease",
            disease_ancestors("Myocardial infarction"),
        )
        self.assertEqual(
            len(disease_descendants("Cardiovascular disease")), 15
        )
        self.assertEqual(
            resolve_disease("Aortic stenosis")["parent_disease"],
            "Cardiovascular disease",
        )
        self.assertRegex(disease_hierarchy_digest(), r"^[0-9a-f]{64}$")

    def test_common_disease_aliases_resolve_without_fuzzy_matching(self):
        expected_aliases = {
            "CVD": "Cardiovascular disease",
            "total cardiovascular disease": "Cardiovascular disease",
            "ASCVD": "Atherosclerotic cardiovascular disease",
            "CHD": "Coronary heart disease",
            "CAD": "Coronary heart disease",
            "MI": "Myocardial infarction",
            "AMI": "Myocardial infarction",
            "heart attack": "Myocardial infarction",
            "acute myocardial infarction": "Myocardial infarction",
            "NSTEMI": "Non-ST elevation myocardial infarction",
            "STEMI": "ST-elevation myocardial infarction",
            "CVA": "Stroke",
            "ischaemic stroke": "Ischemic stroke",
            "haemorrhagic stroke": "Hemorrhagic stroke",
            "HF": "Heart failure",
            "CHF": "Heart failure",
            "HFrEF": "Heart failure with reduced ejection fraction",
            "HFpEF": "Heart failure with preserved ejection fraction",
            "AF": "Atrial fibrillation",
            "AFib": "Atrial fibrillation",
            "PAD": "Peripheral artery disease",
            "peripheral arterial disease": "Peripheral artery disease",
            "AS": "Aortic stenosis",
            "VTE": "Venous thromboembolism",
            "DVT": "Venous thromboembolism",
            "PE": "Venous thromboembolism",
        }
        for alias, canonical in expected_aliases.items():
            with self.subTest(alias=alias):
                self.assertEqual(resolve_disease(alias)["canonical_name"], canonical)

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
        self.assertIsNone(normalize_effect_type("linear regression coefficient (β)"))
        self.assertEqual(normalize_effect_type("relative risk ratio (RRR)"), "RR")
        self.assertEqual(normalize_effect_type("RRR"), "RR")

    def test_missing_cases_use_gender_aware_disease_risk(self):
        row = add_estimated_cases_to_row(
            {"Cases": None, "Sample Size": 1000},
            "Stroke",
        )
        self.assertEqual(row["Estimated Cases"], 249)
        male = add_estimated_cases_to_row(
            {"Cases": None, "Sample Size": 1000, "Gender": "male"},
            "Coronary heart disease",
        )
        female = add_estimated_cases_to_row(
            {"Cases": None, "Sample Size": 1000, "Gender": "female"},
            "Coronary heart disease",
        )
        self.assertEqual(male["Estimated Cases"], 486)
        self.assertEqual(female["Estimated Cases"], 317)

    def test_pad_meta_analysis_uses_age_60_ten_year_risk(self):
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
        self.assertEqual(result["headline"]["baseline_risk"], 0.07900887)
        self.assertEqual(result["headline"]["baseline_risk_percent"], 7.900887)
        self.assertGreater(result["headline"]["pooled_es"], 1)

    def test_default_conversion_uses_the_selected_population_and_interval(self):
        frame = pd.DataFrame([
            {
                "Study": "Male MI estimate viewed under CVD",
                "Direct Disease": "Myocardial infarction",
                "Displayed Disease": "Cardiovascular disease",
                "Gender": "male",
                "pool_in_parent_meta_analysis": True,
                "Effect Type": "OR",
                "Effect Size": 2.0,
                "Lower CI": 1.5,
                "Upper CI": 2.5,
                "Cases": 100,
                "Sample Size": 1000,
            }
        ])

        result = perform_meta_analysis(
            frame,
            "Cardiovascular disease",
            "Iron",
            df_all=frame,
            generate_plots=False,
        )

        expected = convert_ratio_to_rr(2.0, "OR", 0.24308319)
        displayed_parent_conversion = convert_ratio_to_rr(2.0, "OR", 0.5795)
        self.assertAlmostEqual(result["headline"]["pooled_es"], round(expected, 2))
        self.assertNotAlmostEqual(
            result["headline"]["pooled_es"],
            round(displayed_parent_conversion, 2),
        )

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
