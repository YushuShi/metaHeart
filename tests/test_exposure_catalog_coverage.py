import json
import unittest
from pathlib import Path

import meta_analysis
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
        expected = [*self.current, *self.additional, *self.additional_v2]
        terms = monthly.exposure_terms()

        self.assertEqual(list(terms), expected)
        self.assertEqual(len(terms), 446)
        self.assertTrue(all(values for values in terms.values()))

        manifest = json.loads(
            (ROOT / "data" / "exposure_revision_manifest.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertEqual(
            manifest.get("ui_only_catalog_files"),
            [],
        )
        self.assertEqual(
            manifest.get("additional_catalog_files"),
            [
                "data/additionalExposure.json",
                "data/additionalExposureV2.json",
            ],
        )
        self.assertIn("additionalExposureV2.json", manifest["additional_catalog_rule"])
        self.assertNotIn("excluded", manifest["additional_catalog_rule"].casefold())

    def test_removed_diet_pills_are_absent_from_canonical_and_search_vocabularies(self):
        terms = monthly.exposure_terms()
        canonical = {name.casefold() for name in terms}
        searchable = {
            term.casefold()
            for exposure_terms in terms.values()
            for term in exposure_terms
        }

        for removed in ("Diet pill", "Diet pills"):
            with self.subTest(removed=removed):
                self.assertNotIn(removed.casefold(), canonical)
                self.assertNotIn(removed.casefold(), searchable)

    def test_vitamin_b6_effective_terms_include_short_intake_and_vitamer_forms(self):
        terms = set(monthly.exposure_terms()["Vitamin B6"])

        self.assertTrue(
            {
                "B6",
                "dietary vitamin B6",
                "vitamin B6 intake",
                "total vitamin B6 intake",
                "vitamin B6 supplement",
                "vitamin B6 supplementation",
                "pyridoxine intake",
                "pyridoxine supplement",
                "pyridoxine supplementation",
                "pyridoxal",
                "pyridoxamine",
                "pyridoxol",
                "pyridoxine 5'-phosphate",
                "pyridoxine phosphate",
                "pyridoxamine 5'-phosphate",
                "pyridoxamine phosphate",
            }.issubset(terms)
        )

    def test_bacterial_species_expose_both_reviewed_genus_initial_forms(self):
        expected_species = {
            "Akkermansia muciniphila",
            "Bacillus coagulans",
            "Bacillus subtilis",
            "Bifidobacterium animalis subsp. lactis",
            "Bifidobacterium bifidum",
            "Lactobacillus acidophilus",
            "Lactobacillus gasseri",
            "Lactobacillus plantarum",
            "Lactobacillus rhamnosus",
            "Lactobacillus salivarius",
            "Streptococcus thermophilus",
        }
        configured = {
            name
            for name, entry in self.additional.items()
            if entry.get("taxonomy") == "bacterial_species"
        }
        self.assertEqual(configured, expected_species)

        effective = monthly.exposure_terms()
        for species in sorted(expected_species):
            genus, remainder = species.split(" ", 1)
            spaced = f"{genus[0]}. {remainder}"
            compact = f"{genus[0]}.{remainder}"
            with self.subTest(species=species):
                self.assertEqual(
                    monthly.bacterial_genus_initial_aliases(
                        species, self.additional[species]
                    ),
                    [spaced, compact],
                )
                self.assertIn(spaced, effective[species])
                self.assertIn(compact, effective[species])

    def test_bacterial_alias_generation_is_opt_in_and_rejects_genus_only_names(self):
        self.assertEqual(
            monthly.bacterial_genus_initial_aliases(
                "Lactobacillus",
                {"taxonomy": "bacterial_species"},
            ),
            [],
        )
        self.assertEqual(
            monthly.bacterial_genus_initial_aliases(
                "Saccharomyces boulardii",
                {"kind": "atomic"},
            ),
            [],
        )
        self.assertNotIn("L.", monthly.exposure_terms()["Lactobacillus"])

    def test_v2_core_alias_resolves_to_its_canonical_exposure(self):
        self.assertEqual(
            meta_analysis.get_canonical_name("30/30/30 diet"),
            "30-30-30 diet",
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
