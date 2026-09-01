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
        cls.additional_v2 = json.loads(
            (ROOT / "data" / "additionalExposureV2.json").read_text(encoding="utf-8")
        )

    def test_current_and_additional_catalogs_form_a_complete_disjoint_union(self):
        current_keys = {value.casefold() for value in self.current}
        synonym_keys = {value.casefold() for value in self.synonyms}
        additional_keys = {value.casefold() for value in self.additional}
        additional_v2_keys = {value.casefold() for value in self.additional_v2}

        self.assertEqual(current_keys, synonym_keys)
        self.assertFalse(current_keys & additional_keys)
        self.assertFalse(current_keys & additional_v2_keys)
        self.assertFalse(additional_keys & additional_v2_keys)
        self.assertEqual(len(current_keys), 231)
        self.assertEqual(len(additional_keys), 186)
        self.assertEqual(len(additional_v2_keys), 29)
        self.assertEqual(
            len(current_keys | additional_keys | additional_v2_keys), 446
        )

    def test_default_discovery_searches_every_reviewed_exposure(self):
        expected = [*self.current, *self.additional]
        terms = monthly.exposure_terms()

        self.assertEqual(list(terms), expected)
        self.assertTrue(all(values for values in terms.values()))
        self.assertFalse(set(self.additional_v2).intersection(terms))

        manifest = json.loads(
            (ROOT / "data" / "exposure_revision_manifest.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertEqual(
            manifest.get("ui_only_catalog_files"),
            ["data/additionalExposureV2.json"],
        )
        self.assertIn(
            "excluded from PubMed discovery",
            manifest["additional_catalog_rule"],
        )

    def test_public_exposure_api_returns_the_same_union(self):
        response = app.test_client().get("/api/exposures")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.get_json(),
            [*self.current, *self.additional, *self.additional_v2],
        )

    def test_cost_ledger_also_enumerates_the_complete_union(self):
        self.assertEqual(
            cost_accounting.configured_exposures(ROOT),
            sorted(
                [*self.current, *self.additional, *self.additional_v2],
                key=str.casefold,
            ),
        )


if __name__ == "__main__":
    unittest.main()
