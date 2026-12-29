import csv
import io
import json
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import pandas as pd

import app as app_module
from meta_analysis import (
    add_estimated_cases_to_row,
    normalize_study_imputation_fields,
    perform_meta_analysis,
)


ROOT = Path(__file__).resolve().parents[1]


class StudyImputationMetadataTests(unittest.TestCase):
    def test_missing_cases_use_direct_disease_and_preserve_risk_provenance(self):
        row = add_estimated_cases_to_row({
            'Sample Size': '1,000.0', 'Cases': None,
            'Direct Disease': 'Myocardial infarction', 'Gender': 'female',
        }, 'Cardiovascular disease')

        self.assertIsNone(row['Cases'])
        self.assertEqual(row['Sample Size'], 1000)
        self.assertEqual(row['Estimated Cases'], 116)
        self.assertTrue(row['Cases Estimated'])
        self.assertTrue(row['cases_estimated'])
        self.assertEqual(row['Case Estimation'], row['case_estimation'])
        self.assertEqual(row['case_estimation']['basis'], 'reported_female')
        self.assertEqual(row['case_estimation']['disease'], 'Myocardial infarction')
        self.assertEqual(row['case_estimation']['total_n'], 1000)
        self.assertAlmostEqual(row['case_estimation']['risk'], 0.116)
        self.assertIn('http', row['case_estimation']['source'])

    def test_exact_counts_including_zero_are_not_relabelled_estimates(self):
        for reported, expected in [('120.0', 120), ('0', 0), (120, 120)]:
            with self.subTest(reported=reported):
                row = add_estimated_cases_to_row({
                    'Sample Size': 1000, 'Cases': reported,
                    'Estimated Cases': 249, 'Cases Estimated': True,
                }, 'Stroke')
                self.assertEqual(row['Cases'], expected)
                self.assertIsNone(row['Estimated Cases'])
                self.assertFalse(row['Cases Estimated'])
                self.assertIsNone(row['Case Estimation'])

    def test_invalid_or_missing_total_n_cannot_generate_case_estimates(self):
        for total_n in [None, '', 'NA', -1, 0, 1.5, float('inf'), True]:
            with self.subTest(total_n=total_n):
                row = add_estimated_cases_to_row({'Sample Size': total_n}, 'Stroke')
                self.assertIsNone(row['Estimated Cases'])
                self.assertFalse(row['Cases Estimated'])

    def test_case_estimates_remain_stable_when_metadata_is_normalized_again(self):
        row = add_estimated_cases_to_row({'Sample Size': 500}, 'Stroke')
        self.assertEqual(row['Estimated Cases'], 124)
        self.assertEqual(add_estimated_cases_to_row(dict(row), 'Stroke'), row)

    def test_unknown_disease_has_no_invented_risk(self):
        row = add_estimated_cases_to_row({'Sample Size': 1000}, 'unknown endpoint')
        self.assertIsNone(row['Estimated Cases'])
        self.assertIsNone(row['Case Estimation'])

    def test_protocol_override_and_supplemental_risk_sources_are_explicit(self):
        pad = add_estimated_cases_to_row({'Sample Size': 1000}, 'PAD')
        self.assertEqual(pad['Estimated Cases'], 200)
        self.assertEqual(pad['Case Estimation']['basis'], 'protocol_pad_override')
        self.assertIn('protocol', pad['Case Estimation']['source'])
        aortic = add_estimated_cases_to_row({'Sample Size': 1000}, 'Aortic stenosis')
        self.assertEqual(aortic['Estimated Cases'], 37)
        self.assertIn('PMC9068234', aortic['Case Estimation']['source'])

    def test_direction_provenance_uses_saved_flags_without_inference(self):
        row = normalize_study_imputation_fields({
            'comparison_type': 'high vs low', 'Effect Direction Imputed': True,
            'Effect Direction Imputation Reason': 'Direction was not explicit.',
            'effect_direction_imputed': '-', 'effect_direction_imputation_reason': '-',
        })
        self.assertTrue(row['effect_direction_imputed'])
        self.assertEqual(row['effect_direction_imputation_reason'], 'Direction was not explicit.')
        explicit = normalize_study_imputation_fields({'comparison_type': 'low vs high'})
        self.assertFalse(explicit['Effect Direction Imputed'])
        self.assertEqual(explicit['comparison_type'], 'low vs high')

    def test_pooling_response_retains_estimates_and_direction_markers(self):
        frame = pd.DataFrame([{
            'PMID': str(index), 'Study': f'Study {index}', 'Effect Type': 'RR',
            'Effect Size': effect, 'Lower CI': effect / 1.2, 'Upper CI': effect * 1.2,
            'Sample Size': 1000, 'Cases': None, 'Quality Score': 'Good',
            'comparison_type': 'high vs low', 'effect_direction_imputed': True,
            'effect_direction_imputation_reason': 'Direction was not explicit.',
        } for index, effect in enumerate([1.2, 1.3, 1.4])])
        result = perform_meta_analysis(frame, 'Stroke', 'Coffee', generate_plots=False)
        self.assertNotIn('error', result)
        for study in result['studies']:
            self.assertIsNone(study['Cases'])
            self.assertEqual(study['Estimated Cases'], 23)
            self.assertTrue(study['Effect Direction Imputed'])
            self.assertEqual(study['Case Estimation']['age'], 60)
            self.assertEqual(study['Case Estimation']['years'], 10)

    def test_cached_api_reconstructs_case_estimates_and_exposes_direction_flag(self):
        cached = {'canonical_track': 'chatgpt', 'studies': [{
            'PMID': '123', 'Sample Size': 1000, 'Cases': None,
            'Gender': 'female', 'Direct Disease': 'Myocardial infarction',
            'JBI': {'question': 'yes'}, 'Quality Score': 'Good',
            'effect_direction_imputed': True,
            'effect_direction_imputation_reason': 'Unspecified comparison.',
        }]}
        with tempfile.TemporaryDirectory() as tempdir:
            cache_path = Path(tempdir) / 'cache.json'
            cache_path.write_text(json.dumps(cached))
            with patch.object(app_module, 'get_cache_path', return_value=str(cache_path)), \
                    patch.object(app_module, '_load_verifications_for_update', return_value={}):
                response = app_module.app.test_client().post('/analyze', json={
                    'disease': 'Cardiovascular disease', 'exposure': 'Coffee',
                })
        self.assertEqual(response.status_code, 200)
        study = response.get_json()['studies'][0]
        self.assertEqual(study['Estimated Cases'], 243)
        self.assertAlmostEqual(study['Case Estimation']['risk'], .24308319)
        self.assertTrue(study['Cases Estimated'])
        self.assertTrue(study['Effect Direction Imputed'])
        self.assertEqual(study['exposure_measurement_type'], 'NA')

    @unittest.skipUnless(shutil.which('node'), 'Node.js is required to exercise CSV export')
    def test_browser_markers_editing_and_csv_preserve_imputation_metadata(self):
        source = (ROOT / 'static' / 'script.js').read_text()
        functions = []
        for name in [
            'firstStudyValue', 'demographicValue', 'studyIdentifier', 'csvCell',
            'escapeStudyHtml', 'studyFlag', 'caseEstimationBadge',
            'directionImputationBadge', 'studyCount', 'selectedCaseBaseline', 'refreshEstimatedCaseMetadata',
            'exportStudiesToCsv',
        ]:
            match = re.search(r'    function ' + name + r'\([^\n]*\) \{.*?\n    \}', source, re.S)
            self.assertIsNotNone(match, name)
            functions.append(match.group(0))
        script = '\n'.join(functions) + r'''
const uiText = (value, variables = {}) => value.replace(/\{(\w+)\}/g, (_, key) => variables[key] ?? '');
const elements = {filterMinCases: {value: 0}};
const window = {metaIncludeSubexposures: () => true, AnalysisSettings: {
    get: () => ({sex: 'female', age: 60, years: 10, baseline_source: 'csv'}),
    baseline: () => ({p0: .19699826, risk_percent: 19.699826, source_disease: 'Cardiovascular diseases',
        disease: 'Cardiovascular disease', source: 'csv'})
}};
window.CaseCounts = require('./static/case-counts.js');
const selectedDiseaseValue = () => 'Cardiovascular disease';
const selectedExposureValue = () => 'Coffee';
const studyBaselineRisk = study => Number(study['Baseline Risk']);
const currentStudies = [{
    'PMID': '123', 'Study': 'Smith et al.', 'Sample Size': 500,
    'Cases': null, 'Baseline Risk': 0.249, 'Baseline Risk Basis': 'reported_overall',
    'Baseline Risk Source': 'https://example.org/risk', 'Direct Disease': 'Stroke',
    'P Value': 0.04, 'effect_direction_imputed': true,
    'effect_direction_imputation_reason': 'Unknown "direction" <script>',
}];
let captured;
const document = {
    querySelector: () => ({checked: true}),
    createElement: () => ({style: {}, click() {}, remove() {}}),
    body: {appendChild() {}}
};
const URL = {createObjectURL: value => {captured = value; return 'blob:test';}, revokeObjectURL() {}};
const setTimeout = () => {};
refreshEstimatedCaseMetadata(currentStudies[0]);
const first = JSON.parse(JSON.stringify(currentStudies[0]));
const caseBadge = caseEstimationBadge(first);
const directionBadge = directionImputationBadge(first);
currentStudies[0].Cases = '100.0';
refreshEstimatedCaseMetadata(currentStudies[0]);
const exact = JSON.parse(JSON.stringify(currentStudies[0]));
currentStudies[0].Cases = null;
currentStudies[0]['Sample Size'] = 1000;
exportStudiesToCsv();
captured.text().then(csv => process.stdout.write(JSON.stringify({first, exact, caseBadge, directionBadge, csv})));
'''
        completed = subprocess.run(['node', '-e', script], cwd=ROOT, text=True, capture_output=True)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        result = json.loads(completed.stdout)
        self.assertEqual(result['first']['Estimated Cases'], 98)
        self.assertIn('Cases estimated', result['caseBadge'])
        self.assertIn('Direction imputed', result['directionBadge'])
        self.assertNotIn('<script>', result['directionBadge'])
        self.assertIn('&lt;script&gt;', result['directionBadge'])
        self.assertEqual(result['exact']['Cases'], '100.0')
        self.assertFalse(result['exact']['Cases Estimated'])
        self.assertIsNone(result['exact']['Estimated Cases'])
        exported = list(csv.DictReader(io.StringIO(result['csv'].lstrip('\ufeff'))))[0]
        self.assertEqual(exported['PMID'], '123')
        self.assertEqual(exported['P Value'], '0.04')
        self.assertEqual(exported['Cases'], '')
        self.assertEqual(exported['Estimated Cases'], '197')
        self.assertEqual(exported['Cases Estimated'], 'true')
        self.assertEqual(exported['Effect Direction Imputed'], 'true')
        self.assertEqual(json.loads(exported['Case Estimation'])['total_n'], 1000)
        self.assertAlmostEqual(json.loads(exported['Case Estimation'])['risk'], .19699826)


if __name__ == '__main__':
    unittest.main()
