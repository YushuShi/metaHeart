import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pandas as pd
import app as web
import meta_analysis
from scripts import monthly_evidence_update as monthly
from scripts.evidence_display import is_displayable, is_eligible_fair, exclude_fair_from_pooling


class FairVisibilityTests(unittest.TestCase):
    def item(self):
        return {'pmid': '123456', 'context_id': '123456|Coffee|test',
                'exposure': 'Coffee', 'cancer': web.DEFAULT_DISEASE,
                'eligibility': 'INCLUDE', 'final_status': 'ELIGIBLE_NOT_POOLABLE',
                'full_text_status': 'ELIGIBLE_NOT_POOLABLE', 'track': 'chatgpt',
                'jbi': {'grade': 'Fair', 'answers': {'q1': 'Yes'}}, 'extraction': {}}

    def test_fair_without_quantities_is_retained_but_exclusion_is_not(self):
        item = self.item()
        self.assertTrue(is_displayable(item))
        self.assertTrue(is_eligible_fair(item))
        row = monthly.study_row(item)
        self.assertIsNone(row['Effect Size'])
        self.assertIsNone(row['Lower CI'])
        self.assertIsNone(row['Sample Size'])
        self.assertTrue(row['display_only'])
        item['final_status'] = 'EXCLUDE'
        self.assertFalse(is_displayable(item))
        self.assertFalse(is_eligible_fair(item))

    def test_invalid_fair_quantities_do_not_break_the_table_projection(self):
        item = self.item()
        item['extraction'] = {'effect_size': 'NA', 'ci_lower': 0, 'ci_upper': -1,
                              'total_n': 'NA', 'needs_inversion': True}
        row = monthly.study_row(item)
        self.assertIsNone(row['Effect Size'])
        self.assertIsNone(row['SE'])

    def test_fair_does_not_enter_statistical_input(self):
        rows = pd.DataFrame([{'PMID': '1', 'Quality Score': 'Good'},
                             {'PMID': '2', 'Quality Score': 'FAIR'},
                             {'PMID': '3', 'Quality Score': 'Moderate'}])
        self.assertEqual(exclude_fair_from_pooling(rows)['PMID'].tolist(), ['1', '3'])
        fn = getattr(meta_analysis, 'poolable_meta_analysis_rows', None) or meta_analysis.filter_manual_review_pooling
        self.assertEqual(fn(rows)['PMID'].tolist(), ['1', '3'])
        self.assertEqual(len(rows), 3)

    def test_api_serves_fair_only_scope_and_rejects_fair_pooling(self):
        web.app.config['TESTING'] = True
        client = web.app.test_client()
        row = monthly.study_row(self.item())
        # Complete numbers still must not bypass the quality gate.
        row.update({'Effect Type': 'RR', 'Effect Size': 1.1, 'Lower CI': 0.9,
                    'Upper CI': 1.3, 'Sample Size': 1000, 'Cases': 100})
        packet = {'success': True, 'canonical_track': 'chatgpt', 'studies': [row],
                  'exposure': 'Coffee', 'headline': None, 'plot_url': None}
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary)/'cache.json'
            path.write_text(json.dumps(packet))
            with patch.object(web, 'get_cache_path', return_value=str(path)), \
                 patch.object(web, '_load_verifications_for_update', return_value={}):
                body = {'disease': web.DEFAULT_DISEASE, 'exposure': 'Coffee',
                        'outcome': 'Incidence', 'exclude_meta': True}
                response = client.post('/analyze', json=body)
                self.assertEqual(response.status_code, 200)
                saved = response.get_json()
                self.assertEqual(len(saved['studies']), 1)
                self.assertIsNone(saved['headline'])
                with patch.object(meta_analysis, 'perform_meta_analysis') as pool:
                    rejected = client.post('/reanalyze', json={**body,
                        'quality_filter': 'All', 'studies': saved['studies']})
                    self.assertEqual(rejected.status_code, 400)
                    pool.assert_not_called()
        html = client.get('/').get_data(as_text=True)
        self.assertIn('<option value="Moderate+" selected>', html)
        self.assertIn('id="no-pooling-note"', html)


    def test_visible_fair_does_not_change_pooled_estimate(self):
        good = monthly.study_row(self.item())
        good.update({'PMID': '654321', 'Study': 'Good et al. (2020)',
                     'Effect Type': 'RR', 'Effect Size': 0.8, 'Lower CI': 0.6,
                     'Upper CI': 1.0, 'SE': 0.130309, 'Sample Size': 1000,
                     'Cases': 100, 'Estimated Cases': 100, 'Quality Score': 'Good',
                     'display_only': False})
        fair = dict(good, **{'PMID': '123456', 'Study': 'Fair et al. (2020)',
                             'Quality Score': 'Fair', 'Effect Size': 20.,
                             'Lower CI': 10., 'Upper CI': 30., 'SE': 0.3,
                             'display_only': True, 'Effect ID': 'fair-effect'})
        good['Effect ID'] = 'good-effect'
        kwargs = dict(disease=web.DEFAULT_DISEASE, exposure='Coffee',
                      outcome='Incidence', generate_plots=False)
        single = pd.DataFrame([good]); both = pd.DataFrame([good, fair])
        baseline = meta_analysis.perform_meta_analysis(single, df_all=single, **kwargs)
        visible = meta_analysis.perform_meta_analysis(both, df_all=both, **kwargs)
        self.assertTrue(baseline.get('success'), baseline)
        self.assertTrue(visible.get('success'), visible)
        self.assertEqual(baseline['headline'], visible['headline'])
        self.assertEqual(len(visible['studies']), 2)

    def test_real_javascript_visibility_and_disabled_selection(self):
        import subprocess
        source = (Path(__file__).resolve().parents[1]/'static/script.js').read_text()
        start = source.index('    function applyFilters() {')
        end = source.index('\n    function ', start + 10)
        code = source[start:end]
        start = source.index('    function selectedStudiesFromTable() {')
        end = source.index('\n    async function ', start + 10)
        code += source[start:end]
        js = """const assert=require('assert');
let allStudies=[{'Quality Score':'Fair'}, {'Quality Score':'Good'}], currentStudies=[];
const window={CaseCounts:{rememberSelection(){},restoreSelection(){}}};
function clearCohortSelectionForCandidates(){}
const elements={filterQuality:{value:'Moderate+'}};
function meetsDefaultJbiThreshold(s){return ['Moderate','Good'].includes(s['Quality Score']);}
function sortCurrentStudies(){};function renderStudiesTable(){};
const document={querySelectorAll(){return [{checked:true,disabled:true,dataset:{index:'0'}},{checked:true,disabled:false,dataset:{index:'1'}}]}};
"""+code+"""
applyFilters();assert.equal(currentStudies.length,2);
const selected=selectedStudiesFromTable();assert.equal(selected.length,1);assert.equal(selected[0]['Quality Score'],'Good');
"""
        result=subprocess.run(['node','-e',js],capture_output=True,text=True)
        self.assertEqual(result.returncode,0,result.stderr)

    def test_real_javascript_clears_stale_analysis_for_fair_only_scope(self):
        import subprocess
        source = (Path(__file__).resolve().parents[1]/'static/script.js').read_text()
        start = source.index('        // Clear the previous scope before rendering')
        end = source.index('        if (elements.forestPlot && data.plot_url)', start)
        js = """const assert=require('assert');let lastHeadlineData={pooled_es:2},lastHeadlineStudyCount=3;
function el(){return {src:'old.png',classList:{add(){this.hidden=true},toggle(k,v){this.hidden=v}},removeAttribute(k){delete this[k]}};}
const elements={};for(const name of ['headlineResult','heterogeneityStats','influenceSection','pooledPowerAnalysis','forestPlot','funnelPlot','baujatPlot'])elements[name]=el();
const notice=el();const document={getElementById(){return notice}};const data={headline:null};
"""+source[start:end]+"""
assert.equal(lastHeadlineData,null);assert.equal(lastHeadlineStudyCount,null);
assert.equal(elements.headlineResult.classList.hidden,true);
assert.equal(elements.forestPlot.src,undefined);assert.equal(elements.funnelPlot.src,undefined);
assert.equal(elements.baujatPlot.src,undefined);assert.equal(notice.classList.hidden,false);
"""
        result=subprocess.run(['node','-e',js],capture_output=True,text=True)
        self.assertEqual(result.returncode,0,result.stderr)


if __name__ == '__main__':
    unittest.main()
