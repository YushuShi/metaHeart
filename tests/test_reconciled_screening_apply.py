import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import reconciled_screening_apply as apply
from scripts import monthly_evidence_update as monthly


def record(pmid,status='INCLUDE_META',effect=.8,**extra):
    return {'context_id':f'{pmid}|Tea|Stroke','pmid':str(pmid),'exposure':'Tea','cancer':'Stroke',
            'outcome':'Incidence','eligibility':'INCLUDE' if status!='EXCLUDE' else 'EXCLUDE',
            'final_status':status,'full_text_status':status,'authors':['Smith'],
            'jbi':{'grade':'Good','score_percent':90,'answers':{'q1':'Yes'}},
            'extraction':{'effect_type':'RR','effect_size':effect,'ci_lower':effect*.8,'ci_upper':effect*1.2,
                          'total_n':1000,'cases':50,'gender':'NA','design':'prospective cohort'},**extra}


def fixture():
    a=[record('11',effect=1.2),record('22','ELIGIBLE_NOT_POOLABLE'),record('33'),record('44','EXCLUDE')]
    b=copy.deepcopy(a);b[0]=record('11',effect=.7);b[0]['jbi']['grade']='Moderate'
    a[3]['extraction']=a[3]['jbi']=None;b[3]['extraction']=b[3]['jbi']=None
    sources={t:{'results':r,'protocol_version':14,'screening_models':{'first':'R1','second':t+'-R2','full_text':t+'-R3'},'screening_input_digests':{'first':'a'*64,'second':'b'*64,'full_text':'c'*64}} for t,r in [('chatgpt',a),('claude_gemini',b)]}
    selected=[]
    for i in range(4):
        track='claude_gemini' if i==0 else 'chatgpt';source=sources[track]['results'][i]
        row=copy.deepcopy(source);kind='astra' if i==0 else 'nonpoolable_policy' if i==1 else 'pending' if i==2 else 'agreement'
        row['reconciliation_receipt']={'kind':kind,'selected_track':track,
             'source_pair_sha256':apply.digest({'chatgpt':a[i],'claude_gemini':b[i]}),
             'selected_source_sha256':apply.digest(source)}
        if kind=='pending':row.update(final_status='ELIGIBLE_NOT_POOLABLE',full_text_status='ELIGIBLE_NOT_POOLABLE',manual_review_pending=True)
        selected.append(row)
    packet=apply.seal_reconciled_packet({'results':selected,'reconciliation_complete':True},sources,'d'*64)
    return sources,packet


class ReconciledApplyTests(unittest.TestCase):
    def test_seal_requires_exact_sources_results_and_whole_selected_estimates(self):
        sources,packet=fixture();frozen=copy.deepcopy(sources)
        apply.validate_reconciled_packet(packet,sources)
        changed=copy.deepcopy(packet);changed['results'][0]['extraction']['effect_size']=9
        with self.assertRaises(ValueError):apply.validate_reconciled_packet(changed,sources)
        resealed=apply.seal_reconciled_packet(changed,sources,'d'*64)
        with self.assertRaisesRegex(ValueError,'whole-source'):apply.validate_reconciled_packet(resealed,sources)
        changed_sources=copy.deepcopy(sources);changed_sources['chatgpt']['results'][0]['extraction']['effect_size']=9
        with self.assertRaisesRegex(ValueError,'lineage differs'):apply.validate_reconciled_packet(packet,changed_sources)
        self.assertEqual(sources,frozen)
        incomplete=copy.deepcopy(packet);incomplete['reconciliation_complete']=False
        with self.assertRaisesRegex(ValueError,'operationally incomplete'):
            apply.validate_reconciled_packet(incomplete,sources)
        with self.assertRaisesRegex(ValueError,'operationally incomplete'):
            apply.seal_reconciled_packet(incomplete,sources,'d'*64)

    def test_complete_good_enp_and_pending_stay_visible_unpoolable(self):
        sources,packet=fixture()
        for record in packet['results'][1:3]:
            rows=apply.display_rows(record,monthly)
            self.assertTrue(rows)
            for exposure,disease,row in rows:
                self.assertFalse(row['scientific_pooling_eligible'])
                self.assertFalse(row['subexposure_pooling_selected'])
                self.assertFalse(row['Primary Estimate'])
                self.assertEqual(row['Cases'],50)
                self.assertEqual(row['reconciliation_receipt'],record['reconciliation_receipt'])
            import pandas as pd
            self.assertTrue(monthly.meta_analysis.poolable_meta_analysis_rows(pd.DataFrame([x[2] for x in rows])).empty)

    def test_additional_source_estimates_are_separate_without_missing_value_fills(self):
        sources,packet=fixture();item=copy.deepcopy(packet['results'][0])
        extra=copy.deepcopy(item['extraction']);extra.update(effect_size=.5,ci_lower=.3,ci_upper=.8,total_n=None)
        item['additional_extractions']=[extra]
        rows=[r for exposure,disease,r in apply.display_rows(item,monthly) if disease=='Stroke']
        self.assertEqual(len(rows),2)
        self.assertEqual(rows[0]['Effect Size'],.7)
        self.assertEqual(rows[1]['Effect Size'],.5)
        self.assertIsNone(rows[1]['Sample Size'])
        self.assertNotEqual(rows[0]['Effect ID'],rows[1]['Effect ID'])
        self.assertEqual(rows[0]['JBI'],rows[1]['JBI'])

    def test_authoritative_context_replace_removes_old_effect_and_excluded_context(self):
        sources,packet=fixture();frozen=copy.deepcopy(sources)
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);cache=root/'Cached_results';out=root/'run';out.mkdir()
            (out/'combined_final_screening.json').write_text(json.dumps(packet))
            old=monthly.study_row(record('11',effect=7));old['context_id']='11|Tea|Stroke'
            excluded=monthly.study_row(record('44'));excluded['context_id']='44|Tea|Stroke'
            unrelated=monthly.study_row(record('999',effect=1.1));unrelated['context_id']='999|Tea|Stroke'
            p=cache/'tea/stroke_incidence_true_all.json';p.parent.mkdir(parents=True)
            p.write_text(json.dumps({'studies':[old,excluded,unrelated],'exposure':'Tea','cancer':'Stroke','outcome':'Incidence'}))
            calls=[]
            report=apply.apply_reconciled_results(out,cache_root=cache,validate_sources=lambda:(calls.append(True) or sources),monthly_module=monthly,expected_adjudication_digest='d'*64)
            self.assertEqual(calls,[True])
            saved=json.loads(p.read_text());rows=saved['studies']
            self.assertTrue(apply.valid_combined_cache(saved))
            self.assertEqual([r['Effect Size'] for r in rows if r['context_id']=='11|Tea|Stroke'],[.7])
            self.assertFalse(any(r['context_id']=='44|Tea|Stroke' for r in rows))
            self.assertEqual(next(r for r in rows if r['context_id']=='11|Tea|Stroke')['Quality Score'],'Moderate')
            self.assertEqual(next(r for r in rows if r['context_id']=='999|Tea|Stroke')['Effect Size'],1.1)
            self.assertEqual(saved['screening_stats']['pooling_records'],2)
            before=p.read_bytes()
            apply.apply_reconciled_results(out,cache_root=cache,validate_sources=lambda:sources,monthly_module=monthly,expected_adjudication_digest='d'*64)
            self.assertEqual(p.read_bytes(),before)
            self.assertEqual(sources,frozen)
            changed=copy.deepcopy(saved);changed['studies'][0]['Effect Size']=8
            self.assertFalse(apply.valid_combined_cache(changed))

    def test_projected_view_retains_verified_receipt_and_nonpooling(self):
        from scripts import subexposure_views as views
        sources,packet=fixture()
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);out=root/'run';out.mkdir();cache=root/'Cached_results'
            (out/'combined_final_screening.json').write_text(json.dumps(packet))
            apply.apply_reconciled_results(out,cache_root=cache,validate_sources=lambda:sources,monthly_module=monthly,expected_adjudication_digest='d'*64)
            with patch.object(views,'hierarchy_for',return_value={}):
                p=views.ensure_cache(cache,'Stroke','Tea',include=True,generate_plots=False)
                saved=json.loads(p.read_text())
                self.assertTrue(apply.valid_combined_cache(saved))
                self.assertEqual(saved['reconciliation_manifest'],packet['reconciliation_manifest'])
                held=[r for r in saved['studies'] if r['context_id'] in ('22|Tea|Stroke','33|Tea|Stroke')]
                self.assertEqual(len(held),2)
                self.assertTrue(all(r['subexposure_pooling_selected'] is False for r in held))
                source=cache/'tea/stroke_incidence_true_core.json'
                bad=json.loads(source.read_text());bad['studies'][0]['Effect Size']=99;source.write_text(json.dumps(bad))
                with self.assertRaisesRegex(ValueError,'unverified'):
                    views.ensure_cache(cache,'Stroke','Tea',include=True,generate_plots=False)

    def test_analyze_accepts_verified_combined_and_rejects_tampered_cache(self):
        import app as app_module
        app_module.app.config['TESTING']=True
        sources,packet=fixture()
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);out=root/'run';out.mkdir();cache=root/'Cached_results'
            (out/'combined_final_screening.json').write_text(json.dumps(packet))
            apply.apply_reconciled_results(out,cache_root=cache,validate_sources=lambda:sources,monthly_module=monthly,expected_adjudication_digest='d'*64)
            path=cache/'tea/stroke_incidence_true_all.json'
            with (patch.object(app_module,'get_cache_path',return_value=str(path)),
                  patch.object(app_module,'_load_verifications_for_update',return_value={}),
                  patch.object(app_module,'find_saved_study',return_value={})):
                response=app_module.app.test_client().post('/analyze',json={'disease':'Stroke','exposure':'Tea','outcome':'Incidence'})
                self.assertEqual(response.status_code,200,response.get_json())
                self.assertEqual(response.get_json()['canonical_track'],'combined')
                payload=json.loads(path.read_text());payload['studies'][0]['Effect Size']=99
                path.write_text(json.dumps(payload))
                response=app_module.app.test_client().post('/analyze',json={'disease':'Stroke','exposure':'Tea','outcome':'Incidence'})
                self.assertEqual(response.status_code,409)

    def test_invalid_lineage_stops_before_cache_mutation(self):
        sources,packet=fixture()
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);(root/'combined_final_screening.json').write_text(json.dumps(packet))
            def fail():raise RuntimeError('R3 lineage incomplete')
            with self.assertRaisesRegex(RuntimeError,'R3 lineage'):
                apply.apply_reconciled_results(root,cache_root=root/'cache',validate_sources=fail,monthly_module=monthly,expected_adjudication_digest='d'*64)
            self.assertFalse((root/'cache').exists())
            self.assertFalse((root/'combined_applied_changes.json').exists())
            with self.assertRaisesRegex(ValueError,'Current adjudication'):
                apply.apply_reconciled_results(root,cache_root=root/'cache',validate_sources=lambda:sources,monthly_module=monthly,expected_adjudication_digest='e'*64)
            self.assertFalse((root/'cache').exists())

if __name__=='__main__':unittest.main()
