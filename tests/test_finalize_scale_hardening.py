import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import dual_screening as screening
from scripts import monthly_evidence_update as monthly
from tests import test_dual_screening as screening_fixture
from tests import test_monthly_artifact_validation as validation_fixture


class FinalizeScaleHardeningTests(unittest.TestCase):
    def _zero_run(self, root):
        fixture = validation_fixture.MonthlyArtifactValidationTests()
        updates, reports, output = fixture.build_zero_candidate_run(root)
        report_dir = reports / "2026-07-01_2026-07-31"
        return output, report_dir

    def test_finalize_reuses_one_expected_map_and_avoids_bulk_legacy_helpers(self):
        with tempfile.TemporaryDirectory() as temporary:
            output, reports = self._zero_run(temporary)
            with (
                patch.object(
                    monthly.dual_screening,
                    "expected_contexts",
                    wraps=screening.expected_contexts,
                ) as expected_contexts,
                patch.object(
                    monthly.dual_screening,
                    "validate_track_lineage",
                    side_effect=AssertionError("bulk lineage validator must not run"),
                ),
                patch.object(
                    monthly.dual_screening,
                    "finalize_track",
                    side_effect=AssertionError("bulk finalizer must not run"),
                ),
            ):
                final = monthly.finalize_evidence(output, reports)

            self.assertEqual(expected_contexts.call_count, 1)
            self.assertEqual(final["results"], [])
            self.assertEqual(
                json.loads((output / "exclusions.json").read_text())["records"],
                [],
            )

    def test_pre_full_text_reports_stream_exclusions_and_write_atomically(self):
        with tempfile.TemporaryDirectory() as temporary:
            output, reports = self._zero_run(temporary)
            calls = []
            original = monthly._write_json_record_stream

            def recording_write(path, metadata, records):
                self.assertNotIsInstance(records, (list, tuple, dict))
                calls.append(Path(path).name)
                return original(path, metadata, records)

            with patch.object(
                monthly,
                "_write_json_record_stream",
                side_effect=recording_write,
            ):
                summary = monthly.write_reports(output, reports)

            preliminary = json.loads(
                (output / "pre_full_text_exclusions.json").read_text()
            )

        self.assertEqual(calls, ["pre_full_text_exclusions.json"])
        self.assertEqual(preliminary["count"], 0)
        self.assertEqual(preliminary["records"], [])
        self.assertEqual(summary["eligible_contexts"], 0)

    def test_incremental_finalizer_matches_reference_content(self):
        candidates = screening_fixture.candidate()
        api = screening_fixture.FakeResponses(
            [
                screening_fixture.first_payload("123"),
                screening_fixture.second_include_payload("123"),
            ]
        )
        runtime = screening.TrackRuntime(
            "chatgpt",
            type("Client", (), {"responses": api})(),
            screening.CHATGPT_FIRST_MODEL,
            screening.CHATGPT_SECOND_MODEL,
            screening.CHATGPT_FULL_TEXT_MODEL,
            "responses",
        )
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "run"
            reports = Path(temporary) / "reports"
            monthly.save_json(output / "candidates.json", candidates)
            monthly.first_screen(output, runtimes={"chatgpt": runtime})
            monthly.second_screen(output, runtimes={"chatgpt": runtime})
            monthly.full_text_review(output, runtimes={"chatgpt": runtime})
            first = monthly.load_json(output / "chatgpt_first_screen.json", {})
            second = monthly.load_json(output / "chatgpt_second_screen.json", {})
            full_text = monthly.load_json(
                output / "chatgpt_full_text_review.json", {}
            )
            reference = screening.finalize_track(
                candidates, first, second, full_text, "chatgpt"
            )
            reference.update(
                screening.validate_track_lineage(
                    candidates,
                    first,
                    second,
                    full_text,
                    "chatgpt",
                    {
                        "first": screening.CHATGPT_FIRST_MODEL,
                        "second": screening.CHATGPT_SECOND_MODEL,
                        "full_text": screening.CHATGPT_FULL_TEXT_MODEL,
                    },
                )
            )

            monthly.finalize_evidence(output, reports)
            incremental = monthly.load_json(
                output / "chatgpt_final_screening.json", {}
            )

        reference.pop("created_at")
        incremental.pop("created_at")
        self.assertEqual(incremental, reference)


if __name__ == "__main__":
    unittest.main()
