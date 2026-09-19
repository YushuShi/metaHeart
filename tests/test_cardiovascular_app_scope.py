import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import app as app_module
from effect_measure import load_disease_registry


ROOT = Path(__file__).resolve().parents[1]


class CardiovascularAppScopeTests(unittest.TestCase):
    def setUp(self):
        app_module.app.config['TESTING'] = True
        self.client = app_module.app.test_client()
        self.registry = list(load_disease_registry())

    def test_homepage_lists_all_registry_conditions_in_csv_order_with_risks(self):
        html = self.client.get('/').get_data(as_text=True)
        options = re.findall(
            r'<option value="([^"]+)" data-disease="[^"]+"\s+'
            r'data-scope-key="[^"]+" data-baseline-risk="([^"]+)"\s+'
            r'data-baseline-risk-percent="([^"]+)"',
            html,
        )

        self.assertEqual([option[0] for option in options], [
            record['canonical_name'] for record in self.registry
        ])
        self.assertEqual(
            [float(option[1]) for option in options],
            [record['baseline_risk'] for record in self.registry],
        )
        self.assertEqual(len(options), 16)
        self.assertIn('id="pooled-incidence" value="" readonly', html)
        self.assertIn('id="settings-sex"', html)
        self.assertIn('data-baseline-risk-percent="3.69"', html)
        self.assertNotIn('Prostate cancer', html)

    def test_disease_api_exposes_incidence_only_and_protocol_values(self):
        response = self.client.get('/api/diseases')
        self.assertEqual(response.status_code, 200)
        payload = response.get_json()

        self.assertEqual(payload['outcomes'], ['Incidence'])
        self.assertEqual(payload['default_disease'], self.registry[0]['canonical_name'])
        self.assertEqual(
            [scope['disease'] for scope in payload['diseases']],
            [record['canonical_name'] for record in self.registry],
        )
        by_name = {scope['disease']: scope for scope in payload['diseases']}
        self.assertEqual(by_name['Peripheral artery disease']['baseline_risk'], 0.20)
        self.assertEqual(
            by_name['Coronary heart disease']['baseline_risk_basis'],
            'equal_weight_male_female',
        )
        self.assertEqual(by_name['Myocardial infarction']['baseline_risk'], 0.15)
        self.assertEqual(
            by_name['Aortic stenosis']['baseline_risk_basis'],
            'supplemental_overall_lifetime_prevalence',
        )
        self.assertEqual(by_name['Aortic stenosis']['baseline_risk'], 0.0369)
        self.assertEqual(
            by_name['Non-ST elevation myocardial infarction']['ancestors'],
            [
                'Myocardial infarction',
                'Coronary heart disease',
                'Cardiovascular disease',
            ],
        )
        self.assertNotIn(
            'Atherosclerotic cardiovascular disease',
            by_name['Myocardial infarction']['ancestors'],
        )

    def test_exposure_api_covers_both_requested_vocabulary_files(self):
        synonyms = json.loads(
            (ROOT / 'data' / 'synonyms_cache.json').read_text(encoding='utf-8')
        )
        additional = json.loads(
            (ROOT / 'data' / 'additionalExposure.json').read_text(encoding='utf-8')
        )
        additional_v2 = json.loads(
            (ROOT / 'data' / 'additionalExposureV2.json').read_text(encoding='utf-8')
        )
        returned = self.client.get('/api/exposures').get_json()

        expected = {
            name.casefold()
            for name in [*synonyms, *additional, *additional_v2]
        }
        self.assertEqual({name.casefold() for name in returned}, expected)
        self.assertEqual(len(returned), 446)

    def test_aliases_resolve_but_subcategories_and_other_outcomes_are_rejected(self):
        self.assertEqual(
            app_module.get_scope_config()[app_module.get_major_scope_key('PAD')]['disease'],
            'Peripheral artery disease',
        )
        self.assertEqual(
            app_module.get_scope_config()[app_module.get_major_scope_key('heart attack')]['disease'],
            'Myocardial infarction',
        )
        self.assertEqual(
            app_module.get_scope_config()[app_module.get_major_scope_key('NSTEMI')]['disease'],
            'Non-ST elevation myocardial infarction',
        )
        self.assertEqual(
            app_module.get_scope_config()[app_module.get_major_scope_key('HFpEF')]['disease'],
            'Heart failure with preserved ejection fraction',
        )
        self.assertEqual(self.client.get('/summary?disease=PAD').status_code, 200)
        self.assertEqual(self.client.get('/summary?disease=Prostate%20cancer').status_code, 400)

        mortality = self.client.post('/analyze', json={
            'disease': 'PAD', 'exposure': 'Vitamin A', 'outcome': 'Mortality'
        })
        self.assertEqual(mortality.status_code, 400)
        self.assertIn('incidence only', mortality.get_json()['error'])
        subtype = self.client.post('/analyze', json={
            'disease': 'PAD', 'exposure': 'Vitamin A', 'outcome': 'Incidence',
            'subcategory': 'lower-extremity',
        })
        self.assertEqual(subtype.status_code, 400)
        self.assertIn('subcategories', subtype.get_json()['error'])

    def test_cached_response_uses_selected_baseline_and_na_demographics(self):
        cached = {
            'canonical_track': 'chatgpt',
            'headline': {'baseline_risk': 0.132, 'baseline_risk_percent': 13.2},
            'studies': [
                {'PMID': '1', 'Gender': None, 'Ethnicity': None},
                {'PMID': '2', 'gender': 'women', 'ethnicity': 'East Asian'},
                {'PMID': '3', 'sex': 'men and women', 'Ethnicity': '-'},
            ],
        }
        with tempfile.TemporaryDirectory() as tempdir:
            cache_path = Path(tempdir) / 'cached.json'
            cache_path.write_text(json.dumps(cached), encoding='utf-8')
            with (
                patch('app.get_cache_path', return_value=str(cache_path)),
                patch('app._load_verifications_for_update', return_value={}),
                patch('app.find_saved_study', return_value={}),
            ):
                response = self.client.post('/analyze', json={
                    'disease': 'PAD',
                    'exposure': 'Vitamin A',
                    'outcome': 'Incidence',
                })

        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertEqual(payload['disease'], 'Peripheral artery disease')
        self.assertEqual(payload['baseline_risk'], 0.07900887)
        self.assertEqual(payload['analysis_settings']['age'], 60)
        self.assertEqual(payload['analysis_settings']['years'], 10)
        self.assertIsNone(payload['headline'])  # The fixture has no poolable ratios.
        self.assertEqual(payload['studies'][0]['Gender'], 'NA')
        self.assertEqual(payload['studies'][0]['Ethnicity'], 'NA')
        self.assertEqual(payload['studies'][1]['Gender'], 'female')
        self.assertEqual(payload['studies'][1]['Ethnicity'], 'East Asian')
        self.assertEqual(payload['studies'][2]['Gender'], 'mixed')
        self.assertEqual(payload['studies'][2]['Ethnicity'], 'NA')

    def test_browser_uses_option_risk_and_never_invents_mixed_ethnicity(self):
        script = (ROOT / 'static' / 'script.js').read_text(encoding='utf-8')

        self.assertIn('option.dataset.baselineRisk', script)
        self.assertIn('option.dataset.baselineRiskPercent', script)
        self.assertIn("demographicValue(study, ['Gender', 'gender', 'Sex', 'sex'])", script)
        self.assertIn("demographicValue(study, ['Ethnicity', 'ethnicity'])", script)
        self.assertNotIn("study.Ethnicity || study.ethnicity || 'Mixed'", script)
        self.assertNotIn('return 0.132', script)

    def test_browser_keeps_all_exposures_when_only_some_have_cached_results(self):
        script = (ROOT / 'static' / 'script.js').read_text(encoding='utf-8')

        self.assertIn("fetch('/api/exposures')", script)
        self.assertNotIn('exposures = exposures.filter', script)
        self.assertNotIn('cachedExposures.some', script)


if __name__ == '__main__':
    unittest.main()
