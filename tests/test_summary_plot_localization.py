import hashlib
import inspect
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import app as web_app
from effect_measure import load_disease_registry
from scripts import build_summary_plots
from scripts.plot_localization import (
    category_label,
    disease_label,
    exposure_label,
    supported_languages,
    text as plot_text,
    validate_localizations,
)


REPO_ROOT = Path(__file__).resolve().parents[1]
CARDIOVASCULAR_DISEASES = tuple(
    str(record["canonical_name"]) for record in load_disease_registry()
)
EXPECTED_CARDIOVASCULAR_DISEASES = (
    "Cardiovascular disease",
    "Atherosclerotic cardiovascular disease",
    "Coronary heart disease",
    "Myocardial infarction",
    "Non-ST elevation myocardial infarction",
    "ST-elevation myocardial infarction",
    "Stroke",
    "Ischemic stroke",
    "Hemorrhagic stroke",
    "Heart failure",
    "Heart failure with reduced ejection fraction",
    "Heart failure with preserved ejection fraction",
    "Atrial fibrillation",
    "Peripheral artery disease",
    "Aortic stenosis",
    "Venous thromboembolism",
)


class SummaryPlotLocalizationTests(unittest.TestCase):
    def test_checkout_directory_name_does_not_control_localization(self):
        with tempfile.TemporaryDirectory(prefix='renamed-checkout-') as temporary:
            root = Path(temporary)
            (root / 'CVDcombined.csv').write_bytes((REPO_ROOT / 'CVDcombined.csv').read_bytes())
            self.assertEqual(supported_languages(root), supported_languages(REPO_ROOT))

    @classmethod
    def setUpClass(cls):
        cls.inventory = build_summary_plots.inventory(REPO_ROOT / "Cached_results")
        cls.exposures = {
            exposure for caches in cls.inventory.values() for _, exposure in caches
        }

    def test_all_sixteen_cardiovascular_disease_labels_are_localized(self):
        self.assertEqual(CARDIOVASCULAR_DISEASES, EXPECTED_CARDIOVASCULAR_DISEASES)
        for disease in CARDIOVASCULAR_DISEASES:
            for locale in supported_languages(REPO_ROOT):
                with self.subTest(disease=disease, locale=locale):
                    self.assertTrue(disease_label(disease, locale))

    def test_every_visible_plot_value_has_a_translation_or_safe_fallback(self):
        categories = {
            build_summary_plots.exposure_category(exposure)
            for exposure in self.exposures
        }
        validate_localizations(
            REPO_ROOT,
            exposures=self.exposures,
            diseases=CARDIOVASCULAR_DISEASES,
            categories=categories,
        )
        for locale in supported_languages(REPO_ROOT):
            self.assertTrue(plot_text("effect_size", locale))
            self.assertTrue(category_label("Other", locale))
            self.assertTrue(exposure_label(REPO_ROOT, "vitamin_d", locale))

    def test_all_exposure_catalogues_resolve_to_reviewed_english_names(self):
        for relative_path in (
            Path("data") / "synonyms_cache.json",
            Path("data") / "additionalExposure.json",
            Path("data") / "additionalExposureV2.json",
        ):
            catalog = json.loads((REPO_ROOT / relative_path).read_text(encoding="utf-8"))
            for canonical_name in catalog:
                slug = build_summary_plots.safe_component(canonical_name)
                with self.subTest(catalog=str(relative_path), exposure=canonical_name):
                    self.assertEqual(
                        exposure_label(REPO_ROOT, slug, "en"),
                        "Olive oil" if canonical_name == "Olive oil intake" else canonical_name,
                    )

    def test_untranslated_additional_exposure_uses_canonical_english_fallback(self):
        additional = json.loads(
            (REPO_ROOT / "data" / "additionalExposure.json").read_text(
                encoding="utf-8"
            )
        )
        translations = json.loads(
            (REPO_ROOT / "static" / "i18n-translations.json").read_text(
                encoding="utf-8"
            )
        )
        canonical_name = next(name for name in additional if name not in translations)
        slug = build_summary_plots.safe_component(canonical_name)
        for locale in set(supported_languages(REPO_ROOT)) - {"en"}:
            with self.subTest(exposure=canonical_name, locale=locale):
                self.assertEqual(
                    exposure_label(REPO_ROOT, slug, locale), canonical_name
                )

    def test_inventory_accepts_disease_and_legacy_cancer_fields(self):
        with tempfile.TemporaryDirectory() as temporary:
            cache_root = Path(temporary)
            fixtures = (
                ("alpha", "pad_incidence_true_all.json", "disease", "PAD"),
                ("beta", "stroke_incidence_true_all.json", "cancer", "Stroke"),
            )
            for exposure, filename, field, disease in fixtures:
                path = cache_root / exposure / filename
                path.parent.mkdir(parents=True)
                path.write_text(
                    json.dumps({field: disease, "studies": [{"Study": "Example"}]}),
                    encoding="utf-8",
                )

            result = build_summary_plots.inventory(cache_root)

        self.assertEqual(
            set(result), {"Peripheral artery disease", "Stroke"}
        )
        self.assertEqual(result["Peripheral artery disease"][0][1], "alpha")
        self.assertEqual(result["Stroke"][0][1], "beta")

    def test_inventory_omits_zero_inclusion_authoritative_caches(self):
        with tempfile.TemporaryDirectory() as temporary:
            cache_path = (
                Path(temporary)
                / "new_atomic_exposure"
                / "stroke_incidence_true_all.json"
            )
            cache_path.parent.mkdir(parents=True)
            cache_path.write_text(
                json.dumps(
                    {
                        "disease": "Stroke",
                        "studies": [],
                        "revision_updates": [
                            {"mode": "all_history_authoritative"}
                        ],
                    }
                ),
                encoding="utf-8",
            )
            self.assertEqual(build_summary_plots.inventory(Path(temporary)), {})

    def test_summary_totals_use_the_same_direct_only_pooling_frame(self):
        studies = [
            {
                "Study": "Direct CHD estimate",
                "PMID": "1",
                "Effect ID": "direct-chd",
                "Direct Disease": "Coronary heart disease",
                "Displayed Disease": "Coronary heart disease",
                "Disease Hierarchy Inherited": False,
                "pool_in_parent_meta_analysis": True,
                "pool_in_disease_parent_meta_analysis": True,
                "pool_in_exposure_parent_meta_analysis": True,
                "Effect Type": "RR",
                "Effect Size": 1.2,
                "Lower CI": 1.1,
                "Upper CI": 1.3,
                "Cases": 100,
                "Sample Size": 1000,
                "Quality Score": "Good",
            },
            {
                "Study": "Inherited MI estimate",
                "PMID": "2",
                "Effect ID": "inherited-mi",
                "Direct Disease": "Myocardial infarction",
                "Displayed Disease": "Coronary heart disease",
                "Disease Hierarchy Inherited": True,
                "pool_in_parent_meta_analysis": False,
                "pool_in_disease_parent_meta_analysis": False,
                "pool_in_exposure_parent_meta_analysis": True,
                "Effect Type": "RR",
                "Effect Size": 3.0,
                "Lower CI": 2.5,
                "Upper CI": 3.5,
                "Cases": 200,
                "Sample Size": 2000,
                "Quality Score": "Good",
            },
        ]
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "cache.json"
            path.write_text(json.dumps({"studies": studies}), encoding="utf-8")
            row = build_summary_plots.summarize_cache(
                path, "Coronary heart disease", "vitamin_d", dietary=False
            )

        self.assertEqual(row["number studies"], 1)
        self.assertEqual(row["total N"], 1000)
        self.assertEqual(row["total Cases"], 100)
        self.assertEqual(row["evidence records"], 2)
        self.assertEqual(row["unique articles"], 2)
        self.assertEqual(row["inherited endpoint records"], 1)

    def test_empty_repository_build_writes_an_empty_manifest(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            plot_root = root / "Plot"
            manifest = build_summary_plots.build(
                root / "Cached_results", plot_root, languages=("en",)
            )
            saved = json.loads(
                (plot_root / "summary_manifest.json").read_text(encoding="utf-8")
            )

        self.assertEqual(manifest["scopes"], {})
        self.assertEqual(saved["scopes"], {})
        self.assertEqual(saved["languages"], ["en"])

    def test_build_keeps_multiple_disease_scopes_in_one_manifest(self):
        def summary_row(_path, _disease, exposure, _dietary, keep_latest_cohort=False):
            pooled = 0.9 if exposure == "vitamin_d" else 1.1
            return {
                "Exposure": exposure,
                "number studies": 3,
                "Pooled RR": pooled,
                "lower CI RR": pooled - 0.1,
                "upper CI RR": pooled + 0.1,
                "lower PI RR": pooled - 0.2,
                "upper PI RR": pooled + 0.2,
                "I^2 (%)": 20.0,
                "eggers p-value": 0.2,
                "total N": 1000,
                "total Cases": 100,
                "category": build_summary_plots.exposure_category(exposure),
            }

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for exposure, disease in (
                ("vitamin_d", "Coronary heart disease"),
                ("lycopene", "Stroke"),
            ):
                path = root / "Cached_results" / exposure / (
                    f"{build_summary_plots.safe_component(disease)}_incidence_true_all.json"
                )
                path.parent.mkdir(parents=True)
                path.write_text(
                    json.dumps({"disease": disease, "studies": [{"Study": "Example"}]}),
                    encoding="utf-8",
                )

            with (
                patch.object(build_summary_plots, "summarize_cache", side_effect=summary_row),
                patch.object(build_summary_plots, "workbook"),
                patch.object(build_summary_plots, "forest_plot", return_value=1),
                patch.object(build_summary_plots, "heterogeneity_plot", return_value=1),
            ):
                manifest = build_summary_plots.build(
                    root / "Cached_results", root / "Plot", languages=("en",)
                )

        self.assertEqual(
            set(manifest["scopes"]), {"coronary_heart_disease", "stroke"}
        )
        for scope in manifest["scopes"].values():
            self.assertEqual(scope["workbooks"]["combined"]["exposure_count"], 1)
            self.assertTrue(all(plot["available"] for plot in scope["plots"].values()))

    def test_targeted_build_preserves_unrelated_manifest_scopes(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            cache = root / "Cached_results" / "alcohol" / "stroke_incidence_true_all.json"
            cache.parent.mkdir(parents=True)
            cache.write_text(json.dumps({"disease": "Stroke", "studies": [{"Study": "Example"}]}))
            plot_root = root / "Plot"
            plot_root.mkdir()
            unrelated = {"label": "Heart failure", "sentinel": "unchanged"}
            (plot_root / "summary_manifest.json").write_text(json.dumps({
                "schema_version": 2,
                "languages": ["en"],
                "scopes": {"heart_failure": unrelated},
            }))

            row = {
                "Exposure": "alcohol", "number studies": 2, "Pooled RR": 1.1,
                "lower CI RR": 1.0, "upper CI RR": 1.2, "lower PI RR": 0.9,
                "upper PI RR": 1.3, "I^2 (%)": 5.0, "eggers p-value": 0.5,
                "total N": 100, "total Cases": 10, "category": "Other",
            }
            with (
                patch.object(build_summary_plots, "summarize_cache", return_value=row),
                patch.object(build_summary_plots, "workbook"),
                patch.object(build_summary_plots, "forest_plot", return_value=1),
                patch.object(build_summary_plots, "heterogeneity_plot", return_value=1),
            ):
                manifest = build_summary_plots.build(
                    root / "Cached_results", plot_root, languages=("en",),
                    only_scopes={"stroke"},
                )

            self.assertEqual(manifest["scopes"]["heart_failure"], unrelated)
            self.assertIn("stroke", manifest["scopes"])

    def test_vitamin_k_children_share_the_vitamin_summary_group(self):
        expected = {"vitamin_k", "vitamin_k1", "vitamin_k2", "vitamin_k3"}
        self.assertTrue(
            expected <= build_summary_plots.CATEGORY_MEMBERS["Vitamins A, C, D, E, K"]
        )

    def test_new_exposure_subtypes_use_specific_summary_groups(self):
        expected = {
            "zeaxanthin": "Carotenoids",
            "alpha_linolenic_acid": "Fatty Acids & Lipids",
            "docosahexaenoic_acid": "Fatty Acids & Lipids",
            "eicosapentaenoic_acid": "Fatty Acids & Lipids",
            "monounsaturated_fat_mufa": "Fatty Acids & Lipids",
            "polyunsaturated_fat_pufa": "Fatty Acids & Lipids",
            "olive_oil_intake": "Fatty Acids & Lipids",
            "olive_oil": "Fatty Acids & Lipids",
            "genistein": "Phytoestrogens",
            "ginkgo_biloba": "Herbal & Botanical",
            "animal_protein_intake": "Metabolites & Amino Acids",
            "l_tyrosine": "Metabolites & Amino Acids",
            "l_valine": "Metabolites & Amino Acids",
        }
        self.assertEqual(
            {slug: build_summary_plots.exposure_category(slug) for slug in expected},
            expected,
        )
        self.assertEqual(build_summary_plots.exposure_category("olive"), "Fruits & Vegetables")
        self.assertEqual(exposure_label(REPO_ROOT, "olive_oil_intake", "en"), "Olive oil")

    def test_heterogeneity_plot_uses_direct_colored_exposure_labels(self):
        source = inspect.getsource(build_summary_plots.heterogeneity_plot)
        self.assertIn("ax.annotate", source)
        self.assertIn("exposure_label", source)
        self.assertIn('color=label["color"]', source)
        self.assertIn('CATEGORY_COLORS.get(category, CATEGORY_COLORS["Other"])', source)
        self.assertIn('row.get("Preprint sources"', source)
        self.assertIn("point and label colors identify exposure groups", plot_text("effect_diagnostic_caption", "en"))
        self.assertIn('textcoords="offset points"', source)
        self.assertIn("finish_diagnostic", source)
        self.assertNotIn("arrowprops", source)
        self.assertNotIn('textcoords="axes fraction"', source)

    def test_zero_heterogeneity_estimates_remain_in_diagnostic_plot(self):
        rows = [
            {
                "Exposure": "lycopene",
                "number studies": 3,
                "Pooled RR": 0.9,
                "I^2 (%)": 0.0,
                "category": "Carotenoids",
            },
            {
                "Exposure": "vitamin_d",
                "number studies": 4,
                "Pooled RR": 1.1,
                "I^2 (%)": 0.0,
                "category": "Vitamins A, C, D, E, K",
            },
        ]
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "zero-heterogeneity.pdf"
            count = build_summary_plots.heterogeneity_plot(
                output, rows, "Stroke", "effect"
            )
            self.assertEqual(count, 2)
            self.assertTrue(output.is_file())

    def test_close_label_placement_keeps_every_label_beside_its_marker(self):
        import math
        from matplotlib.backends.backend_agg import FigureCanvasAgg
        from matplotlib.figure import Figure

        marker_size = 81.0
        marker_radius = math.sqrt(marker_size) / 2.0
        candidates = build_summary_plots._close_label_candidates(
            (100.0, 100.0), 60.0, 12.0, marker_size, 100.0
        )
        self.assertTrue(candidates)
        for candidate in candidates:
            self.assertGreaterEqual(math.hypot(candidate[0], candidate[1]), marker_radius)
            self.assertLessEqual(math.hypot(candidate[0], candidate[1]), marker_radius + 3.0)

        figure = Figure(figsize=(4, 3), dpi=100)
        FigureCanvasAgg(figure)
        axis = figure.add_subplot()
        axis.set(xlim=(0, 1), ylim=(0, 1))
        labels = []
        for x, y, name in ((0.5, 0.5, "Vitamin A"), (0.5, 0.5, "Vitamin D"),
                           (0.5, 0.5, "Lycopene"), (0.985, 0.985, "Alpha-linolenic acid")):
            annotation = axis.annotate(name, (x, y), xytext=(0, 0), textcoords="offset points")
            labels.append({"x": x, "y": y, "marker_size": marker_size, "annotation": annotation})
        build_summary_plots._place_close_labels(figure, axis, labels)
        self.assertEqual(len(axis.texts), len(labels))
        for label in labels:
            annotation = label["annotation"]
            self.assertEqual(annotation.xy, (label["x"], label["y"]))
            self.assertTrue(annotation.get_visible())
            self.assertIsNone(annotation.arrow_patch)
            distance = math.hypot(*annotation.get_position())
            self.assertGreaterEqual(distance, marker_radius)
            self.assertLessEqual(distance, marker_radius + 3.0)
        figure.clear()

    def test_forest_marks_intervals_that_continue_beyond_the_axis(self):
        axis = Mock()
        truncated = build_summary_plots._draw_bounded_interval(
            axis,
            0.01,
            50.0,
            1.0,
            0.05,
            20.0,
            color="#123456",
            linewidth=1.5,
        )
        self.assertTrue(truncated)
        self.assertEqual(axis.plot.call_args.args[0], [0.05, 20.0])
        self.assertEqual(
            {call.kwargs["marker"] for call in axis.scatter.call_args_list},
            {"<", ">"},
        )

    def test_log_ticks_use_plain_numbers_for_cjk_font_compatibility(self):
        self.assertEqual(build_summary_plots._plain_log_tick(0.1, 0), "0.1")
        self.assertEqual(build_summary_plots._plain_log_tick(1.0, 0), "1")

    def test_summary_page_is_graceful_without_a_built_manifest(self):
        with tempfile.TemporaryDirectory() as temporary, patch.object(
            web_app,
            "SUMMARY_MANIFEST_FILE",
            str(Path(temporary) / "missing-summary-manifest.json"),
        ):
            client = web_app.app.test_client()
            response = client.get("/summary")
            response_data = response.data
            status_code = response.status_code
            response.close()

        self.assertEqual(status_code, 200)
        self.assertIn(b"Summary plots are not available yet", response_data)
        self.assertIn(b"MetaHeart", response_data)
        self.assertIn(b"Cardiovascular disease", response_data)

    def test_summary_route_serves_declared_localized_pdf(self):
        filename = "forest_protective_stroke.pdf"
        with tempfile.TemporaryDirectory() as temporary:
            plot_root = Path(temporary) / "Plot" / "cohort_latest"
            localized = plot_root / "locales" / "zh-CN" / filename
            localized.parent.mkdir(parents=True)
            (plot_root / filename).write_bytes(b"english-pdf")
            localized.write_bytes(b"chinese-pdf")
            manifest_path = plot_root / "summary_manifest.json"
            manifest_path.write_text(
                json.dumps(
                    {
                        "keep_latest_cohort": True,
                        "cohort_registry_sha256": hashlib.sha256(
                            (REPO_ROOT / "data/cohort_registry.json").read_bytes()).hexdigest(),
                        "cohort_record_metadata_sha256": hashlib.sha256(
                            (REPO_ROOT / "data/cohort_record_metadata.json").read_bytes()).hexdigest(),
                        "scopes": {
                            "stroke": {
                                "plots": {
                                    "forest-protective": {
                                        "available": True,
                                        "filename": filename,
                                        "locales": {
                                            "en": filename,
                                            "zh-CN": f"locales/zh-CN/{filename}",
                                        },
                                    }
                                }
                            }
                        }
                    }
                ),
                encoding="utf-8",
            )
            with (
                patch.object(web_app, "PLOT_DIR", str(plot_root.parent)),
                patch.object(web_app, "SUMMARY_MANIFEST_FILE", str(plot_root.parent / "summary_manifest.json")),
            ):
                client = web_app.app.test_client()
                response = client.get(
                    "/summary/plots/stroke/forest-protective?lang=zh-CN"
                )
                response_data = response.data
                status_code = response.status_code
                cache_control = response.headers["Cache-Control"]
                response.close()

        self.assertEqual(status_code, 200)
        self.assertEqual(response_data, b"chinese-pdf")
        self.assertIn("no-store", cache_control)

    def test_ui_and_plot_builder_support_the_same_languages(self):
        self.assertEqual(
            web_app.SUMMARY_PLOT_LANGUAGES,
            set(supported_languages(REPO_ROOT)) - {"en"},
        )

    def test_summary_markup_is_metaheart_and_disease_agnostic(self):
        page = (REPO_ROOT / "templates" / "summary.html").read_text(encoding="utf-8")
        javascript = (REPO_ROOT / "static" / "i18n.js").read_text(encoding="utf-8")
        self.assertIn("MetaHeart", page)
        self.assertIn("selected_scope_label", page)
        self.assertIn('name="disease"', page)
        self.assertIn("data-localized-plot", page)
        self.assertIn("updateLocalizedPlotUrls", javascript)
        self.assertIn("plot_reload", javascript)
        self.assertNotIn("MetaVir", page)
        self.assertNotIn("Prostate", page)

    def test_summary_figure_ui_text_is_translated_in_every_locale(self):
        catalog = json.loads(
            (REPO_ROOT / "static" / "i18n-translations.json").read_text(
                encoding="utf-8"
            )
        )
        locales = set(supported_languages(REPO_ROOT)) - {"en"}
        for source in (
            "Effect size vs heterogeneity",
            "Egger's test vs heterogeneity",
            "Open full-size plot ↗",
            "PDF preview is unavailable.",
        ):
            self.assertEqual(set(catalog[source]), locales)
            self.assertTrue(all(catalog[source].values()))

    def test_summary_selector_and_metaheart_copy_are_translated(self):
        catalog = json.loads(
            (REPO_ROOT / "static" / "i18n-translations.json").read_text(
                encoding="utf-8"
            )
        )
        locales = set(supported_languages(REPO_ROOT)) - {"en"}
        sources = CARDIOVASCULAR_DISEASES + (
            "Evidence Summary | MetaHeart",
            "Compare pooled incidence estimates across exposure categories.",
            "View summary",
            "All eligible exposure evidence",
            "Random-effects estimates grouped by exposure category.",
        )
        for source in sources:
            with self.subTest(source=source):
                self.assertEqual(set(catalog[source]), locales)
                self.assertTrue(all(catalog[source].values()))


if __name__ == "__main__":
    unittest.main()
