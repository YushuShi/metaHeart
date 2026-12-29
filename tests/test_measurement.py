"""Per-estimate measurement policy, including display on legacy saved rows."""
from copy import deepcopy
import json
from pathlib import Path
import unittest

from scripts.dietary_only_policy import apply_record, apply_row
from scripts.measurement import effective_measurement
from scripts.monthly_evidence_update import study_row


def saved_row(**fields):
    return {
        'PMID': '12345', 'Study': 'Dairy study', 'Direct Exposure': 'Dairy',
        'Quality Score': 'Good', 'Effect Type': 'HR', 'Effect Size': 1.3,
        'Lower CI': 1.05, 'Upper CI': 1.7, 'Sample Size': 1700,
        'exposure_measurement_type': 'dietary_intake',
        'exposure_measurement_overridden': True,
        'exposure_measurement_policy': {'id': 'dietary-only-exposures-2026-09-05'},
        'exposure_measurement_type_original': 'human_biospecimen',
        'exposure_measurement_original_fields': {
            'exposure_measurement_type': 'human_biospecimen'},
        **fields,
    }


class MeasurementTests(unittest.TestCase):
    def test_legacy_override_recovers_actual_measurement(self):
        source = saved_row(**{'Exposure Measurement': 'Dietary intake only'})
        before = deepcopy(source)
        row = apply_row(source, 'Dairy')
        self.assertEqual(source, before)
        self.assertEqual(row['exposure_measurement_type'], 'human_biospecimen')
        self.assertEqual(row['Exposure Measurement'], 'Human biospecimen')
        self.assertFalse(row['exposure_measurement_overridden'])
        self.assertEqual(row['exposure_measurement_original_fields'],
                         source['exposure_measurement_original_fields'])
        self.assertEqual(row, apply_row(row, 'Tea'))

    def test_a_parent_is_never_enough(self):
        self.assertEqual(effective_measurement({'Displayed Exposure': 'Tea'}), 'NA')
        unknown = saved_row(exposure_measurement_original_fields={},
                            exposure_measurement_type_original=None)
        self.assertEqual(effective_measurement(unknown), 'NA')

    def test_measurements_remain_estimate_specific(self):
        common = {'exposure': 'Dairy', 'exposure_measurement_type': 'dietary_intake',
                  'exposure_measurement_supporting_text':
                      'Both an FFQ and an adipose tissue biopsy were collected.'}
        parent = {'exposure': 'Tea', 'extraction': {
            **common, 'comparison_type': 'Highest vs lowest fifth of adipose 15:0'},
            'additional_records': [
                {**common, 'comparison_type': 'Highest versus lowest dairy intake by FFQ',
                 'exposure_measurement_type': 'human_biospecimen'},
            ], 'raw_response': {'exposure_measurement_type': 'unclear'}}
        classified = apply_record(parent)
        self.assertEqual(classified['extraction']['exposure_measurement_type'], 'human_biospecimen')
        self.assertEqual(classified['additional_records'][0]['exposure_measurement_type'], 'dietary_intake')
        self.assertEqual(classified['raw_response'], parent['raw_response'])

    def test_only_the_selected_exposure_defines_measurement(self):
        records = [
            ('High vs low serum vitamin D', 'Supplement use also recorded.', 'human_biospecimen'),
            ('Supplement use vs none', 'Serum concentrations were used for compliance.', 'dietary_intake'),
            ('High vs low dietary calcium adjusted for plasma vitamin D', '', 'dietary_intake'),
            ('Yes vs no', 'Intake estimated using 24-hour urine collection.', 'human_biospecimen'),
            ('Higher vs lower', 'Randomized to intravenous magnesium infusion.', 'unclear'),
        ]
        for contrast, method, expected in records:
            with self.subTest(contrast=contrast, method=method):
                row = {'comparison_type': contrast,
                       'evidence': {'exposure_measurement': {'excerpt': method}}}
                self.assertEqual(effective_measurement(row), expected)

    def test_route_and_measurement_outweigh_legacy_subtype(self):
        row = {'exposure_subtype': 'supplement', 'exposure_measurement_type': 'unclear'}
        self.assertEqual(effective_measurement(row), 'dietary_intake')
        self.assertEqual(effective_measurement({**row, 'Reference': 'Intravenous magnesium infusion'}),
                         'unclear')
        self.assertEqual(effective_measurement({**row, 'comparison_type': 'Q4 vs Q1 serum magnesium'}),
                         'human_biospecimen')
        self.assertEqual(effective_measurement({'exposure_subtype': 'human_biomarker',
                                               'exposure_measurement_supporting_text': 'Calcium by CT scan'}),
                         'unclear')

    def test_method_specific_exclusions_and_calibration(self):
        for row in [
            {'exposure_subtype': 'human_biomarker', 'exposure_measurement_type': 'human_biospecimen',
             'comparison_type': 'Myocardial iron T2* categories'},
            {'exposure_subtype': 'human_biomarker', 'Reference': 'Coronary artery calcium and CVD'},
            {'exposure_subtype': 'supplement', 'exposure_measurement_type': 'unclear',
             'Reference': 'Magnesium after cardiac surgery'},
            {'exposure_subtype': 'mixed_or_unclear', 'exposure_measurement_type': 'unclear',
             'exposure_measurement_supporting_text': 'Magnesium concentration by plasma mass spectrometry',
             'extraction_supporting_text': {'exposure_definition': 'Environmental levels of trace elements'}},
        ]:
            with self.subTest(row=row):
                self.assertEqual(effective_measurement(row), 'unclear')
        metabolite = {'exposure_measurement_type': 'human_biospecimen',
                      'exposure_subtype': 'human_biomarker',
                      'exposure_measurement_supporting_text': 'Nuclear magnetic resonance metabolomics'}
        self.assertEqual(effective_measurement(metabolite), 'human_biospecimen')
        for method in ('Self-reported intake calibrated using urinary biomarkers.',
                       'Biomarker-calibrated meat intakes',
                       'FFQ intake, checked against serum concentrations.'):
            row = {'exposure_measurement_type': 'dietary_intake',
                   'exposure_measurement_supporting_text': method}
            self.assertEqual(effective_measurement(row), 'dietary_intake')

    def test_food_drink_supplement_and_total_share_one_code(self):
        for label in ('food intake', 'beverage', 'supplement', 'total_intake'):
            with self.subTest(label=label):
                source = {'exposure_measurement_type': label}
                row = apply_row(source)
                self.assertEqual(row['exposure_measurement_type'], 'dietary_intake')
                self.assertEqual(row['exposure_measurement_type_original'], label)
                self.assertEqual(row['exposure_measurement_policy']['label'],
                                 'Dietary intake or supplement')

    def test_new_article_exports_measured_biomarker(self):
        item = {'exposure': 'Dairy', 'cancer': 'Coronary heart disease', 'pmid': '77',
                'extraction': {'exposure_measurement_type': 'dietary_intake',
                               'evidence': {'exposure_measurement':
                                            {'excerpt': 'Plasma phospholipids measured at baseline.'}}}}
        before = deepcopy(item)
        self.assertEqual(study_row(item)['exposure_measurement_type'], 'human_biospecimen')
        self.assertEqual(item, before)

    def test_summary_filters_use_measurement_from_the_source(self):
        import cvd_summary
        import sample_size_summary
        from scripts.build_summary_plots import selected_summary_rows
        legacy = saved_row()
        supplement = {**saved_row(), 'PMID': '45678',
                      'exposure_measurement_overridden': False,
                      'exposure_measurement_policy': {},
                      'exposure_measurement_type': 'supplement'}
        rows = [legacy, supplement]
        before = deepcopy(rows)
        summaries = [
            cvd_summary._selected_records(rows, dietary=True),
            sample_size_summary._frame(rows, True).to_dict('records'),
            selected_summary_rows({'studies': rows}, True).to_dict('records'),
        ]
        for summary in summaries:
            self.assertEqual([r['PMID'] for r in summary], ['45678'])
        self.assertEqual(rows, before)

    def test_group_label_on_all_website_surfaces(self):
        root = Path(__file__).resolve().parents[1]
        label = 'Dietary intake or supplement'
        for f in ('templates/index.html', 'templates/about.html', 'templates/summary.html',
                  'templates/summary_across_cvds.html', 'static/script.js',
                  'static/sample-size-summary.js', 'static/cvd-summary.js'):
            with self.subTest(f=f):
                self.assertIn(label, (root/f).read_text())
        self.assertEqual(set(json.loads((root/'static/i18n-translations.json').read_text())[label]),
                         {'zh-CN', 'zh-TW', 'nl', 'ko'})
