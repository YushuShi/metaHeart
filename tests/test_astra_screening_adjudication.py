import copy
import csv
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock
from scripts import astra_screening_adjudication as runner
from scripts import astra_reconciliation_protocol as protocol


def row(pmid='123', n=1000, status='INCLUDE_META', **kw):
    return {'pmid':pmid,'exposure':'Tomato','cancer':'Stroke','context_id':pmid+'|Tomato|Stroke',
            'final_status':status,'full_text_status':status,'eligibility':'EXCLUDE' if status=='EXCLUDE' else 'INCLUDE',
            'extraction':{'total_n':n,'effect_type':'HR','effect_size':1.5,'ci_lower':1.2,'ci_upper':1.875,
                          'ci_confidence_level':95,'p_value':None,'wald_inputs_same_estimate':False},
            'jbi':{'grade':'Good','judgments':['yes']}, **kw}


def candidates(*pmids):
    return {'articles':[{'pmid':pmid,'pmcid':'PMC'+pmid,'title':'Tomato intake and incident stroke',
                         'abstract':'The prospective cohort included 1,000 healthy people. The hazard ratio was 1.5 (95% CI 1.2 to 1.875).',
                         'mesh':['Stroke'],'full_text':'FORBIDDEN ABSTRACT LEAK'} for pmid in pmids or ('123',)]}


def answer(request, track='chatgpt', correction=None):
    selected=track in protocol.TRACKS
    source_field='abstract' if request['stage']=='abstract' else 'full_text'
    quote=request['input'][source_field]
    return {'results':[{'context_id':ctx['context_id'],'verdict':track,'corrected_status':correction,
        'source_sufficient':selected,'confidence':'high' if selected else 'not_high',
        'explanation':'The supplied source establishes this decision.' if selected else 'The source does not resolve all disputed fields.',
        'evidence':[{'field':field,'source_field':source_field,'quote':quote}
                    for field in (['inclusion'] if correction else ctx['disputed_fields'])] if selected else []}
        for ctx in request['input']['contexts']]}


def receipt(request, **kw):
    return {'result':answer(request,**kw),'usage':{'input_tokens':100,'output_tokens':30,'cached_input_tokens':0},
            'actual_cost_usd':0.01,'actual_cost_provenance':'fixture gateway header','response_id':'test'}


def full_text(article, fmt='pmc_pdf', text=None):
    text=text or 'The prospective cohort included 2,000 healthy people. The hazard ratio was 1.5 (95% CI 1.2 to 1.875).'
    return {'status':'full_text','pmid':article['pmid'],'pmcid':article['pmcid'],'text':text,
            'sha256':protocol.text_digest(text),'identity_verified':True,'source_format':fmt,
            'source_route':'pdf' if fmt=='pmc_pdf' else 'efetch','receipt':{'verified_article':article['pmid']}}


class ReconciliationTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.out=Path(self.tmp.name)
        self.left={'results':[row()]};self.right={'results':[row(n=2000)]};self.articles=candidates()
    def tearDown(self):self.tmp.cleanup()
    def run_it(self,**kw):
        return runner.reconcile(self.left,self.right,self.articles,self.out,**kw)
    def packet(self):return json.loads((self.out/'combined_final_screening.json').read_text())
    def csv(self):
        with (self.out/'astra_manual_review.csv').open(newline='') as handle:return list(csv.DictReader(handle))

    def test_abstract_selection_and_resume_whole_source_without_fulltext(self):
        self.left['results'][0]['additional_extractions']=[{'effect_size':0.5,'marker':'left-only'}]
        self.right['results'][0]['jbi']={'grade':'Fair','judgments':['no']}
        original=copy.deepcopy((self.left,self.right));calls=Mock(side_effect=receipt);loader=Mock(side_effect=AssertionError('must not load'))
        summary=self.run_it(call_model=calls,full_text_sources=loader,execute=True)
        self.assertEqual(summary['resolution_counts'],{'astra':1});self.assertEqual(calls.call_count,1);loader.assert_not_called()
        selected=self.packet()['results'][0]
        for field in ('extraction','jbi','additional_extractions'):self.assertEqual(selected[field],self.left['results'][0][field])
        self.assertEqual((self.left,self.right),original)
        self.assertNotIn('FORBIDDEN ABSTRACT LEAK',json.dumps(calls.call_args.args[0]))
        self.run_it(call_model=calls,full_text_sources=loader,execute=True)
        self.assertEqual(calls.call_count,1)

    def test_both_nonpoolable_richer_and_tie_never_call(self):
        for richer in (False,True):
            with self.subTest(richer=richer),tempfile.TemporaryDirectory() as out:
                left=row(status='ELIGIBLE_NOT_POOLABLE');right=copy.deepcopy(left)
                if richer:right['additional_extractions']=[{'effect_size':0.7,'total_n':30}]
                calls=Mock(side_effect=AssertionError('policy bypass'))
                runner.reconcile({'results':[left]},{'results':[right]},self.articles,out,execute=True,call_model=calls)
                selected=json.loads((Path(out)/'combined_final_screening.json').read_text())['results'][0]
                self.assertEqual(selected['reconciliation_receipt']['selected_track'],'claude_gemini' if richer else 'chatgpt')
                self.assertFalse(selected['scientific_pooling_eligible']);self.assertFalse(selected['manual_poolable'])
                self.assertEqual(selected.get('additional_extractions'),right.get('additional_extractions') if richer else left.get('additional_extractions'))
                calls.assert_not_called()

    def test_exclude_nonpoolable_bypass(self):
        self.left['results'][0]['final_status']='EXCLUDE';self.right['results'][0]['final_status']='ELIGIBLE_NOT_POOLABLE'
        calls=Mock();self.run_it(call_model=calls,execute=True)
        result=self.packet()['results'][0]
        self.assertEqual(result['final_status'],'ELIGIBLE_NOT_POOLABLE');self.assertEqual(result['jbi'],self.right['results'][0]['jbi'])
        self.assertEqual(result['reconciliation_receipt']['selected_track'],'claude_gemini');calls.assert_not_called()

    def test_abstract_uncertain_only_then_verified_pdf(self):
        order=[]
        def transport(request):
            order.append(request['stage']);return receipt(request,track='uncertain' if request['stage']=='abstract' else 'claude_gemini')
        def loader(article):order.append('retrieve');return full_text(article)
        summary=self.run_it(execute=True,call_model=transport,full_text_sources=loader)
        self.assertEqual(order,['abstract','retrieve','full_text']);self.assertEqual(summary['manual_contexts'],0)
        selected=self.packet()['results'][0]
        self.assertEqual(selected['extraction'],self.right['results'][0]['extraction'])
        self.assertEqual(selected['reconciliation_receipt']['stage'],'full_text')

    def test_unresolved_fulltext_manual_includes_side_by_side_values(self):
        summary=self.run_it(execute=True,call_model=lambda request:receipt(request,track='uncertain'),full_text_sources=full_text)
        self.assertEqual(summary['manual_contexts'],1);manual=self.csv()[0]
        self.assertEqual(manual['chatgpt_total_n'],'1000');self.assertEqual(manual['claude_gemini_total_n'],'2000')
        self.assertIn('chatgpt_status',manual);self.assertIn('exclusion_reason',manual)
        selected=self.packet()['results'][0];self.assertFalse(selected['scientific_pooling_eligible']);self.assertTrue(selected['manual_review_pending'])
        self.assertEqual(selected['reconciliation_receipt']['pending_kind'],'manual')

    def test_checked_unavailable_is_manual_but_unprepared_blocks_apply(self):
        call=lambda request:receipt(request,track='uncertain')
        with self.assertRaises(runner.IncompleteReconciliation):self.run_it(execute=True,call_model=call)
        self.assertEqual(self.csv(),[]);self.assertFalse(self.packet()['reconciliation_complete'])
        def unavailable(article):return {'status':'unavailable','pmid':article['pmid'],'pmcid':article['pmcid'],'reason':'No accessible full text.'}
        summary=self.run_it(execute=True,call_model=Mock(side_effect=AssertionError('cached')),full_text_sources=unavailable)
        self.assertEqual(summary['manual_contexts'],1);self.assertTrue(self.packet()['reconciliation_complete'])

    def test_wrong_fulltext_identity_or_hash_never_enters_model(self):
        for field,value in (('pmid','999'),('sha256','bad'),('identity_verified',False)):
            with self.subTest(field=field),tempfile.TemporaryDirectory() as out:
                calls=Mock(side_effect=lambda request:receipt(request,track='uncertain'))
                def loader(article):return {**full_text(article),field:value}
                with self.assertRaises(runner.IncompleteReconciliation):
                    runner.reconcile(self.left,self.right,self.articles,out,execute=True,call_model=calls,full_text_sources=loader)
                self.assertEqual(calls.call_count,1)
                self.assertEqual(json.loads((Path(out)/'astra_reconciliation_summary.json').read_text())['manual_contexts'],0)

    def test_missing_numeric_quote_is_rejected_receipted_and_explicit_retry(self):
        def bad(request):
            result=receipt(request);result['result']['results'][0]['evidence'][0]['quote']='The hazard ratio was 1.5';return result
        with self.assertRaises(runner.IncompleteReconciliation):self.run_it(execute=True,call_model=bad)
        saved=list((self.out/'astra_receipts').glob('*.json'));self.assertEqual(len(saved),1)
        self.assertEqual(json.loads(saved[0].read_text())['status'],'invalid_response')
        calls=Mock(side_effect=receipt)
        with self.assertRaises(runner.IncompleteReconciliation):self.run_it(execute=True,call_model=calls)
        calls.assert_not_called()
        summary=self.run_it(execute=True,call_model=calls,retry_failed=True)
        self.assertEqual(calls.call_count,1);self.assertEqual(summary['historical_api_attempts'],2);self.assertAlmostEqual(summary['cost_usd'],0.02)

    def test_transport_failure_closes_call_gate_for_other_articles(self):
        self.left={'results':[row(str(i)) for i in range(1,5)]};self.right={'results':[row(str(i),n=2000) for i in range(1,5)]};self.articles=candidates('1','2','3','4')
        calls=Mock(side_effect=RuntimeError('SECRET MUST NOT SAVE'))
        with self.assertRaises(runner.IncompleteReconciliation):self.run_it(execute=True,call_model=calls)
        self.assertEqual(calls.call_count,1);self.assertEqual(self.csv(),[])
        self.assertNotIn('SECRET MUST NOT SAVE',''.join(p.read_text() for p in (self.out/'astra_receipts').glob('*.json')))

    def test_changed_source_digest_requires_new_call_old_costs_retained(self):
        calls=Mock(side_effect=receipt);self.run_it(execute=True,call_model=calls)
        self.left['results'][0]['jbi']['audit_version']=2
        summary=self.run_it(execute=True,call_model=calls)
        self.assertEqual(calls.call_count,2);self.assertEqual(summary['historical_api_attempts'],2)

    def test_confident_status_correction_excludes_without_mixing_numbers(self):
        self.articles['articles'][0]['abstract']='This was a cross-sectional study of prevalent stroke.'
        summary=self.run_it(execute=True,call_model=lambda request:receipt(request,track='claude_gemini',correction='EXCLUDE'))
        result=self.packet()['results'][0]
        self.assertEqual(result['final_status'],'EXCLUDE');self.assertFalse(result['scientific_pooling_eligible'])
        self.assertEqual(result['extraction'],self.right['results'][0]['extraction']);self.assertEqual(summary['manual_contexts'],0)

    def test_human_previous_preserved_and_not_adjudicated(self):
        previous={'results':[row(n=777,human_adjudication={'reviewer':'fixture'},manual_poolable=False)]}
        calls=Mock();self.run_it(previous_packet=previous,execute=True,call_model=calls)
        result=self.packet()['results'][0];self.assertEqual(result['extraction'],previous['results'][0]['extraction']);self.assertFalse(result['manual_poolable']);calls.assert_not_called()
        self.assertEqual(result['reconciliation_receipt']['kind'],'human')

    def test_hypertension_outcome_retained_as_excluded_but_exposure_word_not_filtered(self):
        for packet in (self.left,self.right):
            record=packet['results'][0];record['cancer']='Hypertension';record['context_id']='123|Tomato|Hypertension'
        calls=Mock();self.run_it(execute=True,call_model=calls)
        result=self.packet()['results'][0];self.assertEqual(result['final_status'],'EXCLUDE');self.assertFalse(result['scientific_pooling_eligible']);calls.assert_not_called()
        self.assertFalse(protocol.excluded_outcome({'exposure':'Hypertension medication','disease':'Stroke'}))

    def test_source_independent_hold_is_not_lifted(self):
        self.left['results'][0]['manual_poolable']=False
        self.run_it(execute=True,call_model=receipt)
        self.assertFalse(self.packet()['results'][0]['manual_poolable'])

    def test_no_execute_does_not_call_or_mark_manual(self):
        calls=Mock();summary=self.run_it(call_model=calls)
        calls.assert_not_called();self.assertEqual(summary['status'],'incomplete');self.assertEqual(self.csv(),[])

    def test_poolability_supported_as_field_without_numeric_requirement(self):
        self.right['results'][0]['extraction']=copy.deepcopy(self.left['results'][0]['extraction'])
        self.right['results'][0]['final_status']='ELIGIBLE_NOT_POOLABLE'
        self.run_it(execute=True,call_model=lambda request:receipt(request,track='claude_gemini'))
        result=self.packet()['results'][0];self.assertEqual(result['final_status'],'ELIGIBLE_NOT_POOLABLE');self.assertFalse(result['manual_poolable'])

    def test_manual_csv_human_notes_survive_replay(self):
        self.run_it(execute=True,call_model=lambda request:receipt(request,track='uncertain'),full_text_sources=full_text)
        rows=self.csv();rows[0]['HumanNotes']='Awaiting independent clinical decision.'
        path=self.out/'astra_manual_review.csv'
        with path.open('w',newline='') as handle:
            writer=csv.DictWriter(handle,fieldnames=list(rows[0]));writer.writeheader();writer.writerows(rows)
        with self.assertRaises(runner.IncompleteReconciliation):
            self.run_it(execute=True,call_model=Mock(side_effect=AssertionError('human note blocks calls')),full_text_sources=full_text)
        self.assertFalse(self.packet()['reconciliation_complete'])
        self.assertEqual(self.csv()[0]['HumanNotes'],'Awaiting independent clinical decision.')

    def test_durable_response_received_recovers_without_rebilling(self):
        self.run_it(execute=True,call_model=receipt)
        path=next((self.out/'astra_receipts').glob('*.json'))
        saved=json.loads(path.read_text());saved['status']='response_received';saved.pop('results')
        path.write_text(json.dumps(saved))
        calls=Mock(side_effect=AssertionError('Do not rebill'))
        self.run_it(execute=True,call_model=calls)
        self.assertEqual(json.loads(path.read_text())['status'],'complete');calls.assert_not_called()
        self.assertTrue((self.out/'astra_requests'/(saved['request_digest']+'.json')).exists())

    def test_interrupted_pending_attempt_needs_explicit_retry(self):
        with self.assertRaises(KeyboardInterrupt):self.run_it(execute=True,call_model=Mock(side_effect=KeyboardInterrupt))
        calls=Mock(side_effect=receipt)
        with self.assertRaises(runner.IncompleteReconciliation):self.run_it(execute=True,call_model=calls)
        calls.assert_not_called()
        self.assertEqual(len(list((self.out/'astra_requests').glob('*.json'))),1)
        summary=self.run_it(execute=True,call_model=calls,retry_failed=True)
        self.assertEqual(summary['historical_api_attempts'],2);self.assertIsNone(summary['cost_usd'])

    def test_concurrent_human_csv_edit_blocks_publication_but_saves_response(self):
        def transport(request):
            (self.out/'astra_manual_review.csv').write_text('ContextID,HumanDecision\n123|Tomato|Stroke,EXCLUDE\n')
            return receipt(request)
        with self.assertRaises(runner.IncompleteReconciliation):self.run_it(execute=True,call_model=transport)
        self.assertIn('EXCLUDE',(self.out/'astra_manual_review.csv').read_text())
        self.assertFalse((self.out/'combined_final_screening.json').exists())
        self.assertEqual(json.loads(next((self.out/'astra_receipts').glob('*.json')).read_text())['status'],'complete')

    def test_deterministic_context_chunks_and_parallel_result_order(self):
        def make(n):
            return [row(n=n,exposure='Food'+str(i),context_id='123|Food'+str(i)+'|Stroke') for i in range(10)]
        self.left={'results':make(1000)};self.right={'results':make(2000)}
        calls=Mock(side_effect=receipt)
        summary=self.run_it(execute=True,call_model=calls,contexts_per_request=4,workers=2)
        self.assertEqual(calls.call_count,3);self.assertEqual(summary['contexts'],10)
        self.assertEqual(sorted(len(call.args[0]['input']['contexts']) for call in calls.call_args_list),[2,4,4])
        self.run_it(execute=True,call_model=calls,contexts_per_request=4,workers=2)
        self.assertEqual(calls.call_count,3)

    def test_schema_rejects_invented_bundle_and_bad_quote(self):
        compare=runner.comparison.compare_final_packets(self.left,self.right,self.articles)
        request=protocol.build_request(self.articles['articles'][0],compare['records'],{'123|Tomato|Stroke':(self.left['results'][0],self.right['results'][0])},'abstract')
        payload=answer(request);payload['results'][0]['new_effect_size']=3
        with self.assertRaises(protocol.ReconciliationValidationError):protocol.validate_response(payload,request)
        payload=answer(request);payload['results'][0]['evidence'][0]['quote']='A completely invented quotation.'
        with self.assertRaises(protocol.ReconciliationValidationError):protocol.validate_response(payload,request)
        with self.assertRaises(protocol.ReconciliationValidationError):protocol.build_request(self.articles['articles'][0],compare['records'],{'123|Tomato|Stroke':(self.left['results'][0],self.right['results'][0])},'abstract',model='gpt-5.6-sol')


if __name__=='__main__':unittest.main()
