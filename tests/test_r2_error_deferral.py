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
from scripts import run_completed_r1 as continuation
from tests.test_completed_r1_continuation import make_source


def inputs(root, count=48):
    candidate = {'schema_version':1,'articles':[{'pmid':'123','title':'Diet and incident cardiovascular disease',
       'abstract':'A prospective cohort study.','mesh':[], 'candidate_contexts':[
           {'exposure':f'Exposure {i:02}', 'cancer':'Cardiovascular disease', 'outcome':'Incidence'} for i in range(count)]}]}
    expected=s.expected_contexts(candidate)
    rows=[{k:v[k] for k in ('context_id','pmid','exposure','cancer','outcome')} | {'decision':'PASS','reason':'Potentially relevant cohort.'} for v in expected.values()]
    model=s.CHATGPT_FIRST_MODEL
    packet={'schema_version':2,'track':'chatgpt','model':model,'protocol_version':s.FIRST_SCREEN_PROTOCOL_VERSION,
      'input_digest':s.first_input_digest(candidate,model),'source_candidates':1,'source_contexts':count,'pass':count,'fail':0,
      'usage':{**s.empty_usage(model),'calls':1,'input_tokens':10},'results':rows,'packet_seal_version':1}
    packet['packet_sha256']=s.stable_json_digest(packet)
    s.save_json(root/'chatgpt_first_screen.json',packet)
    return candidate,packet


def response_factory(track):
    def create(**kwargs):
        prompt=kwargs['input'] if track=='chatgpt' else kwargs['messages'][-1]['content']
        articles,_=json.JSONDecoder().raw_decode(prompt.split('ARTICLES:\n',1)[1])
        ids=[v['context_id'] for a in articles for v in a['contexts']]
        payload={'results':[{'context_id':cid,'eligibility':'EXCLUDE','exclusion_code':'S2-EXPOSURE-MISMATCH',
           'reason':'The exposure is not evaluated.','extraction':None,'jbi':None} for cid in ids]}
        if track=='chatgpt':return SimpleNamespace(output_text=json.dumps(payload),usage=SimpleNamespace(input_tokens=10,output_tokens=5))
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps(payload)))],
            usage=SimpleNamespace(prompt_tokens=10,completion_tokens=5))
    return Mock(side_effect=create)


class R2DeferralTests(unittest.TestCase):
    def test_both_tracks_continue_after_four_errors_preserve_rejected_rows_and_never_retry_held_contexts(self):
        for track in ('chatgpt','claude_gemini'):
            with self.subTest(track=track),tempfile.TemporaryDirectory() as tmp,patch.dict(os.environ,{'SECOND_SCREEN_CONTINUE_ON_ERROR':'1'}):
                root=Path(tmp);candidate,first=inputs(root)
                if track=='claude_gemini':first=validation.share_first_screen(root,candidate,s.CHATGPT_FIRST_MODEL)
                create=response_factory(track)
                client=SimpleNamespace(responses=SimpleNamespace(create=create)) if track=='chatgpt' else SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
                runtime=s.TrackRuntime(track,client,s.CHATGPT_FIRST_MODEL,s.CHATGPT_SECOND_MODEL if track=='chatgpt' else s.CLAUDE_SECOND_MODEL,
                    s.CHATGPT_FULL_TEXT_MODEL if track=='chatgpt' else s.GEMINI_FULL_TEXT_MODEL,'responses' if track=='chatgpt' else 'chat_completions')
                original=s._write_screening_result_shard
                def writer(*args,**kwargs):
                    if int(kwargs['results'][0]['exposure'].split()[-1])<32:
                        raise s.ScreeningValidationError('Durable second-screen extraction audit is invalid')
                    return original(*args,**kwargs)
                with patch.object(s,'_write_screening_result_shard',side_effect=writer),patch.object(s,'_update_cost_report'),self.assertRaises(s.DeferredScreeningPassComplete) as caught:
                    s.run_second_track(root,candidate,first,runtime,concurrency=2)
                report=caught.exception.report
                self.assertEqual(create.call_count,6)
                self.assertEqual(report['completed_contexts'],16)
                self.assertEqual(report['deferred_contexts'],32)
                self.assertEqual(report['untouched_contexts'],0)
                self.assertEqual(len(list((root/f'{track}_second_screen_rejected_results').glob('*.json'))),4)
                self.assertFalse((root/f'{track}_second_screen.json').exists())
                before=copy.deepcopy(json.loads((root/f'{track}_second_screen_progress.json').read_text()))
                with patch.object(s,'_update_cost_report'),self.assertRaises(s.DeferredScreeningPassComplete):
                    s.run_second_track(root,candidate,first,runtime,concurrency=2)
                self.assertEqual(create.call_count,6)
                after=json.loads((root/f'{track}_second_screen_progress.json').read_text())
                self.assertEqual(before['usage'],after['usage'])
                self.assertEqual(before['deferred_screening_problems'],after['deferred_screening_problems'])

    def test_request_exception_is_recorded_once_and_next_chunk_runs(self):
        with tempfile.TemporaryDirectory() as tmp,patch.dict(os.environ,{'SECOND_SCREEN_CONTINUE_ON_ERROR':'1'}):
            root=Path(tmp);candidate,first=inputs(root,16)
            valid=response_factory('chatgpt'); calls=[]
            def create(**kwargs):
                calls.append(kwargs)
                if len(calls)==1:raise RuntimeError('Provider rejects request Key=SECRET')
                return valid(**kwargs)
            runtime=s.TrackRuntime('chatgpt',SimpleNamespace(responses=SimpleNamespace(create=create)),s.CHATGPT_FIRST_MODEL,
                s.CHATGPT_SECOND_MODEL,s.CHATGPT_FULL_TEXT_MODEL,'responses')
            with patch.object(s,'_update_cost_report'),self.assertRaises(s.DeferredScreeningPassComplete) as caught:
                s.run_second_track(root,candidate,first,runtime,concurrency=1)
            self.assertEqual(len(calls),2)
            self.assertEqual(caught.exception.report['completed_contexts'],8)
            self.assertNotIn('SECRET',(root/'screening_problem_ledger.json').read_text())

    def test_coordinator_still_propagates_failed_persistence(self):
        runtime=s.TrackRuntime('chatgpt',Mock(),s.CHATGPT_FIRST_MODEL,s.CHATGPT_SECOND_MODEL,s.CHATGPT_FULL_TEXT_MODEL,'responses')
        with tempfile.TemporaryDirectory() as tmp,self.assertRaises(OSError):
            s._run_units_with_problem_deferral(Path(tmp),runtime,'second',[1,2],
                lambda unit: (_ for _ in ()).throw(OSError('disk error')),lambda unit:[str(unit)],str,{},lambda:None,continue_on_errors=True)

    def test_main_pass_completion_moves_to_other_track_and_preserves_r3_hold(self):
        with tempfile.TemporaryDirectory() as tmp:
            source,snapshot=Path(tmp)/'source',Path(tmp)/'snapshot';make_source(source)
            manifest=continuation.prepare(source,snapshot)
            def runtime(name,root):return s.TrackRuntime(name,Mock(),s.CHATGPT_FIRST_MODEL,
                s.CHATGPT_SECOND_MODEL if name=='chatgpt' else s.CLAUDE_SECOND_MODEL,
                s.CHATGPT_FULL_TEXT_MODEL if name=='chatgpt' else s.GEMINI_FULL_TEXT_MODEL,'responses')
            with patch.object(s,'configure_runtime',side_effect=runtime):
                task=continuation.CompletedR1Runner(source,snapshot,Path(tmp)/'outputs',manifest)
            def stage(name):
                task.state['stages'][name]={'status':'running'}
                raise s.DeferredScreeningPassComplete({'status':'main_pass_complete_with_deferred',
                    'track':'chatgpt' if name=='r2' else 'claude_gemini','completed_contexts':1,'deferred_contexts':1,'untouched_contexts':0})
            with patch.object(task,'run_stage',side_effect=stage) as run:
                self.assertEqual(task.run_completed(),0)
            self.assertEqual([x.args[0] for x in run.call_args_list],['r2','validation-r2'])
            self.assertEqual(task.state['status'],'r2_passes_complete_with_deferred')
            self.assertEqual(task.state['stages']['r3']['status'],'pending')
            self.assertEqual(task.state['stages']['r2']['status'],'main_pass_complete_with_deferred')


if __name__=='__main__':unittest.main()
