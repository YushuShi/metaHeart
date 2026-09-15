import copy
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from scripts import dual_screening as s
from scripts import cost_accounting
from scripts import run_completed_r1 as continuation
from scripts import run_screening_validation as validation


def make_source(root):
    root.mkdir()
    (root / 'chatgpt_first_screen.lock').write_text('{"pid": 1}')
    candidate = {'schema_version': 1, 'publication_date_start': None, 'publication_date_end': '2026-09-02',
                 'articles': [{'pmid': '123', 'title': 'Diet and cardiovascular disease', 'abstract': 'A prospective cohort study.',
                               'mesh': [], 'authors': ['Smith A'], 'candidate_contexts': [
                                   {'exposure': x, 'cancer': 'Cardiovascular disease', 'outcome': 'Incidence'}
                                   for x in ('Tomato', 'Milk', 'Calcium')]}]}
    s.save_json(root / 'candidates.json', candidate)
    expected = s.expected_contexts(candidate)
    model = s.CHATGPT_FIRST_MODEL
    digest = s.first_input_digest(candidate, model)
    ids = list(expected)
    results = [{k: expected[cid][k] for k in ('context_id','pmid','exposure','cancer','outcome')}
               | {'decision': decision, 'reason': 'The study may be relevant.' if decision == 'PASS' else 'The exposure is absent.'}
               for cid, decision in zip(ids[:2], ('PASS', 'FAIL'))]
    s._write_screening_result_shard(root, track='chatgpt', stage='first', model=model, input_digest=digest,
        results=results, expected=expected, context_input_digests=s.first_context_input_digests(candidate, model))
    usage = s.empty_usage(model)
    usage.update(calls=1, input_tokens=10, output_tokens=5)
    problem = {'unit_key': 'pending', 'track': 'chatgpt', 'stage': 'first', 'model': model,
               'context_ids': [ids[2]], 'pmids': ['123'], 'problem_type': 'gateway', 'deferrals': 1,
               'first_deferred_at': '2026-09-08', 'last_deferred_at': '2026-09-08',
               'last_error': 'Budget exceeded Key=SECRET'}
    s._write_screening_progress_state(root / 'chatgpt_first_screen_progress.json',track='chatgpt',stage='first',
        model=model,input_digest=digest,usage=usage,completed_contexts=2,deferred_by_key={'pending':problem})
    s.save_json(root / 'screening_problem_ledger.json', {'problems': [problem]})
    return candidate


class CompletedR1Tests(unittest.TestCase):
    def test_projection_preserves_source_and_missing_decisions_and_reuses_without_cost(self):
        with tempfile.TemporaryDirectory() as tmp:
            source, snapshot = Path(tmp)/'source', Path(tmp)/'snapshot'
            make_source(source)
            before = {p: p.read_bytes() for p in source.rglob('*') if p.is_file()}
            manifest = continuation.prepare(source, snapshot)
            self.assertEqual(manifest['completed_r1_pass_contexts'], 1)
            self.assertEqual(manifest['completed_r1_fail_contexts'], 1)
            self.assertEqual(manifest['deferred_contexts'], 1)
            first = validation._json_object(snapshot/'chatgpt_first_screen.json')
            self.assertEqual([r['exposure'] for r in first['results']], ['Tomato'])
            self.assertEqual(first['usage']['calls'], 1)
            self.assertEqual(first['r1_reuse']['new_r1_calls'], 0)
            self.assertEqual(cost_accounting._stage_usage(snapshot, 'first_screen'), {})
            self.assertNotIn('SECRET', (snapshot/'r1_deferred_errors.json').read_text())
            self.assertEqual({p:p.read_bytes() for p in before}, before)
            self.assertEqual(continuation.prepare(source, snapshot), manifest)
            self.assertFalse((source/'chatgpt_first_screen.json').exists())

    def test_incomplete_error_coverage_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            source, snapshot = Path(tmp)/'source', Path(tmp)/'snapshot'
            make_source(source)
            path = source/'chatgpt_first_screen_progress.json'
            packet = validation._json_object(path)
            packet['deferred_screening_problems'] = []
            packet.pop('state_sha256')
            packet['state_sha256'] = s.stable_json_digest(packet)
            s.save_json(path, packet)
            with self.assertRaisesRegex(s.ScreeningValidationError, 'exactly cover'):
                continuation.prepare(source, snapshot)
            self.assertFalse((snapshot/continuation.MANIFEST).exists())

    def test_changed_projection_cannot_resume(self):
        with tempfile.TemporaryDirectory() as tmp:
            source, snapshot = Path(tmp)/'source', Path(tmp)/'snapshot'
            make_source(source)
            continuation.prepare(source, snapshot)
            with (snapshot/'candidates.json').open('a') as stream:
                stream.write(' ')
            with self.assertRaisesRegex(s.ScreeningValidationError, 'files changed'):
                continuation.prepare(source, snapshot)

    def test_shared_r1_runs_r2_with_zero_duplicate_r1_usage_and_resumes_without_calls(self):
        with tempfile.TemporaryDirectory() as tmp:
            source, snapshot = Path(tmp)/'source', Path(tmp)/'snapshot'
            make_source(source)
            continuation.prepare(source, snapshot)
            candidate = validation._json_object(snapshot/'candidates.json')
            first = validation.share_first_screen(snapshot, candidate, s.CHATGPT_FIRST_MODEL)
            cid = first['results'][0]['context_id']
            payload = {'results':[{'context_id':cid,'eligibility':'EXCLUDE','exclusion_code':'S2-EXPOSURE-MISMATCH',
                'reason':'The requested exposure is not evaluated.','extraction':None,'jbi':None}]}
            create = Mock(return_value=SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps(payload)))],
                usage=SimpleNamespace(prompt_tokens=10,completion_tokens=5)))
            runtime = s.TrackRuntime('claude_gemini', SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create))),
                s.CHATGPT_FIRST_MODEL, s.CLAUDE_SECOND_MODEL, s.GEMINI_FULL_TEXT_MODEL, 'chat_completions')
            packet = s.run_second_track(snapshot, candidate, first, runtime, concurrency=1)
            self.assertEqual(packet['exclude'], 1)
            self.assertEqual(first['usage']['calls'], 0)
            self.assertEqual(create.call_count, 1)
            self.assertEqual(s.run_second_track(snapshot, candidate, first, runtime, concurrency=1), packet)
            self.assertEqual(create.call_count, 1)
            bad = copy.deepcopy(first)
            bad['results'][0]['reason'] = 'Altered source decision.'
            bad.pop('packet_sha256')
            bad['packet_sha256'] = s.stable_json_digest(bad)
            with self.assertRaisesRegex(s.ScreeningValidationError, 'validated paid source'):
                s.run_second_track(snapshot, candidate, bad, runtime, concurrency=1)
            self.assertEqual(create.call_count, 1)

    def test_r2_failure_does_not_block_independent_track_or_trigger_r1_or_apply(self):
        with tempfile.TemporaryDirectory() as tmp:
            source, snapshot = Path(tmp)/'source', Path(tmp)/'snapshot'
            make_source(source)
            manifest = continuation.prepare(source, snapshot)
            def runtime(name, root):
                return s.TrackRuntime(name, Mock(), s.CHATGPT_FIRST_MODEL,
                    s.CHATGPT_SECOND_MODEL if name == 'chatgpt' else s.CLAUDE_SECOND_MODEL,
                    s.CHATGPT_FULL_TEXT_MODEL if name == 'chatgpt' else s.GEMINI_FULL_TEXT_MODEL,
                    'responses' if name == 'chatgpt' else 'chat_completions')
            with patch.object(s,'configure_runtime',side_effect=runtime):
                task = continuation.CompletedR1Runner(source,snapshot,Path(tmp)/'outputs',manifest)
            def stage(name):
                if name == 'r2':
                    raise RuntimeError('failure')
            with patch.object(task,'run_stage',side_effect=stage) as run:
                self.assertEqual(task.run_completed(),2)
            self.assertEqual([c.args[0] for c in run.call_args_list], ['r2','validation-r2','validation-r3'])
            self.assertEqual(task.state['r1_checkpoint']['remaining_contexts'],1)
            self.assertEqual(task.state['stages']['r3']['status'],'pending')
            self.assertFalse(task.state['original_r1_complete'])


if __name__ == '__main__':
    unittest.main()
