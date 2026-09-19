import copy
import json
import tempfile
import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch
import pandas as pd
import app as web
import meta_analysis
from scripts import subexposure_views as views
from scripts.subexposure_policy import descendants, include_mode
from scripts.exposure_taxonomy import exposure_category, CATEGORY_COLORS

ROOT=Path(__file__).resolve().parents[1]

class SubexposureTests(unittest.TestCase):
    def row(self, pmid, source, effect=0.8, **extras):
        return {'PMID':pmid,'Study':f'Study {pmid}','Direct Exposure':source,
                'Quality Score':'Good','Effect Type':'RR','Effect Size':effect,
                'Lower CI':effect*.8,'Upper CI':effect*1.2,'Sample Size':1000,
                'Cases':None,'JBI':{'q1':'Yes'},'exposure_measurement_type':'human_biospecimen',**extras}

    def test_transitive_diamond_has_no_duplicate_rows_and_parent_covers_child(self):
        h={'Leaf':['Branch','Parent'],'Branch':['Parent']}
        sources={'Leaf':[self.row('1','Leaf')],'Branch':[self.row('2','Branch')],'Parent':[self.row('3','Parent')]}
        original=copy.deepcopy(sources)
        yes=views.projection(sources,'Parent',h,True)
        no=views.projection(sources,'Parent',h,False)
        child=views.projection(sources,'Branch',h,True)
        self.assertEqual(len(yes),3);self.assertEqual(len(no),1)
        self.assertTrue({r['PMID'] for r in child}<={r['PMID'] for r in yes})
        self.assertEqual(len({r['subexposure_projection_id'] for r in yes}),3)
        self.assertEqual(sources,original)
        self.assertTrue(all(r['exposure_measurement_type']=='human_biospecimen' for r in yes))

    def test_overlapping_parent_child_effects_are_visible_but_pool_once(self):
        sources={'Leaf':[self.row('1','Leaf',1.5)],'Parent':[self.row('1','Parent')]}
        rows=views.projection(sources,'Parent',{'Leaf':['Parent']},True)
        self.assertEqual(len(rows),2)
        pool=views.selected_pooling_rows(rows)
        self.assertEqual(len(pool),1);self.assertEqual(pool[0]['subexposure_source'],'Parent')
        self.assertEqual(sum(r['Sample Size'] for r in pool),1000)

    def test_fair_and_disease_gates_survive_inheritance(self):
        fair=self.row('1','Leaf',**{'Quality Score':'Fair','Effect Size':None,'Sample Size':None})
        disease=self.row('2','Leaf',pool_in_disease_parent_meta_analysis=False)
        rows=views.projection({'Leaf':[fair,disease]},'Parent',{'Leaf':['Parent']},True)
        self.assertEqual(len(rows),2);self.assertEqual(views.selected_pooling_rows(rows),[])
        self.assertFalse(rows[1]['pool_in_disease_parent_meta_analysis'])
        self.assertFalse(rows[1]['pool_in_parent_meta_analysis'])

    def test_new_fatty_acids_b_vitamins_and_all_patterns_have_consistent_categories(self):
        for name in ['Oleic acid','Erucic acid','Nervonic acid','Capric acid','Caprylic acid','Omega-9 fatty acids']:
            self.assertEqual(exposure_category(name,ROOT),'Fatty Acids & Lipids',name)
        for name in ['Vitamin B5','Nicotinic acid','Pyridoxal 5′-phosphate (PLP)']:
            self.assertEqual(exposure_category(name,ROOT),'B Vitamins',name)
        for name in ['DASH diet','MIND diet','Mediterranean diet','Intermittent fasting','Dietary plant diversity']:
            self.assertEqual(exposure_category(name,ROOT),'Diet',name)
        self.assertEqual(len({CATEGORY_COLORS[c] for c in ['Diet','B Vitamins','Fatty Acids & Lipids']}),3)

    def test_invalid_mode_and_cycle_are_rejected(self):
        self.assertTrue(include_mode());self.assertFalse(include_mode('no'))
        with self.assertRaises(ValueError):include_mode('perhaps')
        with self.assertRaises(ValueError):descendants('A',{'A':['B'],'B':['A']})

    def test_named_subpopulation_does_not_double_count_unspecified_total(self):
        rows=views.projection({'Parent':[self.row('1','Parent'), self.row('1','Parent',1.2,independent_population_id='subset')]},'Parent',{},True)
        self.assertEqual(len(rows),2)
        self.assertEqual(len(views.selected_pooling_rows(rows)),1)

    def test_inflight_reanalysis_is_discarded_after_mode_changes(self):
        script=(ROOT/'static/script.js').read_text()
        function=script.split('    async function requestReanalysis(',1)[1].split('    // Run Analysis Function',1)[0]
        function='async function requestReanalysis('+function
        harness='''
const assert=require('node:assert/strict');
let subexposureRequestSequence=1, finish;
const window={metaIncludeSubexposures:()=>false,AnalysisSettings:{get:()=>({age:60,years:10,sex:'both'})},CaseCounts:{minimum:()=>0}};
const elements={outcome:{value:'Incidence'}};
const uiText=x=>x;
const selectedQualityFilter=()=>'Moderate+';
const fairQualityRequested=()=>false;
const fetch=async()=>{await new Promise(resolve=>finish=resolve);return {ok:true,json:async()=>({include_subexposures:'no'})};};
'''+function+'''
(async()=>{
 const pending=requestReanalysis([], {disease:'Test',exposure:'Test'});
 subexposureRequestSequence+=2; // Yes then No again must still reject the old No response.
 finish();
 await assert.rejects(pending, error=>error.name==='AbortError');
})().catch(error=>{console.error(error);process.exitCode=1;});
'''
        result=subprocess.run(['node','-e',harness],capture_output=True,text=True)
        self.assertEqual(result.returncode,0,result.stderr)

    def test_api_modes_and_derived_cache_preserve_sources(self):
        web.app.config['TESTING']=True;client=web.app.test_client()
        disease=web.DEFAULT_DISEASE
        h={'Oleic acid':['Omega-9 fatty acids']}
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)/'Cached_results';source=root/'oleic_acid'/f'{views.key(disease)}_incidence_true_core.json'
            source.parent.mkdir(parents=True)
            source.write_text(json.dumps({'canonical_track':'chatgpt','exposure':'Oleic acid','cancer':disease,'studies':[self.row('1','Oleic acid')]}))
            before=source.read_bytes()
            def fake_analysis(frame,*args,**kwargs):
                return {'success':True,'headline':{'pooled_es':float(frame['Effect Size'].mean()),'n_studies':len(frame)},'plot_url':None,'funnel_plot_url':None,'baujat_plot_url':None}
            with patch.object(web,'CACHE_DIR',str(root)),patch.object(views,'hierarchy_for',return_value=h),patch.object(web,'_load_verifications_for_update',return_value={}),patch.object(meta_analysis,'perform_meta_analysis',side_effect=fake_analysis):
                yes=client.post('/analyze',json={'disease':disease,'exposure':'Omega-9 fatty acids','exclude_meta':True,'include_subexposures':True})
                self.assertEqual(yes.status_code,200,yes.get_json())
                self.assertEqual(len(yes.get_json()['studies']),1)
                self.assertEqual(yes.get_json()['include_subexposures'],'yes')
                no=client.post('/analyze',json={'disease':disease,'exposure':'Omega-9 fatty acids','exclude_meta':True,'include_subexposures':False})
                self.assertEqual(no.status_code,400)
                self.assertEqual(before,source.read_bytes())
        html=client.get('/?include_subexposures=no').get_data(as_text=True)
        self.assertIn('id="include-subexposures-toggle"',html)
        self.assertIn('aria-pressed="false"',html)
        self.assertIn('/summary?include_subexposures=no',html)

if __name__=='__main__':unittest.main()
