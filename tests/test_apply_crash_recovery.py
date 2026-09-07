import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from scripts import dual_screening as screening
from scripts import monthly_evidence_update as monthly
from tests import test_monthly_artifact_validation as validation_fixture


class ApplyCrashRecoveryTests(unittest.TestCase):
    def test_canonical_digest_streams_without_materializing_json(self):
        payload = [{"context_id": str(index), "value": "cœur"} for index in range(5)]
        expected = hashlib.sha256(
            json.dumps(
                payload,
                sort_keys=True,
                ensure_ascii=False,
                separators=(",", ":"),
                default=str,
            ).encode("utf-8")
        ).hexdigest()
        with patch.object(
            monthly.json,
            "dumps",
            side_effect=AssertionError("canonical digest must stream"),
        ):
            actual = monthly._canonical_digest(payload)
        self.assertEqual(actual, expected)

    def test_apply_validates_stages_before_loading_canonical_packet(self):
        with tempfile.TemporaryDirectory() as temporary:
            fixture = validation_fixture.MonthlyArtifactValidationTests()
            _updates, reports, output = fixture.build_zero_candidate_run(temporary)
            report_dir = reports / "2026-07-01_2026-07-31"
            monthly.finalize_evidence(output, report_dir)
            cache_dir = Path(temporary) / "cache"
            loaded = []
            original_load = monthly.load_json

            def recording_load(path, default):
                loaded.append(Path(path).name)
                return original_load(path, default)

            with (
                patch.object(monthly, "CACHE_DIR", cache_dir),
                patch.object(monthly, "load_json", side_effect=recording_load),
                patch.object(
                    monthly.dual_screening,
                    "validate_track_lineage",
                    side_effect=AssertionError("bulk lineage validation must not run"),
                ),
                patch.object(
                    monthly.dual_screening,
                    "finalize_track",
                    side_effect=AssertionError("bulk finalization must not run"),
                ),
            ):
                result = monthly.apply_to_saved_results(output)

        full_index = loaded.index("chatgpt_full_text_review.json")
        final_indexes = [
            index
            for index, name in enumerate(loaded)
            if name == "final_screening.json"
        ]
        self.assertTrue(final_indexes)
        self.assertTrue(all(index > full_index for index in final_indexes))
        self.assertEqual(result["changes"], [])

    def test_rerun_repairs_stale_core_after_hard_stop_following_all_replace(self):
        item = {
            "context_id": "123|Vitamin B6|Heart failure",
            "pmid": "123",
            "track": "chatgpt",
            "exposure": "Vitamin B6",
            "cancer": "Heart failure",
            "full_text_status": "INCLUDE_META",
            "final_status": "INCLUDE_META",
            "extraction": {},
            "jbi": {},
        }
        stages = ("first", "second", "full_text")
        final_packet = {
            "canonical_track": "chatgpt",
            "protocol_version": screening.SCREENING_PROTOCOL_VERSION,
            "publication_date_start": None,
            "publication_date_end": "2026-09-02",
            "screening_models": {
                "first": screening.CHATGPT_FIRST_MODEL,
                "second": screening.CHATGPT_SECOND_MODEL,
                "full_text": screening.CHATGPT_FULL_TEXT_MODEL,
            },
            "screening_input_digests": {stage: "a" * 64 for stage in stages},
            "results": [item],
        }
        candidates = {
            "revision_aware": False,
            "run_mode": "historical",
            "articles": [],
        }
        old_study = {"Effect ID": "old", "PMID": "1"}
        new_study = {"Effect ID": "new", "PMID": "123"}

        def fake_meta(frame, *_args, **_kwargs):
            return {
                "success": True,
                "studies": frame.to_dict("records"),
                "summary_html": "rebuilt summary",
                "headline": "rebuilt headline",
                "screening_stats": {"extracted": len(frame)},
                "plot_url": "plot.png",
                "funnel_plot_url": "funnel.png",
                "baujat_plot_url": "baujat.png",
            }

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            output = root / "run"
            cache_dir = root / "cache"
            all_path = (
                cache_dir
                / "vitamin_b6"
                / "heart_failure_incidence_true_all.json"
            )
            core_path = all_path.with_name(
                "heart_failure_incidence_true_core.json"
            )
            monthly.save_json(output / "candidates.json", candidates)
            monthly.save_json(output / "final_screening.json", final_packet)
            stale_cache = {
                "studies": [old_study],
                "summary_html": "stale summary",
                "headline": "stale headline",
                "screening_stats": {"extracted": 1},
                "plot_url": "old-plot.png",
                "funnel_plot_url": "old-funnel.png",
                "baujat_plot_url": "old-baujat.png",
                "monthly_updates": [],
            }
            monthly.save_json(all_path, stale_cache)
            monthly.save_json(core_path, stale_cache)

            real_save = monthly.save_json

            def interrupt_after_all(path, data, indent=2, ensure_ascii=False):
                real_save(path, data, indent=indent, ensure_ascii=ensure_ascii)
                if Path(path) == all_path:
                    raise KeyboardInterrupt("simulated process interruption")

            common_patches = (
                patch.object(monthly, "CACHE_DIR", cache_dir),
                patch.object(monthly, "validate_current_discovery_scope"),
                patch.object(monthly, "_validate_current_chatgpt_lineage"),
                patch.object(
                    monthly,
                    "evidence_hierarchy_projections",
                    return_value=[item],
                ),
                patch.object(monthly, "study_row", return_value=new_study),
                patch.object(
                    monthly.meta_analysis,
                    "poolable_meta_analysis_rows",
                    return_value=SimpleNamespace(empty=False),
                ),
                patch.object(
                    monthly.meta_analysis,
                    "perform_meta_analysis",
                    side_effect=fake_meta,
                ),
            )
            for active in common_patches:
                active.start()
            try:
                with patch.object(monthly, "save_json", side_effect=interrupt_after_all):
                    with self.assertRaises(KeyboardInterrupt):
                        monthly.apply_to_saved_results(output)

                after_interruption_all = json.loads(all_path.read_text())
                after_interruption_core = json.loads(core_path.read_text())
                self.assertEqual(
                    [row["Effect ID"] for row in after_interruption_all["studies"]],
                    ["old", "new"],
                )
                self.assertEqual(after_interruption_core["studies"], [old_study])

                changes = monthly.apply_to_saved_results(output)
            finally:
                for active in reversed(common_patches):
                    active.stop()

            repaired_all = json.loads(all_path.read_text())
            repaired_core = json.loads(core_path.read_text())

        self.assertEqual(changes["changes"][0]["status"], "previously_applied")
        for key in (
            "studies",
            "summary_html",
            "headline",
            "screening_stats",
            "plot_url",
            "funnel_plot_url",
            "baujat_plot_url",
        ):
            self.assertEqual(repaired_core[key], repaired_all[key])
        self.assertEqual(
            [row["Effect ID"] for row in repaired_core["studies"]],
            ["old", "new"],
        )


if __name__ == "__main__":
    unittest.main()
