import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from scripts import cost_accounting
from scripts import dual_screening


class CostAccountingTests(unittest.TestCase):
    def test_list_price_uses_cached_input_as_input_subset(self):
        usage = {
            "input_tokens": 1_000_000,
            "cached_input_tokens": 250_000,
            "output_tokens": 100_000,
        }
        # 750k * $0.20/MTok + 250k * $0.02/MTok + 100k * $1.20/MTok
        self.assertAlmostEqual(
            cost_accounting.estimated_cost_usd(usage, "gpt-5.6-luna"),
            0.275,
        )
        self.assertAlmostEqual(
            cost_accounting.estimated_cost_usd(usage, "gpt-5.6-sol"),
            6.875,
        )

    def test_actual_response_usage_is_allocated_without_changing_totals(self):
        usage = dual_screening.empty_usage("gpt-5.6-luna")
        response = SimpleNamespace(
            usage=SimpleNamespace(
                input_tokens=101,
                input_tokens_details=SimpleNamespace(cached_tokens=20),
                output_tokens=50,
                output_tokens_details=SimpleNamespace(reasoning_tokens=11),
            )
        )
        dual_screening._add_usage(
            usage,
            response,
            {"Tomato": 2, "Coffee": 1},
        )

        self.assertEqual(usage["calls"], 1)
        self.assertEqual(usage["input_tokens"], 101)
        self.assertEqual(usage["cached_input_tokens"], 20)
        self.assertEqual(usage["output_tokens"], 50)
        self.assertEqual(usage["reasoning_tokens"], 11)
        by_exposure = usage["by_exposure"]
        for field in (
            "input_tokens",
            "cached_input_tokens",
            "output_tokens",
            "reasoning_tokens",
        ):
            self.assertEqual(
                sum(item[field] for item in by_exposure.values()),
                usage[field],
            )
        self.assertGreater(
            by_exposure["Tomato"]["input_tokens"],
            by_exposure["Coffee"]["input_tokens"],
        )
        self.assertTrue(
            all(
                item["cached_input_tokens"] <= item["input_tokens"]
                for item in by_exposure.values()
            )
        )

    def test_litellm_chat_usage_aliases_and_dict_details_are_supported(self):
        usage = dual_screening.empty_usage("gpt-5.6-luna")
        response = SimpleNamespace(
            usage={
                "prompt_tokens": 40,
                "prompt_tokens_details": {"cached_tokens": 12},
                "completion_tokens": 9,
                "completion_tokens_details": {"reasoning_tokens": 3},
            }
        )
        dual_screening._add_usage(usage, response, {"Tomato": 1})
        self.assertEqual(usage["input_tokens"], 40)
        self.assertEqual(usage["cached_input_tokens"], 12)
        self.assertEqual(usage["output_tokens"], 9)
        self.assertEqual(usage["reasoning_tokens"], 3)

    def test_report_lists_zero_candidate_rows_and_per_stage_actual_usage(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            output = root / "data" / "monthly_updates" / "run"
            (root / "static").mkdir(parents=True)
            output.mkdir(parents=True)
            (root / "static" / "exposures.json").write_text(
                json.dumps(["Coffee", "Pepper (Capsicum)", "Tomato"]),
                encoding="utf-8",
            )
            (output / "candidates.json").write_text(
                json.dumps(
                    {
                        "publication_date_start": "2026-07-01",
                        "publication_date_end": "2026-07-31",
                        "articles": [
                            {
                                "candidate_contexts": [
                                    {
                                        "exposure": "Tomato",
                                        "cancer": "Prostate cancer",
                                    }
                                ]
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            (output / "chatgpt_first_screen_progress.json").write_text(
                json.dumps(
                    {
                        "usage": {
                            "model": "gpt-5.6-luna",
                            "calls": 1,
                            "input_tokens": 100,
                            "cached_input_tokens": 20,
                            "output_tokens": 50,
                            "reasoning_tokens": 10,
                            "by_exposure": {
                                "Tomato": {
                                    "calls": 1,
                                    "input_tokens": 100,
                                    "cached_input_tokens": 20,
                                    "output_tokens": 50,
                                    "reasoning_tokens": 10,
                                }
                            },
                        }
                    }
                ),
                encoding="utf-8",
            )
            (output / "chatgpt_second_screen.json").write_text(
                json.dumps(
                    {
                        "usage": {
                            "model": "gpt-5.6-sol",
                            "calls": 1,
                            "input_tokens": 200,
                            "cached_input_tokens": 0,
                            "output_tokens": 20,
                            "reasoning_tokens": 0,
                            "by_exposure": {
                                "Tomato": {
                                    "calls": 1,
                                    "input_tokens": 200,
                                    "cached_input_tokens": 0,
                                    "output_tokens": 20,
                                    "reasoning_tokens": 0,
                                }
                            },
                        }
                    }
                ),
                encoding="utf-8",
            )

            path = cost_accounting.write_cost_report(output, root)
            report = path.read_text(encoding="utf-8")

        self.assertIn("Coffee | no | $0.000000 | $0.000000 | $0.000000", report)
        self.assertIn(
            "Tomato | yes | $0.000076 | $0.001600 | $0.001676",
            report,
        )
        self.assertIn("First title/abstract/MeSH screen", report)
        self.assertIn("Detailed title/abstract/MeSH screen", report)
        self.assertIn("may differ from the amount billed by the Cornell gateway", report)
        self.assertNotIn("cornell-secret-value", report)

    def test_historical_report_labels_no_lower_limit_and_lists_all_228_exposures(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            output = root / "data" / "historical_updates" / "through_2026-06-30"
            (root / "static").mkdir(parents=True)
            output.mkdir(parents=True)
            exposures = [f"Exposure {index:03d}" for index in range(1, 229)]
            (root / "static" / "exposures.json").write_text(
                json.dumps(exposures),
                encoding="utf-8",
            )
            (output / "candidates.json").write_text(
                json.dumps(
                    {
                        "publication_date_start": None,
                        "publication_date_end": "2026-06-30",
                        "articles": [],
                    }
                ),
                encoding="utf-8",
            )

            report = cost_accounting.render_cost_report(
                output,
                root,
                updated_at="2026-08-16T12:00:00+08:00",
            )

        self.assertIn(
            "Run: no lower publication-date limit through 2026-06-30",
            report,
        )
        self.assertIn("gpt-5.6-luna | $0.20 | $0.02 | $1.20", report)
        rows = [
            line
            for line in report.splitlines()
            if line.startswith("Exposure ") and " | no | " in line
        ]
        self.assertEqual(len(rows), 228)
        self.assertTrue(
            all(line.endswith("$0.000000 | $0.000000 | $0.000000") for line in rows)
        )

    def test_candidate_summary_streams_small_chunks_and_ignored_metadata(self):
        with tempfile.TemporaryDirectory() as temporary:
            candidate_path = Path(temporary) / "candidates.json"
            candidate_path.write_text(
                json.dumps(
                    {
                        "publication_date_start": None,
                        "search_completion": [
                            {"query": "ignored-" + ("x" * 200)},
                            {"nested": {"values": list(range(50))}},
                        ],
                        "articles": [
                            {
                                "abstract": "large-field-" + ("y" * 300),
                                "candidate_contexts": [
                                    {"exposure": "Tomato"},
                                    {"exposure": "Coffee"},
                                ],
                            },
                            {
                                "candidate_contexts": [
                                    {"exposure": "Tomato"},
                                    {"exposure": ""},
                                ]
                            },
                        ],
                        "publication_date_end": "2026-06-30",
                    }
                ),
                encoding="utf-8",
            )

            metadata, exposures = cost_accounting._candidate_summary(
                candidate_path,
                chunk_size=7,
            )

        self.assertEqual(
            metadata,
            {
                "publication_date_start": None,
                "publication_date_end": "2026-06-30",
            },
        )
        self.assertEqual(exposures, {"Coffee", "Tomato"})

    def test_all_cost_reports_share_one_streamed_snapshot(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            output = root / "data" / "monthly_updates" / "run"
            report_path = root / "data" / "monthly_reports" / "run" / "cost.txt"
            (root / "static").mkdir(parents=True)
            (root / "data").mkdir(exist_ok=True)
            output.mkdir(parents=True)
            (root / "static" / "exposures.json").write_text(
                json.dumps(["Coffee", "Tomato"]),
                encoding="utf-8",
            )
            (root / "data" / "additionalExposure.json").write_text(
                json.dumps({"Coffee": ["coffee"]}),
                encoding="utf-8",
            )
            (root / "data" / "additionalExposureV2.json").write_text(
                "{}",
                encoding="utf-8",
            )
            (output / "candidates.json").write_text(
                json.dumps(
                    {
                        "publication_date_start": "2026-07-01",
                        "publication_date_end": "2026-07-31",
                        "search_completion": [{"query": "z" * 5000}],
                        "articles": [
                            {
                                "pmid": "1",
                                "abstract": "a" * 5000,
                                "candidate_contexts": [{"exposure": "Tomato"}],
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            usage = {
                "model": "gpt-5.6-luna",
                "calls": 1,
                "input_tokens": 100,
                "cached_input_tokens": 0,
                "output_tokens": 10,
                "reasoning_tokens": 0,
                "by_exposure": {
                    "Tomato": {
                        "calls": 1,
                        "input_tokens": 100,
                        "cached_input_tokens": 0,
                        "output_tokens": 10,
                        "reasoning_tokens": 0,
                    }
                },
            }
            (output / "chatgpt_first_screen.json").write_text(
                json.dumps(
                    {
                        "schema_version": 2,
                        "usage": usage,
                        "results": [
                            {
                                "context_id": "1::Tomato::Cardiovascular disease",
                                "unused_large_field": "r" * 20_000,
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )

            original_load_json = cost_accounting.load_json

            def guarded_load_json(path, default):
                if path.name in {"candidates.json", "chatgpt_first_screen.json"}:
                    raise AssertionError(f"giant packet passed to json.load: {path}")
                return original_load_json(path, default)

            with (
                mock.patch.object(
                    cost_accounting,
                    "load_json",
                    side_effect=guarded_load_json,
                ),
                mock.patch.object(
                    cost_accounting,
                    "_candidate_summary",
                    wraps=cost_accounting._candidate_summary,
                ) as candidate_summary,
            ):
                root_path = cost_accounting.write_all_cost_reports(
                    output,
                    root,
                    report_path=report_path,
                )

            root_report = root_path.read_text(encoding="utf-8")
            mirrored_report = report_path.read_text(encoding="utf-8")
            additional_exists = (root / "additionalExposureCost.txt").is_file()

        self.assertEqual(candidate_summary.call_count, 1)
        self.assertEqual(root_report, mirrored_report)
        self.assertIn("Tomato | yes |", root_report)
        self.assertIn("First title/abstract/MeSH screen", root_report)
        self.assertTrue(additional_exists)
        self.assertNotIn("after each retained API response", root_report)


if __name__ == "__main__":
    unittest.main()
