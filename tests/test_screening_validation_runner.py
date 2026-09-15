import json
import copy
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from scripts import dual_screening as screening
from scripts import run_screening_validation as runner


def runtime(name="chatgpt"):
    return screening.TrackRuntime(
        name=name, client=Mock(), first_model="gpt-5.6-luna",
        second_model="gpt-5.6-sol" if name == "chatgpt" else "claude-opus-5",
        full_text_model="gpt-5.6-luna" if name == "chatgpt" else "gemini-3.7-flash",
        api_style="responses" if name == "chatgpt" else "chat_completions",
    )


def candidates():
    return {"schema_version": 1, "publication_date_start": None, "publication_date_end": "2026-09-02", "articles": [
        {"pmid": "123", "pmcid": "", "title": "Diet and CVD", "abstract": "Cohort study", "mesh": [], "authors": ["Smith A"],
         "candidate_contexts": [{"exposure": "Tomato", "cancer": "Cardiovascular disease", "outcome": "Incidence"}]},
    ]}


def first_packet(candidate):
    model = screening.CHATGPT_FIRST_MODEL
    result = [{**value, "decision": "PASS", "reason": "Relevant cohort study."} for value in screening.expected_contexts(candidate).values()]
    packet = {"schema_version": 2, "track": "chatgpt", "model": model,
              "protocol_version": screening.FIRST_SCREEN_PROTOCOL_VERSION,
              "input_digest": screening.first_input_digest(candidate, model),
              "usage": {**screening.empty_usage(model), "calls": 1, "input_tokens": 100},
              "results": result, "packet_seal_version": 1}
    packet["packet_sha256"] = screening.stable_json_digest(packet)
    return packet


class ValidationRunnerTests(unittest.TestCase):
    def test_requested_provider_versions_accept_provider_and_date_aliases(self):
        accepted = {
            "validation-r2": ["claude-opus-5", "anthropic/claude-opus-5", "anthropic/claude-opus-5-20260901", "claude-opus-5.0-2026-09-01"],
            "validation-r3": ["gemini-3.7-flash", "gemini-3.7", "vertex_ai/gemini-3.7-20260901", "google/gemini-3-7-2026-09-01"],
            "adjudicate": ["gpt-6-astra", "openai/gpt-6-astra-20260901", "gpt-6-astra-2026-09-01"],
        }
        for stage, models in accepted.items():
            for model in models:
                with self.subTest(stage=stage, model=model):
                    runner.require_requested_model(stage, model)

    def test_requested_provider_versions_reject_adjacent_or_different_models(self):
        rejected = {
            "validation-r2": ["claude-opus-4.6", "claude-opus-5.1", "claude-opus-5-1", "claude-opus-6", "anthropic/claude-sonnet-5", "claude-opus-5-latest"],
            "validation-r3": ["gemini-3.6", "gemini-3.70", "google/gemini-4.7", "gemini-3.7-pro", "gemini-3.8-flash"],
            "adjudicate": ["claude-astra-5", "gpt-6-astra0", "anthropic/claude-astra-5.2", "claude-opus-5.1", "gpt-6-astra-latest"],
        }
        for stage, models in rejected.items():
            for model in models:
                with self.subTest(stage=stage, model=model), self.assertRaises(runner.PipelineBlocked):
                    runner.require_requested_model(stage, model)

    def test_wrong_validation_environment_blocks_only_when_stage_reached(self):
        def configured(name, _):
            value = runtime(name)
            return replace(value, second_model="claude-opus-4.6") if name == "claude_gemini" else value
        with tempfile.TemporaryDirectory() as directory, patch.object(screening, "configure_runtime", side_effect=configured):
            root = Path(directory)
            task = runner.ValidationRunner(root, root / "outputs", root / "reports")
            with patch.object(runner.monthly, "require_candidate_generation_ready"), patch.object(runner, "preflight") as probe, patch.object(task, "_execute", return_value={}) as execute:
                task.run_stage("r1")
                probe.reset_mock()
                execute.reset_mock()
                with self.assertRaises(runner.PipelineBlocked):
                    task.run_stage("validation-r2")
            probe.assert_not_called()
            execute.assert_not_called()
            self.assertEqual(task.state["error"]["error_code"], "unrequested_model_version")
            self.assertEqual(task.state["stages"]["r1"]["status"], "complete")

    def test_budget_error_is_actionable_without_identity_or_secret(self):
        exc = RuntimeError("SECRET")
        exc.status_code = 429
        exc.body = {"type": "budget_exceeded", "message": "Key=SECRET Current cost: 2000.0126, Max budget: 2000.0"}
        details = runner.safe_error(exc)
        self.assertEqual(details["error_code"], "budget_exceeded")
        self.assertEqual(details["max_budget_usd"], 2000)
        self.assertNotIn("SECRET", json.dumps(details))

    def test_exact_catalog_match_does_not_accept_other_opus_version(self):
        client = Mock()
        client.with_options.return_value.models.list.return_value = SimpleNamespace(data=[SimpleNamespace(id="claude-opus-4.6")])
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with self.assertRaises(runner.PipelineBlocked):
                runner.preflight(client, ["claude-opus-5"], root)
            record = json.loads((root / runner.PREFLIGHT_FILE).read_text())
            self.assertEqual(record["missing_models"], ["claude-opus-5"])
            self.assertEqual(record["paid_calls_made"], 0)
            self.assertFalse(list(root.glob("*.csv")))

    def test_preflight_retains_only_required_model_safe_numeric_metadata(self):
        client = Mock()
        client.with_options.return_value.models.list.return_value = SimpleNamespace(data=[SimpleNamespace(
            id="gpt-5.6-luna", input_cost_per_token=0.000001, api_key="SECRET", owned_by="SECRET",
        )])
        with tempfile.TemporaryDirectory() as directory:
            packet = runner.preflight(client, ["gpt-5.6-luna"], Path(directory))
            self.assertEqual(packet["status"], "ready")
            self.assertNotIn("SECRET", json.dumps(packet))
            self.assertEqual(packet["available_required_models"][0]["input_cost_per_token"], 0.000001)

    def test_shared_r1_is_resealed_complete_and_has_no_duplicate_usage(self):
        candidate = candidates()
        source = first_packet(candidate)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            screening.save_json(root / "chatgpt_first_screen.json", source)
            shared = runner.share_first_screen(root, candidate, screening.CHATGPT_FIRST_MODEL)
            self.assertEqual(shared["source_track"], "chatgpt")
            self.assertEqual(shared["source_packet_sha256"], source["packet_sha256"])
            self.assertEqual(shared["results"], source["results"])
            self.assertEqual(shared["usage"]["calls"], 0)
            self.assertEqual(shared["r1_calls_performed_for_validation"], 0)
            screening._validate_packet_header(shared, stage="first", track="claude_gemini", expected_model=screening.CHATGPT_FIRST_MODEL)
            self.assertEqual(runner.share_first_screen(root, candidate, screening.CHATGPT_FIRST_MODEL), shared)
            self.assertEqual(json.loads((root / "chatgpt_first_screen.json").read_text()), source)

    def test_validation_final_source_hash_stays_stable_across_read_validation(self):
        candidate = candidates()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            screening.save_json(root / "chatgpt_first_screen.json", first_packet(candidate))
            runner.share_first_screen(root, candidate, screening.CHATGPT_FIRST_MODEL)
            finalized = [{"created_at": "old", "results": [{"effect": 0.9}]},
                         {"created_at": "new", "results": [{"effect": 0.9}]},
                         {"created_at": "newest", "results": [{"effect": 1.2}]}]
            with patch.object(runner.monthly, "_validated_finalization_inputs", return_value=({}, {}, {}, {}, {})), patch.object(runner.monthly, "_finalize_track_from_indexes", side_effect=finalized), patch.object(runner.monthly, "apply_reclassification_wording_boundaries", side_effect=lambda c, p: p):
                first = runner.finalize_validation(root, runtime("claude_gemini"), candidate)
                path = root / "claude_gemini_final_screening.json"
                saved_bytes = path.read_bytes()
                second = runner.finalize_validation(root, runtime("claude_gemini"), candidate)
                self.assertEqual(first, second)
                self.assertEqual(path.read_bytes(), saved_bytes)
                with self.assertRaises(screening.ScreeningValidationError):
                    runner.finalize_validation(root, runtime("claude_gemini"), candidate)
                self.assertEqual(path.read_bytes(), saved_bytes)

    def test_incomplete_r1_cannot_be_shared(self):
        candidate = candidates()
        source = first_packet(candidate)
        source["results"] = []
        source.pop("packet_sha256")
        source["packet_sha256"] = screening.stable_json_digest(source)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            screening.save_json(root / "chatgpt_first_screen.json", source)
            with self.assertRaises(screening.ScreeningValidationError):
                runner.share_first_screen(root, candidate, screening.CHATGPT_FIRST_MODEL)
            self.assertFalse((root / "claude_gemini_first_screen.json").exists())

    def test_all_stage_order_applies_only_after_comparison_and_astra(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(screening, "configure_runtime", side_effect=lambda name, _: runtime(name)):
            root = Path(directory)
            task = runner.ValidationRunner(root, root / "outputs", root / "reports")
            with patch.object(task, "run_stage") as stage:
                task.run("all")
            names = [call.args[0] for call in stage.call_args_list]
            self.assertEqual(names, list(runner.STAGES))
            self.assertLess(names.index("compare"), names.index("adjudicate"))
            self.assertLess(names.index("adjudicate"), names.index("reconciled-apply"))
            self.assertEqual([name for name in names if "apply" in name], ["reconciled-apply"])

    def test_follow_on_stops_without_paid_calls_when_r1_did_not_finish(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(screening, "configure_runtime", side_effect=lambda name, _: runtime(name)):
            root = Path(directory)
            task = runner.ValidationRunner(root, root / "outputs", root / "reports")
            with patch.object(task, "run_stage") as stages:
                with self.assertRaises(runner.PipelineBlocked):
                    task.run("after-r1", wait_for_r1=True)
            stages.assert_not_called()
            self.assertEqual(task.state["error"]["error_code"], "r1_incomplete")

    def test_follow_on_preserves_completed_r1_and_runs_remaining_stages(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(screening, "configure_runtime", side_effect=lambda name, _: runtime(name)):
            root = Path(directory)
            screening.save_json(root / "chatgpt_first_screen.json", first_packet(candidates()))
            task = runner.ValidationRunner(root, root / "outputs", root / "reports")
            with patch.object(task, "run_stage") as stages:
                task.run("after-r1", wait_for_r1=True)
            self.assertEqual([call.args[0] for call in stages.call_args_list], list(runner.STAGES[1:]))
            self.assertEqual(task.state["canonical_track"], "combined")

    def test_compare_adjudicate_apply_retains_richer_nonpoolable_source_without_calls(self):
        candidate = candidates()
        base = next(iter(screening.expected_contexts(candidate).values()))
        left = {**base, "final_status": "ELIGIBLE_NOT_POOLABLE", "full_text_status": "ELIGIBLE_NOT_POOLABLE",
                "eligibility": "INCLUDE", "authors": ["Smith A"], "reason": "Retained without pooling.",
                "extraction": {"effect_size": None, "effect_type": "RR", "total_n": None},
                "jbi": {"grade": "Good", "score_percent": 90}}
        right = copy.deepcopy(left)
        right["extraction"].update(effect_size=0.7, ci_lower=0.5, ci_upper=0.9, total_n=1000)
        sources = {"chatgpt": {"results": [left]}, "claude_gemini": {"results": [right]}}
        with tempfile.TemporaryDirectory() as directory, patch.object(screening, "configure_runtime", side_effect=lambda name, _: runtime(name)):
            root = Path(directory)
            task = runner.ValidationRunner(root, root / "outputs", root / "reports")
            screening.save_json(root / "candidates.json", candidate)
            with patch.object(task, "_validated_source_packets", return_value=sources), patch.object(runner, "preflight") as probe, patch.object(runner, "astra_transport") as model, patch.object(runner.monthly, "CACHE_DIR", root / "cache"):
                task._execute("compare")
                task._execute("adjudicate")
                applied = task._execute("reconciled-apply")
            model.assert_not_called()
            probe.assert_not_called()
            self.assertEqual(applied["status_counts"], {"ELIGIBLE_NOT_POOLABLE": 1})
            caches = list((root / "cache").glob("*/*_all.json"))
            self.assertTrue(caches)
            for path in caches:
                saved = json.loads(path.read_text())
                self.assertEqual(saved["canonical_track"], "combined")
                self.assertEqual(saved["screening_stats"]["pooling_records"], 0)
                for study in saved["studies"]:
                    self.assertEqual(study["combined_source"], "claude_gemini")
                    self.assertEqual(study["Effect Size"], 0.7)
                    self.assertFalse(study["scientific_pooling_eligible"])

    def test_later_model_unavailability_does_not_preflight_or_block_r1(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(screening, "configure_runtime", side_effect=lambda name, _: runtime(name)):
            root = Path(directory)
            task = runner.ValidationRunner(root, root / "outputs", root / "reports")
            with patch.object(monthly := runner.monthly, "require_candidate_generation_ready"), patch.object(runner, "preflight") as probe, patch.object(task, "_execute", return_value={}):
                task.run_stage("r1")
            self.assertEqual(probe.call_args.args[1], ["gpt-5.6-luna"])
            self.assertEqual(task.state["stages"]["r1"]["status"], "complete")

    def test_budget_block_is_saved_without_completion_csv(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(screening, "configure_runtime", side_effect=lambda name, _: runtime(name)):
            root = Path(directory)
            task = runner.ValidationRunner(root, root / "outputs", root / "reports")
            with patch.object(runner.monthly, "require_candidate_generation_ready"), patch.object(runner, "preflight", side_effect=runner.PipelineBlocked({"error_code": "budget_exceeded", "reason": "Budget exhausted."})), patch.object(task, "_execute") as execute:
                with self.assertRaises(runner.PipelineBlocked):
                    task.run_stage("r1")
            execute.assert_not_called()
            self.assertEqual(task.state["status"], "blocked")
            self.assertFalse(list((root / "outputs").glob("*.csv")))

    def test_compare_rejects_stale_primary_lineage_before_writing_csv(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(screening, "configure_runtime", side_effect=lambda name, _: runtime(name)):
            root = Path(directory)
            task = runner.ValidationRunner(root, root / "outputs", root / "reports")
            screening.save_json(root / "candidates.json", candidates())
            screening.save_json(root / "final_screening.json", {"results": []})
            with patch.object(runner.monthly, "require_candidate_generation_ready"), patch.object(runner.monthly, "_validate_current_chatgpt_lineage", side_effect=RuntimeError("stale")), patch.object(runner, "finalize_validation") as validation:
                with self.assertRaises(RuntimeError):
                    task.run_stage("compare")
            validation.assert_not_called()
            self.assertFalse(list((root / "outputs").glob("*.csv")))

    def test_validation_r3_uses_separate_manual_adjudications_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            screening.save_json(root / "claude_gemini_second_screen.json", {"results": []})
            with patch.object(screening, "load_full_text_manual_adjudications", return_value={}) as manual, patch.object(screening, "prepare_full_text_sources", return_value=({}, 0)) as sources, patch.object(screening, "run_full_text_track", return_value={"results": []}) as review:
                runner.validation_full_text(root, runtime("claude_gemini"))
            expected = root / "claude_gemini_r3"
            self.assertEqual(manual.call_args.args[0], expected)
            self.assertEqual(sources.call_args.args[0], expected)
            self.assertEqual(review.call_args.args[0], expected)
            self.assertTrue((root / "claude_gemini_full_text_review.json").exists())

    def test_snapshot_preserves_only_digest_bound_audited_total(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            screening.save_json(root / "chatgpt_first_screen_progress.json", {"input_digest": "abc", "completed_contexts": 60, "deferred_screening_problems": [{}, {}]})
            snapshot = runner.checkpoint_snapshot(root, {"input_digest": "abc", "total_contexts": 100})
            self.assertEqual(snapshot["remaining_contexts"], 40)
            self.assertEqual(snapshot["deferred_batches"], 2)
            self.assertIsNone(runner.checkpoint_snapshot(root, {"input_digest": "def", "total_contexts": 100})["total_contexts"])

    def test_astra_transport_has_no_tools_and_retains_cost_even_bad_json(self):
        client = Mock()
        raw = client.responses.with_raw_response.create.return_value
        raw.headers = {"x-litellm-response-cost": "0.0123"}
        raw.parse.return_value = SimpleNamespace(id="response123", output_text="INVALID JSON", usage=SimpleNamespace(input_tokens=100, output_tokens=30, input_tokens_details=SimpleNamespace(cached_tokens=20)))
        request = {"model": "gpt-6-astra", "system": "Only title abstract mesh", "input": {"title": "Cohort", "abstract": "N=100", "mesh": []}, "response_schema": {"type": "object"}}
        receipt = runner.astra_transport(client, request)
        kwargs = client.responses.with_raw_response.create.call_args.kwargs
        self.assertNotIn("tools", kwargs)
        self.assertNotIn("full_text", json.dumps(kwargs))
        self.assertEqual(receipt["actual_cost_usd"], 0.0123)
        self.assertEqual(receipt["result"], "INVALID JSON")
        self.assertEqual(receipt["usage"]["cached_input_tokens"], 20)


if __name__ == "__main__":
    unittest.main()
