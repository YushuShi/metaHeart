import copy
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from scripts import dual_screening as s
from scripts import run_screening_validation as validation
from scripts import retry_r2_then_r3 as recovery
from scripts import cost_accounting
from tests.test_r2_error_deferral import inputs, response_factory


def runtime(track, create=None):
    create = create or response_factory(track)
    client = (SimpleNamespace(responses=SimpleNamespace(create=create)) if track == 'chatgpt'
              else SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create))))
    return s.TrackRuntime(track, client, s.CHATGPT_FIRST_MODEL,
        s.CHATGPT_SECOND_MODEL if track == 'chatgpt' else s.CLAUDE_SECOND_MODEL,
        s.CHATGPT_FULL_TEXT_MODEL if track == 'chatgpt' else s.GEMINI_FULL_TEXT_MODEL,
        'responses' if track == 'chatgpt' else 'chat_completions')


def make_partial(root, track, count=24):
    candidate, first = inputs(root, count)
    s.save_json(root / 'candidates.json', candidate)
    if track == 'claude_gemini':
        first = validation.share_first_screen(root, candidate, s.CHATGPT_FIRST_MODEL)
    valid = response_factory(track)
    call_count = 0
    def create(**kwargs):
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            raise s.ScreeningResponseError('Bad model JSON')
        return valid(**kwargs)
    with patch.dict(os.environ, {'SECOND_SCREEN_CONTINUE_ON_ERROR':'1', 'SECOND_SCREEN_RETRY_DEFERRED_ONCE':'0'}), patch.object(s, '_update_cost_report'):
        try:
            s.run_second_track(root, candidate, first, runtime(track, create), concurrency=1)
        except s.DeferredScreeningPassComplete:
            pass
    return candidate, first


class R2RecoveryTests(unittest.TestCase):
    def test_retry_once_attempts_all_missing_even_after_consecutive_errors_and_retains_good_rows(self):
        for track in recovery.TRACKS:
            with self.subTest(track=track), tempfile.TemporaryDirectory() as tmp:
                root=Path(tmp)
                candidate, first = make_partial(root, track, count=40)
                original_results = s._load_screening_result_shards(root, track=track, stage='second',
                    model=s.CHATGPT_SECOND_MODEL if track=='chatgpt' else s.CLAUDE_SECOND_MODEL,
                    input_digest=s.second_input_digest(candidate, first, s.CHATGPT_SECOND_MODEL if track=='chatgpt' else s.CLAUDE_SECOND_MODEL),
                    expected=s.expected_contexts(candidate))
                fail=Mock(side_effect=s.ScreeningResponseError('Still invalid'))
                with recovery.retry_environment(),patch.object(s,'_update_cost_report'),self.assertRaises(s.DeferredScreeningPassComplete) as caught:
                    s.run_second_track(root,candidate,first,runtime(track,fail),concurrency=1)
                self.assertEqual(fail.call_count,1)
                self.assertEqual(caught.exception.report['status'],'retry_pass_complete_with_deferred')
                self.assertEqual(caught.exception.report['deferred_contexts'],8)
                candidate2, first2 = recovery.source_inputs(root)
                _expected, rows, _usage, _problems, _audit = recovery.read_source_r2(root,track,candidate2,first2)
                self.assertEqual(rows,original_results)
                # A later explicit retry accepts just the missing eight.
                success=response_factory(track)
                with recovery.retry_environment(),patch.object(s,'_update_cost_report'):
                    packet=s.run_second_track(root,candidate,first,runtime(track,success),concurrency=1)
                self.assertEqual(success.call_count,1)
                self.assertEqual(len(packet['results']),40)

    def test_generic_retry_once_does_not_stop_after_three_failures_or_retry_twice(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); deferred={};seen=[]
            def process(unit):
                seen.append(unit)
                raise s.ScreeningResponseError('Invalid response')
            s._run_units_with_problem_deferral(root,runtime('chatgpt'),'second',list(range(6)),process,
                lambda unit:[str(unit)],str,deferred,lambda:None,continue_on_errors=True,retry_deferred_once=True)
            self.assertEqual(seen,list(range(6)))
            self.assertEqual(len(deferred),6)

    def test_separate_projections_preserve_accepted_source_rows_and_exclude_no_operational_failure(self):
        for track in recovery.TRACKS:
            with self.subTest(track=track),tempfile.TemporaryDirectory() as tmp:
                root=Path(tmp)/'source';root.mkdir();dest=Path(tmp)/'projected'
                make_partial(root,track)
                source_before={p:p.read_bytes() for p in root.rglob('*') if p.is_file() and p.suffix!='.lock'}
                manifest=recovery.prepare_projection(root,dest,track)
                self.assertEqual(manifest['accepted_contexts'],16)
                self.assertEqual(manifest['unresolved_contexts'],8)
                self.assertFalse(manifest['full_campaign_complete'])
                first=validation._json_object(dest/f'{track}_first_screen.json')
                second=validation._json_object(dest/f'{track}_second_screen.json')
                candidates=validation._json_object(dest/'candidates.json')
                self.assertEqual(len(second['results']),16)
                self.assertEqual(set(r['context_id'] for r in first['results']),set(r['context_id'] for r in second['results']))
                self.assertTrue(all(r['decision']=='PASS' for r in first['results']))
                empty=s.run_full_text_track(dest,second,{},runtime(track))
                s.validate_track_lineage(candidates,first,second,empty,track,
                    {'first':s.CHATGPT_FIRST_MODEL,'second':second['model'],'full_text':empty['model']})
                self.assertEqual(cost_accounting._stage_usage(dest,'first_screen'),{})
                self.assertEqual(cost_accounting._stage_usage(dest,'second_screen'),{})
                self.assertEqual({p:p.read_bytes() for p in source_before},source_before)
                self.assertEqual(recovery.prepare_projection(root,dest,track),manifest)
                self.assertEqual(len((dest/'r2_remaining_contexts.csv').read_text().splitlines()),9)
                packet=validation._json_object(dest/'r2_remaining_errors.json')
                self.assertTrue(all(row['scientific_decision'] is None for row in packet['errors']))

    def test_projection_rejects_unrecorded_missing_contexts_and_tampered_sealed_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)/'source';root.mkdir();dest=Path(tmp)/'projected'
            make_partial(root,'chatgpt')
            path=root/'chatgpt_second_screen_progress.json'
            packet=validation._json_object(path);original=copy.deepcopy(packet)
            packet['deferred_screening_problems']=[];packet.pop('state_sha256');packet['state_sha256']=s.stable_json_digest(packet)
            s.save_json(path,packet)
            with self.assertRaisesRegex(s.ScreeningValidationError,'error coverage'):
                recovery.prepare_projection(root,dest,'chatgpt')
            s.save_json(path,original)
            recovery.prepare_projection(root,dest,'chatgpt')
            with (dest/'candidates.json').open('a') as stream:stream.write(' ')
            with self.assertRaisesRegex(s.ScreeningValidationError,'projection changed'):
                recovery.prepare_projection(root,dest,'chatgpt')

    def test_local_stage_failure_does_not_mark_retry_finished(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)/'source';root.mkdir();dest=Path(tmp)/'recovery'
            candidates,_first=inputs(root,8);s.save_json(root/'candidates.json',candidates)
            with patch.object(s,'configure_runtime',side_effect=lambda track,_root:runtime(track)),patch.object(validation.ValidationRunner,'run_stage',side_effect=OSError('disk failure')):
                with self.assertRaises(OSError):
                    recovery.run_recovery(root,dest,Path(tmp)/'outputs')
            state=validation._json_object(dest/'recovery_status.json')
            self.assertNotIn('retry_finished_at',state['tracks']['chatgpt'])
            self.assertEqual(state['status'],'retry_blocked_with_recorded_error')

    def test_default_generic_still_enforces_consecutive_error_circuit(self):
        with tempfile.TemporaryDirectory() as tmp:
            seen=[]
            def process(unit):
                seen.append(unit)
                raise s.ScreeningResponseError('Bad JSON')
            with self.assertRaises(s.UnresolvedScreeningProblems):
                s._run_units_with_problem_deferral(Path(tmp),runtime('chatgpt'),'second',list(range(6)),process,
                    lambda unit:[str(unit)],str,{},lambda:None)
            self.assertEqual(len(seen),s.MAX_CONSECUTIVE_RECOVERABLE_UNIT_FAILURES)

    def test_untouched_delta_runs_both_r2_and_gated_r3_and_finished_retry_is_never_repeated(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)/'source';root.mkdir();dest=Path(tmp)/'recovery';out=Path(tmp)/'outputs'
            candidates,_first=inputs(root,16);s.save_json(root/'candidates.json',candidates)
            runtimes={track:runtime(track) for track in recovery.TRACKS}
            with patch.object(s,'configure_runtime',side_effect=lambda track,_root:runtimes[track]),patch.object(validation,'preflight'),patch.object(s,'_update_cost_report'):
                self.assertEqual(recovery.run_recovery(root,dest,out),0)
                counts=[runtimes['chatgpt'].client.responses.create.call_count,runtimes['claude_gemini'].client.chat.completions.create.call_count]
                self.assertEqual(counts,[2,2])
                self.assertEqual(recovery.run_recovery(root,dest,out),0)
                self.assertEqual(counts,[runtimes['chatgpt'].client.responses.create.call_count,runtimes['claude_gemini'].client.chat.completions.create.call_count])
            state=validation._json_object(dest/'recovery_status.json')
            self.assertEqual(state['status'],'partial_r3_complete')
            self.assertFalse(state['full_campaign_complete'])
            self.assertEqual(set(state['tracks']),set(recovery.TRACKS))
            self.assertFalse((root/'chatgpt_final_screening.json').exists())


if __name__=='__main__':unittest.main()
