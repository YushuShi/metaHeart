import json
import re
import unittest
from pathlib import Path

import meta_analysis


ROOT = Path(__file__).resolve().parents[1]

FEWER_THAN_TEN = (
    "Egger’s test was not performed because fewer than 10 studies were available. "
    "With a small number of studies, the test generally has insufficient power to "
    "reliably detect funnel plot asymmetry."
)
UNAVAILABLE = "Egger’s test could not be reliably estimated for this meta-analysis."
SIGNIFICANT = (
    "Egger’s test indicates significant funnel plot asymmetry (p=0.0123) for the "
    "meta-analysis of Vitamin D and Breast Cancer. This finding suggests the presence "
    "of small-study effects, which may arise from publication bias or other sources "
    "of heterogeneity related to study size. The pooled estimate should therefore be "
    "interpreted with appropriate caution."
)
NOT_SIGNIFICANT = (
    "Egger’s test does not indicate significant funnel plot asymmetry (p=0.2500) for "
    "the meta-analysis of Vitamin D and Breast Cancer. There is no statistical evidence "
    "of small-study effects based on this test, although the absence of significance "
    "does not rule out publication bias."
)
SIGNIFICANT_TEMPLATE = SIGNIFICANT.replace("0.0123", "{p}").replace(
    "Vitamin D", "{exposure}"
).replace("Breast Cancer", "{disease}")
NOT_SIGNIFICANT_TEMPLATE = NOT_SIGNIFICANT.replace("0.2500", "{p}").replace(
    "Vitamin D", "{exposure}"
).replace("Breast Cancer", "{disease}")


class EggerInterpretationTests(unittest.TestCase):
    def test_current_wording_for_all_four_branches(self):
        self.assertEqual(
            meta_analysis.get_funnel_interpretation(
                "Breast Cancer", "Vitamin D", 9, 0.01, None
            ),
            FEWER_THAN_TEN,
        )
        self.assertEqual(
            meta_analysis.get_funnel_interpretation(
                "Breast Cancer", "Vitamin D", 10, None, None
            ),
            UNAVAILABLE,
        )
        self.assertEqual(
            meta_analysis.get_funnel_interpretation(
                "Breast Cancer", "Vitamin D", 10, 0.01234, None
            ),
            SIGNIFICANT,
        )
        self.assertEqual(
            meta_analysis.get_funnel_interpretation(
                "Breast Cancer", "Vitamin D", 10, 0.25, None
            ),
            NOT_SIGNIFICANT,
        )
        self.assertEqual(
            meta_analysis.get_funnel_interpretation(
                "Breast Cancer", "Vitamin D", 10, 0.0499, None
            ),
            SIGNIFICANT.replace("0.0123", "0.0499"),
        )
        self.assertEqual(
            meta_analysis.get_funnel_interpretation(
                "Breast Cancer", "Vitamin D", 10, 0.05, None
            ),
            NOT_SIGNIFICANT.replace("0.2500", "0.0500"),
        )

    def test_invalid_and_nonfinite_p_values_are_unavailable(self):
        for p_value in ("not-a-number", float("nan"), float("inf"), float("-inf")):
            with self.subTest(p_value=p_value):
                self.assertEqual(
                    meta_analysis.get_funnel_interpretation(
                        "Breast Cancer", "Vitamin D", 10, p_value, None
                    ),
                    UNAVAILABLE,
                )

    def test_cached_narrative_is_rebuilt_at_read_time(self):
        source = (ROOT / "app.py").read_text(encoding="utf-8")
        self.assertIn(
            'result["headline"]["funnel_interpretation"] = (',
            source,
        )
        self.assertIn("meta_analysis.get_funnel_interpretation(", source)
        self.assertNotIn(
            'len(result["studies"]) < meta_analysis.EGGERS_MIN_STUDIES',
            source,
        )

    def test_current_templates_have_translation_contracts(self):
        catalog = json.loads(
            (ROOT / "static/i18n-translations.json").read_text(encoding="utf-8")
        )
        for source in (
            FEWER_THAN_TEN,
            UNAVAILABLE,
            SIGNIFICANT_TEMPLATE,
            NOT_SIGNIFICANT_TEMPLATE,
        ):
            self.assertIn(source, catalog)
            placeholders = set(re.findall(r"\{(\w+)\}", source))
            for translation in catalog[source].values():
                self.assertEqual(
                    set(re.findall(r"\{(\w+)\}", translation)), placeholders
                )


if __name__ == "__main__":
    unittest.main()
