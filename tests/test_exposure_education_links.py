"""Policy and localization contracts for dot-table educational links."""
from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from urllib.parse import quote_plus

import pytest

from scripts.exposure_education import (
    ExposureEducationRegistryError,
    decorate_exposure_education_links,
    load_registry,
    policy_for,
    resolve_exposure_education_link,
)
from scripts.exposure_taxonomy import key


ROOT = Path(__file__).resolve().parents[1]
CATALOGS = (
    ROOT / "static" / "exposures.json",
    ROOT / "data" / "additionalExposure.json",
    ROOT / "data" / "additionalExposureV2.json",
)

MEDLINEPLUS_URLS = {
    "antioxidants": "https://medlineplus.gov/antioxidants.html",
    "betaine": "https://medlineplus.gov/druginfo/meds/a608012.html",
    "botanical_dietary_supplements": "https://medlineplus.gov/herbalmedicine.html",
    "cannabidiol": "https://medlineplus.gov/druginfo/meds/a618051.html",
    "dash_diet": "https://medlineplus.gov/dasheatingplan.html",
    "glutamine": "https://medlineplus.gov/druginfo/meds/a617035.html",
    "gluten_free_diet": "https://medlineplus.gov/ency/patientinstructions/000813.htm",
    "herbal_dietary_supplements": "https://medlineplus.gov/herbalmedicine.html",
    "high_fiber_diet": "https://medlineplus.gov/ency/patientinstructions/000193.htm",
    "insoluble_dietary_fiber_intake": "https://medlineplus.gov/dietaryfiber.html",
    "lithium": "https://medlineplus.gov/druginfo/meds/a681039.html",
    "low_fodmap_diet": "https://medlineplus.gov/ency/patientinstructions/000984.htm",
    "low_glycemic_diet": "https://medlineplus.gov/ency/patientinstructions/000941.htm",
    "mediterranean_diet": "https://medlineplus.gov/ency/patientinstructions/000110.htm",
    "monounsaturated_fat_mufa": "https://medlineplus.gov/ency/patientinstructions/000785.htm",
    "non_nutritive_sweetener_intake": "https://medlineplus.gov/ency/article/007492.htm",
    "polyunsaturated_fat_pufa": "https://medlineplus.gov/ency/patientinstructions/000747.htm",
    "psyllium": "https://medlineplus.gov/druginfo/meds/a601104.html",
    "senna": "https://medlineplus.gov/druginfo/meds/a601112.html",
    "sodium_bicarbonate": "https://medlineplus.gov/druginfo/meds/a682001.html",
    "soluble_dietary_fiber_intake": "https://medlineplus.gov/dietaryfiber.html",
    "soy_isoflavones": "https://medlineplus.gov/ency/article/007204.htm",
    "total_dietary_fiber_intake": "https://medlineplus.gov/dietaryfiber.html",
    "ultra_processed_food_intake": "https://medlineplus.gov/ency/article/007847.htm",
}


def catalog_labels() -> list[str]:
    labels = []
    for path in CATALOGS:
        payload = json.loads(path.read_text(encoding="utf-8"))
        labels.extend(payload if isinstance(payload, list) else payload)
    return labels


def test_registry_has_an_explicit_policy_for_every_catalog_exposure():
    registry = load_registry()
    labels = catalog_labels()
    catalog = {key(label): label for label in labels}

    assert len(labels) == len(catalog) == 446
    assert set(registry["entries"]) == set(catalog)
    assert {identifier: entry["label"] for identifier, entry in registry["entries"].items()} == catalog
    assert registry["default_policy"]["policy"] == "needs_review"
    assert Counter(entry["policy"] for entry in registry["entries"].values()) == {
        "official_source": 374,
        "no_link": 52,
        "regional_wikipedia": 20,
    }


def test_user_no_link_and_regional_food_policies_are_explicit():
    registry = load_registry()
    entries = registry["entries"]

    expected_no_link = {
        "alcohol", "apple_cider_vinegar", "beetroot", "blueberry", "chocolate",
        "cinnamon", "clove", "cranberry", "dairy", "eggs", "energy_drinks",
        "garlic", "ginger", "grape", "grapefruit", "green_tea", "mushrooms",
        "oats", "olive", "olive_oil_intake", "papaya", "pomegranate", "red_meat",
        "soy", "tea", "tomato", "turmeric", "yogurt",
        "chia_seeds", "fermented_foods", "flax", "flaxseed", "hemp_seeds",
        "legumes", "pickled_vegetables", "processed_meat_intake",
        "sugar_sweetened_beverage_intake", "vegetable_and_seed_oil_intake",
        "whole_grain_intake", "caffeine", "cod_liver_oil", "fish_oil", "krill_oil",
        "animal_protein_intake", "dietary_protein_intake", "plant_protein_intake",
        "low_fat_diet", "low_sodium_diet", "plant_based_diet", "vegan_diet",
        "vegetarian_diet", "kimchi",
    }
    assert {
        identifier for identifier, entry in entries.items()
        if entry["policy"] == "no_link"
    } == expected_no_link
    assert all(entries[identifier]["links"] == {} for identifier in expected_no_link)
    assert entries["kimchi"]["policy"] == "no_link"
    assert entries["kimchi"]["links"] == {}

    expected_regional = {
        "acai", "bee_pollen", "bitter_melon", "goji", "green_coffee_beans",
        "kefir", "kombucha", "miso", "natto", "pu_erh_tea", "saffron",
        "sauerkraut", "sea_moss", "shiitake", "skyr", "soursop", "spearmint",
        "tart_cherry", "tempeh", "yerba_mate",
    }
    assert {
        identifier for identifier, entry in entries.items()
        if entry["policy"] == "regional_wikipedia"
    } == expected_regional
    assert all(entries[identifier]["links"].get("en") for identifier in expected_regional)


def test_technical_exposures_use_deterministic_nih_links_or_curated_direct_fact_sheets():
    entries = load_registry()["entries"]
    direct_slugs = {
        "beta_carotene": "VitaminA", "vitamin_a": "VitaminA",
        "vitamin_c": "VitaminC", "vitamin_d": "VitaminD", "vitamin_e": "VitaminE",
        "vitamin_k": "VitaminK", "vitamin_k1": "VitaminK",
        "vitamin_k2": "VitaminK",
        "folic_acid": "Folate", "nicotinamide": "Niacin",
        "nicotinic_acid": "Niacin", "vitamin_b3": "Niacin",
        "pyridoxal_5_phosphate_plp": "VitaminB6", "vitamin_b6": "VitaminB6",
        "vitamin_b1": "Thiamin", "vitamin_b12": "VitaminB12",
        "vitamin_b2": "Riboflavin", "vitamin_b5": "PantothenicAcid",
        "vitamin_b7": "Biotin", "calcium": "Calcium", "chromium": "Chromium",
        "copper": "Copper", "fluoride": "Fluoride", "iodine": "Iodine",
        "iron": "Iron", "magnesium": "Magnesium", "manganese": "Manganese",
        "molybdenum": "Molybdenum", "phosphorus": "Phosphorus",
        "potassium": "Potassium", "selenium": "Selenium", "zinc": "Zinc",
        "boron": "Boron", "carnitine": "Carnitine", "choline": "Choline",
        "multivitamin": "MVMS", "mineral_supplements": "MVMS",
        "probiotics": "Probiotics", "lactobacillus": "Probiotics",
        "bacillus_coagulans": "Probiotics", "bacillus_subtilis": "Probiotics",
        "bifidobacterium_animalis_subsp_lactis": "Probiotics",
        "bifidobacterium_bifidum": "Probiotics",
        "lactobacillus_acidophilus": "Probiotics",
        "lactobacillus_gasseri": "Probiotics",
        "lactobacillus_plantarum": "Probiotics",
        "lactobacillus_rhamnosus": "Probiotics",
        "lactobacillus_salivarius": "Probiotics",
        "saccharomyces_boulardii": "Probiotics",
        "streptococcus_thermophilus": "Probiotics",
        "alpha_linolenic_acid": "Omega3FattyAcids",
        "docosahexaenoic_acid": "Omega3FattyAcids",
        "eicosapentaenoic_acid": "Omega3FattyAcids",
        "omega_3_fatty_acids": "Omega3FattyAcids",
    }

    for exposure_id, entry in entries.items():
        if entry["policy"] != "official_source":
            continue
        english = entry["links"]["en"]
        if exposure_id in direct_slugs:
            assert english == {
                "url": f"https://ods.od.nih.gov/factsheets/{direct_slugs[exposure_id]}-Consumer/",
                "source": "NIH Office of Dietary Supplements",
            }
        elif exposure_id in MEDLINEPLUS_URLS:
            assert english == {
                "url": MEDLINEPLUS_URLS[exposure_id],
                "source": "MedlinePlus",
            }
        else:
            expected_query = quote_plus(f"{entry['label']} food sources")
            assert english == {
                "url": f"https://search.nih.gov/search?affiliate=nih&query={expected_query}",
                "source": "NIH",
            }


def test_real_registry_resolves_localized_links_and_english_fallbacks():
    acai = resolve_exposure_education_link("acai", "ko")
    assert acai == {
        "url": "https://ko.wikipedia.org/wiki/%EC%95%84%EC%82%AC%EC%9D%B4%EC%95%BC%EC%9E%90",
        "source": "Wikipedia",
        "locale": "ko",
        "fallback_locale": None,
    }
    bee_pollen = resolve_exposure_education_link("bee_pollen", "ko")
    assert bee_pollen["url"] == "https://en.wikipedia.org/wiki/Bee_pollen"
    assert bee_pollen["fallback_locale"] == "en"

    omega_3 = resolve_exposure_education_link("omega_3_fatty_acids", "zh-CN")
    assert omega_3 == {
        "url": "https://ods.od.nih.gov/factsheets/Omega3FattyAcids-Consumer/",
        "source": "NIH Office of Dietary Supplements",
        "locale": "zh-CN",
        "fallback_locale": "en",
    }
    betaine = resolve_exposure_education_link("betaine", "zh-TW")
    assert betaine == {
        "url": "https://medlineplus.gov/druginfo/meds/a608012.html",
        "source": "MedlinePlus",
        "locale": "zh-TW",
        "fallback_locale": "en",
    }
    assert resolve_exposure_education_link("kimchi", "zh-CN") is None


def test_official_sources_are_bound_to_their_reviewed_domains(tmp_path):
    registry = {
        "schema_version": 1,
        "supported_locales": ["en", "zh-CN", "zh-TW", "ko", "nl"],
        "default_policy": {
            "policy": "needs_review",
            "reason": "New catalog exposure; no link until review.",
        },
        "entries": {
            "example": {
                "label": "Example",
                "policy": "official_source",
                "reason": "fixture",
                "links": {
                    "en": {
                        "url": "https://example.org/not-medlineplus",
                        "source": "MedlinePlus",
                    }
                },
            }
        },
    }
    path = tmp_path / "registry.json"
    path.write_text(json.dumps(registry))
    with pytest.raises(ExposureEducationRegistryError, match="source/domain mismatch"):
        load_registry(path)


def test_new_exposures_fail_closed_until_reviewed():
    assert policy_for("A newly discovered nutrient")["policy"] == "needs_review"
    assert resolve_exposure_education_link("A newly discovered nutrient", "en") is None


def test_link_resolution_prefers_requested_locale_then_records_english_fallback():
    registry = {
        "default_policy": {"policy": "needs_review", "reason": "review first"},
        "entries": {
            "example": {
                "label": "Example",
                "policy": "official_source",
                "reason": "fixture",
                "links": {
                    "en": {"url": "https://example.org/en", "source": "Example Institute"},
                    "nl": {"url": "https://example.org/nl", "source": "Example Institute"},
                },
            }
        },
    }

    assert resolve_exposure_education_link("example", "nl", registry) == {
        "url": "https://example.org/nl",
        "source": "Example Institute",
        "locale": "nl",
        "fallback_locale": None,
    }
    assert resolve_exposure_education_link("example", "zh-CN", registry) == {
        "url": "https://example.org/en",
        "source": "Example Institute",
        "locale": "zh-CN",
        "fallback_locale": "en",
    }


def test_payload_decoration_does_not_mutate_the_saved_summary_snapshot():
    original = {"snapshot_id": "saved", "exposures": [{"id": "alcohol", "label": "Alcohol"}]}
    decorated = decorate_exposure_education_links(original, "ko")

    assert "education_link" not in original["exposures"][0]
    assert decorated["snapshot_id"] == "saved"
    assert decorated["exposures"] == [
        {"id": "alcohol", "label": "Alcohol", "education_link": None}
    ]
