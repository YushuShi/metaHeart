import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from scripts import dual_screening as screening
from scripts import cost_accounting
from scripts import retry_r1_then_delta as recovery
from scripts import run_completed_r1 as prior
from scripts import run_screening_validation as validation
from tests.test_completed_r1_continuation import make_source
from tests.test_r1_adaptive_recovery import AdaptiveR1Responses, runtime_for


class R1RetryDeltaTests(unittest.TestCase):
    def test_persistent_invalid_response_gets_one_attempt_and_keeps_old_shards(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "source"
            candidates = make_source(source)
            old_shards = {path: path.read_bytes() for path in source.rglob('*.json')
                          if 'progress' in str(path.parent)}
            api = AdaptiveR1Responses(lambda ids, attempt, call: [])
            with recovery.retry_once_mode(), patch.object(screening, '_update_cost_report'):
                with self.assertRaises(screening.DeferredScreeningPassComplete) as caught:
                    screening.run_first_track(source, candidates, runtime_for(api), batch_size=1, concurrency=1)
            self.assertEqual(len(api.calls), 1)
            self.assertEqual(caught.exception.report['deferred_contexts'], 1)
            self.assertEqual(caught.exception.report['untouched_contexts'], 0)
            self.assertFalse((source / 'chatgpt_first_screen.json').exists())
            audit = recovery.read_source(source, candidates)
            self.assertEqual(len(audit['completed']), 2)
            self.assertEqual(audit['usage']['calls'], 2)
            for path, content in old_shards.items():
                self.assertEqual(path.read_bytes(), content)

    def test_recovered_delta_excludes_prior_passes_and_reuses_usage(self):
        with tempfile.TemporaryDirectory() as tmp:
            source, baseline, delta = [Path(tmp) / name for name in ('source', 'baseline', 'delta')]
            candidates = make_source(source)
            prior.prepare(source, baseline)
            baseline_bytes = {p: p.read_bytes() for p in baseline.rglob('*') if p.is_file()}
            source_candidate = (source / 'candidates.json').read_bytes()
            api = AdaptiveR1Responses(lambda ids, attempt, call: ids)
            with recovery.retry_once_mode(), patch.object(screening, '_update_cost_report'):
                screening.run_first_track(source, candidates, runtime_for(api), batch_size=1, concurrency=1)
            self.assertEqual(len(api.calls), 1)
            self.assertEqual(len(api.contexts_by_call[0]), 1)
            manifest = recovery.prepare_delta(source, baseline, delta, candidates)
            first = validation._json_object(delta / 'chatgpt_first_screen.json')
            self.assertEqual([row['exposure'] for row in first['results']], ['Calcium'])
            self.assertEqual(manifest['new_pass_contexts'], 1)
            self.assertEqual(manifest['excluded_prior_pass_contexts'], 1)
            self.assertEqual(manifest['excluded_source_fail_contexts'], 1)
            self.assertEqual(manifest['deferred_contexts'], 0)
            self.assertTrue(manifest['original_r1_complete'])
            self.assertEqual(first['usage']['calls'], 2)
            self.assertEqual(first['r1_reuse']['new_r1_calls'], 0)
            self.assertEqual(cost_accounting._stage_usage(delta, 'first_screen'), {})
            self.assertEqual((source / 'candidates.json').read_bytes(), source_candidate)
            for path, content in baseline_bytes.items():
                self.assertEqual(path.read_bytes(), content)
            self.assertEqual(recovery.prepare_delta(source, baseline, delta, candidates), manifest)
            with (delta / 'candidates.json').open('a') as handle:
                handle.write(' ')
            with self.assertRaisesRegex(screening.ScreeningValidationError, 'files changed'):
                recovery.validate_delta(delta, source, baseline)

    def test_residual_errors_are_exported_and_no_decision_is_synthesized(self):
        with tempfile.TemporaryDirectory() as tmp:
            source, baseline, delta = [Path(tmp) / name for name in ('source', 'baseline', 'delta')]
            candidates = make_source(source)
            prior.prepare(source, baseline)
            manifest = recovery.prepare_delta(source, baseline, delta, candidates)
            first = validation._json_object(delta / 'chatgpt_first_screen.json')
            self.assertEqual(first['results'], [])
            self.assertEqual(manifest['new_pass_contexts'], 0)
            self.assertEqual(manifest['deferred_contexts'], 1)
            self.assertFalse(manifest['original_r1_complete'])
            self.assertNotIn('SECRET', (delta / 'r1_deferred_errors.json').read_text())
            self.assertEqual(validation._json_object(delta / 'r1_deferred_errors.json')['retry_policy'],
                             'one_retry_then_record_and_proceed')

    def test_retry_receipt_resume_preserves_counts_and_does_not_retry_residuals(self):
        with tempfile.TemporaryDirectory() as tmp:
            source, baseline, delta, downstream, outputs = [Path(tmp) / name
                for name in ('source', 'baseline', 'delta', 'downstream', 'outputs')]
            candidates = make_source(source)
            prior.prepare(source, baseline)
            api = AdaptiveR1Responses(lambda ids, attempt, call: [])
            with patch.object(screening, 'configure_runtime', return_value=runtime_for(api)), patch.object(screening, '_update_cost_report'):
                result = recovery.run_recovery(source, baseline, delta, downstream, outputs, concurrency=1)
            self.assertEqual(result, 0)
            self.assertEqual(len(api.calls), 1)
            receipt_bytes = (outputs / recovery.STATE).read_bytes()
            with patch.object(screening, 'configure_runtime', side_effect=AssertionError('Must not retry')):
                self.assertEqual(recovery.run_recovery(source, baseline, delta, downstream, outputs), 0)
            self.assertEqual((outputs / recovery.STATE).read_bytes(), receipt_bytes)
            receipt = json.loads(receipt_bytes)
            self.assertEqual(receipt['retry_contexts'], 1)
            self.assertEqual(receipt['completed_before'], 2)

    def test_partly_resolved_old_group_exports_only_remaining_contexts(self):
        with tempfile.TemporaryDirectory() as tmp:
            source, baseline, delta = [Path(tmp) / name for name in ('source', 'baseline', 'delta')]
            candidates = make_source(source)
            prior.prepare(source, baseline)
            path = source / 'chatgpt_first_screen_progress.json'
            checkpoint = validation._json_object(path)
            ids = list(screening.expected_contexts(candidates))
            checkpoint['deferred_screening_problems'][0]['context_ids'].append(ids[0])
            checkpoint.pop('state_sha256')
            checkpoint['state_sha256'] = screening.stable_json_digest(checkpoint)
            screening.save_json(path, checkpoint)
            original_bytes = path.read_bytes()
            audit = recovery.read_source(source, candidates)
            self.assertEqual(audit['missing'], {ids[2]})
            manifest = recovery.prepare_delta(source, baseline, delta, candidates)
            errors = validation._json_object(delta / 'r1_deferred_errors.json')
            self.assertEqual(manifest['deferred_contexts'], 1)
            self.assertEqual(errors['batches'][0]['context_ids'], [ids[2]])
            self.assertEqual(errors['source_checkpoint_state_sha256'], checkpoint['state_sha256'])
            self.assertEqual(path.read_bytes(), original_bytes)

    def test_interrupted_resume_keeps_original_before_counts(self):
        with tempfile.TemporaryDirectory() as tmp:
            source, baseline, delta, downstream, outputs = [Path(tmp) / name
                for name in ('source', 'baseline', 'delta', 'downstream', 'outputs')]
            candidates = make_source(source)
            prior.prepare(source, baseline)
            outputs.mkdir()
            screening.save_json(outputs / recovery.STATE, {
                'source_directory': str(source.resolve()),
                'source_input_digest': screening.first_input_digest(candidates, screening.CHATGPT_FIRST_MODEL),
                'status': 'retrying_r1', 'retry_contexts': 2, 'completed_before': 1,
                'source_state_before_sha256': 'original-before-state', 'retry_started_at': 'original-start'})
            api = AdaptiveR1Responses(lambda ids, attempt, call: [])
            with patch.object(screening, 'configure_runtime', return_value=runtime_for(api)), patch.object(screening, '_update_cost_report'):
                self.assertEqual(recovery.run_recovery(source, baseline, delta, downstream, outputs, concurrency=1), 0)
            state = validation._json_object(outputs / recovery.STATE)
            self.assertEqual(state['retry_contexts'], 2)
            self.assertEqual(state['completed_before'], 1)
            self.assertEqual(state['source_state_before_sha256'], 'original-before-state')
            self.assertEqual(state['retry_started_at'], 'original-start')
            self.assertEqual(state['remaining_at_resume'], 1)
            self.assertEqual(len(api.calls), 1)

    def test_recovered_delta_starts_downstream_only_for_new_passes(self):
        with tempfile.TemporaryDirectory() as tmp:
            source, baseline, delta, downstream, outputs = [Path(tmp) / name
                for name in ('source', 'baseline', 'delta', 'downstream', 'outputs')]
            make_source(source)
            prior.prepare(source, baseline)
            api = AdaptiveR1Responses(lambda ids, attempt, call: ids)
            with patch.object(screening, 'configure_runtime', return_value=runtime_for(api)), patch.object(screening, '_update_cost_report'), patch('scripts.retry_r2_then_r3.run_recovery', return_value=0) as next_stage:
                self.assertEqual(recovery.run_recovery(source, baseline, delta, downstream, outputs, concurrency=1), 0)
            next_stage.assert_called_once_with(delta, downstream, outputs / 'delta_downstream', batch_size=8, validate_only=False)


if __name__ == '__main__':
    unittest.main()
