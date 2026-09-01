import json
import unittest
from pathlib import Path

from app import app
from scripts import cost_accounting, monthly_evidence_update as monthly


ROOT = Path(__file__).resolve().parents[1]


class ExposureCatalogCoverageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.current = json.loads(
            (ROOT / "static" / "exposures.json").read_text(encoding="utf-8")
        )
        cls.synonyms = json.loads(
            (ROOT / "data" / "synonyms_cache.json").read_text(encoding="utf-8")
        )
        cls.additional = json.loads(
            (ROOT / "data" / "additionalExposure.json").read_text(encoding="utf-8")
        )

    def test_current_and_additional_catalogs_form_a_complete_disjoint_union(self):
        current_keys = {value.casefold() for value in self.current}
        synonym_keys = {value.casefold() for value in self.synonyms}
        additional_keys = {value.casefold() for value in self.additional}

        self.assertEqual(current_keys, synonym_keys)
        self.assertFalse(current_keys & additional_keys)
        self.assertEqual(len(current_keys), 231)
        self.assertEqual(len(additional_keys), 186)
        self.assertEqual(len(current_keys | additional_keys), 417)

    def test_default_discovery_searches_every_reviewed_exposure(self):
        expected = [*self.current, *self.additional]
        terms = monthly.exposure_terms()

        self.assertEqual(list(terms), expected)
        self.assertTrue(all(values for values in terms.values()))

    def test_public_exposure_api_returns_the_same_union(self):
        response = app.test_client().get("/api/exposures")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json(), [*self.current, *self.additional])

    def test_cost_ledger_also_enumerates_the_complete_union(self):
        self.assertEqual(
            cost_accounting.configured_exposures(ROOT),
            sorted([*self.current, *self.additional], key=str.casefold),
        )


if __name__ == "__main__":
    unittest.main()
