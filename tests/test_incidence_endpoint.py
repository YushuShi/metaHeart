import json
import re
import unittest
from pathlib import Path

from scripts import dual_screening
from scripts.incidence_endpoint import PROMPT_RULE, VERSION


EXPECTED_CORRECTIONS = {
    "23546563|Docosahexaenoic acid|Coronary heart disease": (0.72, 0.55, 0.95, 630),
    "23546563|Docosahexaenoic acid|Stroke": (0.84, 0.59, 1.18, 406),
    "23546563|Docosapentaenoic acid (omega-3)|Coronary heart disease": (0.82, 0.63, 1.05, 630),
    "23546563|Docosapentaenoic acid (omega-3)|Stroke": (0.74, 0.55, 1.01, 406),
    "25124495|Arachidonic acid|Coronary heart disease": (0.89, 0.69, 1.14, 720),
    "25124495|Dihomo-gamma-linolenic acid|Coronary heart disease": (1.07, 0.84, 1.37, 720),
}


class IncidenceEndpointContractTests(unittest.TestCase):
    def test_rule_requires_first_diagnosis_event(self):
        lowered = re.sub(r"\s+", " ", PROMPT_RULE.casefold())
        for phrase in (
            "first diagnosis",
            "first incident event",
            "fatal first myocardial infarction",
            "combine fatal and nonfatal first events",
            "death is not demonstrably the first incident disease event",
            "time from an earlier diagnosis to death",
            "mortality",
            "recurrence",
            "s2-wrong-outcome",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, lowered)
        self.assertTrue(VERSION.endswith("-v1"))

    def test_all_screening_rounds_receive_endpoint_rule(self):
        self.assertIn(PROMPT_RULE, dual_screening.FIRST_INSTRUCTIONS)
        self.assertIn(PROMPT_RULE, dual_screening.SECOND_INSTRUCTIONS)
        self.assertIn(PROMPT_RULE, dual_screening.FULL_TEXT_INSTRUCTIONS)

    def test_active_view_uses_first_event_bundles_without_releasing_holds(self):
        root = Path(__file__).resolve().parents[1]
        active = json.loads((root / "data/local_screening_active.json").read_text())
        view = root / "data/local_screening_views" / active["view_id"]
        combined = json.loads((view / "combined_final_screening.json").read_text())
        rows = {row["context_id"]: row for row in combined["results"]}
        for context_id, expected in EXPECTED_CORRECTIONS.items():
            with self.subTest(context_id=context_id):
                row = rows[context_id]
                extraction = row["extraction"]
                self.assertEqual(
                    (
                        extraction["effect_size"],
                        extraction["ci_lower"],
                        extraction["ci_upper"],
                        extraction["cases"],
                    ),
                    expected,
                )
                self.assertEqual(extraction["effect_type"], "HR")
                self.assertIsNone(extraction["p_value"])
                self.assertEqual(extraction["endpoint_type"], "first_incident_diagnosis")
                self.assertTrue(extraction["fatal_first_events_eligible"])
                self.assertTrue(row["display_only"])
                self.assertFalse(row["manual_poolable"])
                self.assertTrue(row["manual_review_pending"])

        audit = json.loads((view / "diagnosis_endpoint_audit.json").read_text())
        self.assertEqual(len(audit["corrections"]), 6)
        self.assertEqual(len(audit["retained_first_event_rows"]), 8)
        self.assertEqual(len(audit["retained_disease_mismatch_exclusions"]), 4)
        self.assertTrue(audit["pooling_gates_preserved"])


if __name__ == "__main__":
    unittest.main()
