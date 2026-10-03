"""Offline tests for publication continuity, review holds, and release transactions."""
from __future__ import annotations

import copy
from datetime import date
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from automation import monthly_pipeline as monthly


class MonthlyPipelineTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name).resolve()
        self.config = {
            "repository": "testMeta",
            "bootstrap": {"last_successful_publication_date": "2026-08-29", "provenance": "Verified full-catalog source search receipt, 2026-08-29"},
            "discovery_args": ["--exposure-scope", "all"],
            "validation_commands": [["{python}", "-m", "unittest", "discover", "-s", "tests"]],
        }
        script = self.root / "scripts/monthly_evidence_update.py"
        script.parent.mkdir()
        script.write_text('# supports "--exposure-scope" and filter_application_records\n')
        self.today = date(2026, 9, 29)
        self.calls = []
        self.fail_stage = None
        self.mutate_raw = False

    def run_path(self):
        return self.root / "data/monthly_updates/2026-08-30_2026-09-28"

    def make_state(self, cutoff="2026-09-02"):
        monthly.atomic_json(self.root / monthly.STATE_PATH, {"repository": "testMeta", "status": "completed", "last_successful_publication_date": cutoff, "run_id": "2026-08-30_" + cutoff})

    def fake_runner(self, argv, cwd, env):
        self.assertEqual(cwd, self.root)
        self.assertEqual(env["MONTHLY_AUTOMATION_REQUIRE_GATE"], "true")
        stage = argv[argv.index("--stage") + 1] if "--stage" in argv else "validation"
        self.calls.append(stage)
        if stage == self.fail_stage:
            raise RuntimeError("simulated failed stage")
        if stage == "validation":
            return
        run_dir = Path(argv[argv.index("--output-dir") + 1])
        if stage == "discover":
            monthly.atomic_json(run_dir / "candidates.json", {"articles": [{"pmid": "1"}, {"pmid": "2"}]})
        if stage in {"first-screen", "second-screen", "full-text"}:
            name = {"first-screen": "first_screen.json", "second-screen": "second_screen.json", "full-text": "full_text_review.json"}[stage]
            monthly.atomic_json(run_dir / name, {"results": []})
        if stage == "finalize":
            monthly.atomic_json(run_dir / "final_screening.json", {"results": [
                {"context_id": "1|Tea|Cancer", "pmid": "1", "exposure": "Tea", "cancer": "Cancer", "final_status": "INCLUDE_META"},
                {"context_id": "2|Tea|Cancer", "pmid": "2", "exposure": "Tea", "cancer": "Cancer", "final_status": "INCLUDE_META"},
            ]})
        if stage == "apply":
            source = monthly.read_json(run_dir / "final_screening.json")
            accepted = monthly.filter_application_records(source["results"], run_dir)
            monthly.atomic_json(run_dir / "applied_changes.json", {"accepted": accepted})
            if self.mutate_raw:
                monthly.atomic_json(run_dir / "final_screening.json", {"results": []})

    def adjudicator(self, run_dir, reports_dir, execute):
        self.assertTrue(execute)
        csv_path = reports_dir / "monthly_discrepancies.csv"
        csv_path.write_text("ContextID,HumanDecision\n2|Tea|Cancer,\n")
        receipt = reports_dir / "monthly_adjudication.json"
        monthly.atomic_json(receipt, {"recommendation": "INCLUDE", "human_review_required": True})
        return {"blocked_context_ids": ["2|Tea|Cancer"], "csv_path": str(csv_path), "adjudication_path": str(receipt), "counts": {"discrepancies": 1, "resolved_recommendations": 1, "unresolved": 0, "operational_failures": 0}, "complete": True}

    def parallel_reviewer(self, root, run_dir, adapter=None):
        return {"complete": True, "artifact_sha256": {}}

    def refresher(self, root, run_dir, blocked):
        self.calls.append("ui")
        self.assertEqual(blocked, ["2|Tea|Cancer"])
        if self.fail_stage == "ui":
            raise RuntimeError("UI build failed")
        return {"status": "complete", "updated_cache_files": 1}

    def execute(self):
        return monthly.run_pipeline(self.root, self.config, runner=self.fake_runner, adjudicator=self.adjudicator, parallel_reviewer=self.parallel_reviewer, ui_refresher=self.refresher, today=self.today, check_credentials=False)

    def test_native_report_lifecycle_preserves_final_exclusions_on_resume(self):
        from scripts import monthly_evidence_update as native

        run_dir = self.root / "native_run"
        reports = self.root / "native_reports"
        native.save_json(run_dir / "candidates.json", {
            "schema_version": 1,
            "publication_date_start": "2026-08-30",
            "publication_date_end": "2026-09-28",
            "candidate_pmids": 0, "candidate_contexts": 0, "articles": [],
        })
        # Real native writers and validators, with no retrieval or model inputs.
        # The old finalize -> report order replaced canonical human reports
        # with preliminary R1/R2 content; replay must repair that old state.
        actions = {
            "first-screen": lambda: native.first_screen(run_dir),
            "second-screen": lambda: native.second_screen(run_dir),
            "report": lambda: native.write_reports(run_dir, reports),
            "full-text": lambda: native.full_text_review(run_dir),
            "finalize": lambda: native.finalize_evidence(run_dir, reports),
        }
        with patch.object(native, "load_runtime_environment", create=True), \
             patch.object(native, "write_run_cost_report"):
            for replay in (False, True):
                if replay:
                    # Reproduce a checkpoint made by the previously wrong order.
                    native.write_reports(run_dir, reports)
                for stage in monthly.STAGES:
                    if stage in actions:
                        actions[stage]()
                final = native.load_json(run_dir / "final_screening.json", {})
                exclusions = native.load_json(run_dir / "exclusions.json", {})
                self.assertEqual(final["canonical_track"], "chatgpt")
                self.assertEqual(final["results"], [])
                self.assertEqual(exclusions["records"], [])
                self.assertEqual(exclusions["count"], 0)
                if hasattr(native, "validate_final_screening"):
                    self.assertEqual(native.validate_final_screening(run_dir), final)
                else:
                    self.assertEqual(exclusions["canonical_track"], "chatgpt")
                self.assertTrue((reports / "newCandidatePMIDs.txt").is_file())
                self.assertTrue((reports / "newStudyExclusions.txt").is_file())
                self.assertIn("canonical exclusion ledger",
                              (reports / "newStudyExclusions.txt").read_text().splitlines()[0])

    def test_incomplete_independent_review_saves_queue_and_blocks_application(self):
        def incomplete(root, run_dir, adapter=None):
            return {"complete": False, "operational_error_type": "MissingModel"}
        def prepare(run_dir, reports_dir, execute):
            self.assertFalse(execute)
            path = self.root / "monthlyHumanReview" / (run_dir.name + ".csv")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("context_id,human_decision\n2|Tea|Cancer,\n")
            return {"complete": False, "csv_path": str(path), "blocked_context_ids": ["2|Tea|Cancer"]}
        with self.assertRaisesRegex(monthly.PipelineError, "Independent Claude/Gemini"):
            monthly.run_pipeline(self.root, self.config, runner=self.fake_runner, adjudicator=prepare,
                                 parallel_reviewer=incomplete, ui_refresher=self.refresher, today=self.today, check_credentials=False)
        self.assertTrue((self.root / "monthlyHumanReview" / (self.run_path().name + ".csv")).is_file())
        self.assertNotIn("apply", self.calls)
        self.assertFalse((self.root / monthly.STATE_PATH).exists())

    def test_bootstrap_starts_day_after_documented_search_cutoff(self):
        result = monthly.publication_window(self.root, self.config, self.today)
        self.assertEqual((result["start_date"], result["end_date"]), ("2026-08-30", "2026-09-28"))
        self.assertEqual(result["watermark_source"]["kind"], "bootstrap")

    def test_successful_watermark_catches_up_without_calendar_month_gaps(self):
        self.make_state("2026-09-02")
        result = monthly.publication_window(self.root, self.config, date(2026, 11, 28))
        self.assertEqual((result["start_date"], result["end_date"]), ("2026-09-03", "2026-11-27"))

    def test_day_28_schedule_leaves_later_day_28_publications_for_next_run(self):
        result = monthly.publication_window(self.root, self.config, date(2026, 9, 28))
        self.assertEqual(result["end_date"], "2026-09-27")
        self.make_state("2026-09-27")
        next_window = monthly.publication_window(self.root, self.config, date(2026, 10, 28))
        self.assertEqual((next_window["start_date"], next_window["end_date"]), ("2026-09-28", "2026-10-27"))

    def test_failed_window_is_frozen_when_resumed_in_later_month(self):
        monthly.atomic_json(self.root / monthly.ACTIVE_PATH, {"repository": "testMeta", "start_date": "2026-08-30", "end_date": "2026-09-28"})
        result = monthly.publication_window(self.root, self.config, date(2026, 10, 28))
        self.assertEqual(result["end_date"], "2026-09-28")
        self.assertTrue(result["resumed"])

    def test_rejects_resume_gap_and_wrong_repository(self):
        for active in (
            {"repository": "testMeta", "start_date": "2026-09-01", "end_date": "2026-09-28"},
            {"repository": "anotherRepo", "start_date": "2026-08-30", "end_date": "2026-09-28"},
        ):
            with self.subTest(active=active):
                monthly.atomic_json(self.root / monthly.ACTIVE_PATH, active)
                with self.assertRaises(monthly.PipelineError):
                    monthly.publication_window(self.root, self.config, self.today)

    def test_cannot_infer_bootstrap_from_unproven_latest_partial_run(self):
        broken = copy.deepcopy(self.config)
        broken["bootstrap"]["provenance"] = ""
        with self.assertRaisesRegex(monthly.PipelineError, "provenance"):
            monthly.validate_config(broken)

    def test_invalid_date_and_future_watermark_fail(self):
        with self.assertRaises(monthly.PipelineError):
            monthly.iso_date("2026-02-30", "cutoff")
        self.make_state("2026-12-31")
        with self.assertRaisesRegex(monthly.PipelineError, "future"):
            monthly.publication_window(self.root, self.config, self.today)

    def test_full_catalog_arguments_only_apply_to_discovery(self):
        window = monthly.publication_window(self.root, self.config, self.today)
        self.assertIn("--exposure-scope", monthly.native_command(self.root, self.config, window, "discover"))
        self.assertNotIn("--exposure-scope", monthly.native_command(self.root, self.config, window, "first-screen"))
        self.assertNotIn("--force", monthly.native_command(self.root, self.config, window, "discover"))

    def test_forbids_partial_scope_and_rescreen_flags(self):
        for args in (["--exposure", "Tea"], ["--force"], ["--previous-month"], ["--start-date", "1900-01-01"]):
            with self.subTest(args=args):
                broken = {**self.config, "discovery_args": args}
                with self.assertRaises(monthly.PipelineError):
                    monthly.validate_config(broken)

    def test_preflight_is_read_only_and_only_reports_secret_names(self):
        before = sorted(str(path.relative_to(self.root)) for path in self.root.rglob("*"))
        result = monthly.preflight(self.root, self.config, environ={"CORNELL_API_KEY": "never-print-this"}, today=self.today)
        self.assertFalse(result["ready"])
        self.assertNotIn("never-print-this", json.dumps(result))
        self.assertEqual(result["network_calls"], 0)
        self.assertEqual(before, sorted(str(path.relative_to(self.root)) for path in self.root.rglob("*")))

    def test_source_engine_without_gate_fails_preflight(self):
        (self.root / "scripts/monthly_evidence_update.py").write_text("# old engine")
        result = monthly.preflight(self.root, self.config, environ={name: "present" for name in monthly.REQUIRED_SECRETS}, today=self.today)
        self.assertFalse(result["ready"])
        self.assertIn("application-only", result["problems"][0])

    def test_disputed_records_are_deferred_but_raw_sources_are_unchanged(self):
        result = self.execute()
        raw = monthly.read_json(self.run_path() / "final_screening.json")["results"]
        applied = monthly.read_json(self.run_path() / "applied_changes.json")["accepted"]
        self.assertEqual(len(raw), 2)
        self.assertEqual([row["pmid"] for row in applied], ["1"])
        self.assertEqual(result["status"], "validated")
        self.assertFalse((self.root / monthly.STATE_PATH).exists())
        self.assertEqual(self.calls, [*monthly.STAGES, "apply", "ui", "cost-report", "validation"])

    def test_watermark_advances_only_on_explicit_release_after_validated_run(self):
        self.execute()
        state = monthly.finalize_state(self.root, self.config)
        self.assertEqual(state["last_successful_publication_date"], "2026-09-28")
        self.assertEqual(state["human_review_pending"], 1)
        self.assertTrue((self.root / "data/monthly_reports/2026-08-30_2026-09-28/monthly_discrepancies.csv").exists())
        self.assertEqual(monthly.finalize_state(self.root, self.config), state)

    def test_failed_screening_ui_and_validation_never_advance_watermark(self):
        for stage in ("discover", "second-screen", "full-text", "ui", "validation"):
            with self.subTest(stage=stage):
                self.fail_stage = stage
                with self.assertRaises(RuntimeError):
                    self.execute()
                self.assertFalse((self.root / monthly.STATE_PATH).exists())
                with self.assertRaises(monthly.PipelineError):
                    monthly.finalize_state(self.root, self.config)
                manifest = monthly.read_json(self.run_path() / monthly.MANIFEST_FILENAME)
                self.assertEqual(manifest["status"], "failed")
                self.assertEqual(manifest["error_type"], "RuntimeError")

    def test_failed_then_resumed_run_preserves_first_window(self):
        self.fail_stage = "second-screen"
        with self.assertRaises(RuntimeError):
            self.execute()
        self.fail_stage = None
        self.today = date(2026, 10, 28)
        result = self.execute()
        self.assertEqual(result["end_date"], "2026-09-28")

    def test_operational_astra_failure_keeps_csv_but_blocks_application(self):
        def unavailable(run_dir, reports_dir, execute):
            response = self.adjudicator(run_dir, reports_dir, execute)
            response["complete"] = False
            return response
        with self.assertRaisesRegex(monthly.PipelineError, "operationally incomplete"):
            monthly.run_pipeline(self.root, self.config, runner=self.fake_runner, adjudicator=unavailable, parallel_reviewer=self.parallel_reviewer, ui_refresher=self.refresher, today=self.today, check_credentials=False)
        self.assertNotIn("apply", self.calls)
        self.assertFalse((self.root / monthly.STATE_PATH).exists())
        self.assertTrue((self.root / "data/monthly_reports/2026-08-30_2026-09-28/monthly_discrepancies.csv").exists())

    def test_apply_must_not_change_any_raw_screening_packet(self):
        self.mutate_raw = True
        with self.assertRaisesRegex(monthly.PipelineError, "Raw screening artifact changed"):
            self.execute()
        self.assertFalse((self.root / monthly.STATE_PATH).exists())

    def test_release_revalidates_raw_packets_and_review_csv(self):
        self.execute()
        report = self.root / "data/monthly_reports/2026-08-30_2026-09-28/monthly_discrepancies.csv"
        report.write_text("changed review content")
        with self.assertRaisesRegex(monthly.PipelineError, "Human review artifacts changed"):
            monthly.finalize_state(self.root, self.config)
        self.assertFalse((self.root / monthly.STATE_PATH).exists())

    def test_gate_rejects_stale_source_and_never_mutates_records(self):
        self.execute()
        source = self.run_path() / "final_screening.json"
        records = monthly.read_json(source)["results"]
        before = copy.deepcopy(records)
        kept = monthly.filter_application_records(records, self.run_path())
        self.assertEqual(records, before)
        self.assertEqual(len(kept), 1)
        source.write_text('{"results": []}\n')
        with self.assertRaisesRegex(monthly.PipelineError, "stale"):
            monthly.filter_application_records(records, self.run_path())

    def test_ordinary_manual_pipeline_keeps_existing_behavior_without_gate(self):
        records = [{"context_id": "1|Tea|Cancer"}]
        with patch.dict(os.environ, {}, clear=True):
            self.assertIs(monthly.filter_application_records(records, self.root), records)
        with patch.dict(os.environ, {"MONTHLY_AUTOMATION_REQUIRE_GATE": "true"}):
            with self.assertRaisesRegex(monthly.PipelineError, "requires"):
                monthly.filter_application_records(records, self.root)

    def test_unknown_existing_historical_run_is_not_overwritten(self):
        monthly.atomic_json(self.run_path() / "candidates.json", {"historical": True})
        with self.assertRaisesRegex(monthly.PipelineError, "historical screening"):
            self.execute()
        self.assertEqual(monthly.read_json(self.run_path() / "candidates.json"), {"historical": True})

    def test_prevent_path_escape_and_command_substitution(self):
        with self.assertRaises(monthly.PipelineError):
            monthly.within_repo(self.root, "../../outside")
        command = ["{python}", "check.py", "$(do-not-execute)"]
        window = monthly.publication_window(self.root, self.config, self.today)
        rendered = monthly.render_command(command, self.root, window, *monthly.run_paths(self.root, window))
        self.assertEqual(rendered[-1], "$(do-not-execute)")


if __name__ == "__main__":
    unittest.main()
