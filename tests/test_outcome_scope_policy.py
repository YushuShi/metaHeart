import copy
import unittest

from scripts.outcome_scope_policy import (
    EXCLUSION_CODE, OUTCOME_SCOPE_INSTRUCTIONS, excluded_outcome_for_record,
    is_excluded_outcome_label, scope_exclusion,
)


class OutcomeScopePolicyTests(unittest.TestCase):
    def test_declared_hypertension_and_bp_outcomes_are_excluded(self):
        for label in ('Hypertension', 'Incidence of hypertension', 'Incident hypertension',
                      'Essential hypertension', 'Pulmonary arterial hypertension',
                      'New-onset hypertension', 'High blood pressure',
                      'Systolic blood pressure', 'Diastolic blood-pressure change'):
            with self.subTest(label=label):
                receipt=scope_exclusion({'cancer':label, 'outcome':'Incidence'})
                self.assertEqual(receipt['code'], EXCLUSION_CODE)
                self.assertEqual(receipt['excluded_target_label'], label)

    def test_hypertension_exposure_covariate_or_population_does_not_exclude_cvd(self):
        for outcome in ('Stroke', 'Myocardial infarction', 'Cardiovascular disease',
                        'Atherosclerotic cardiovascular disease', 'Heart failure'):
            row={'cancer':outcome, 'outcome':'Incidence', 'exposure':'Hypertension',
                 'title':'Hypertension and cardiovascular disease',
                 'abstract':'Hypertension is associated with stroke.',
                 'extraction':{'population':'Adults with hypertension',
                               'adjusted_for':['hypertension'],
                               'comparison_type':'Hypertension versus no hypertension'}}
            self.assertIsNone(scope_exclusion(row))
        self.assertIsNone(scope_exclusion({'exposure':'DASH diet', 'disease':'Stroke'}))
        self.assertFalse(is_excluded_outcome_label('Stroke in patients with hypertension'))

    def test_extraction_endpoint_cannot_be_substituted_for_requested_cvd(self):
        row={'cancer':'Cardiovascular disease','extraction':{'outcome_name':'Hypertension',
             'effect_size':1.2,'ci_lower':1.1,'ci_upper':1.3}}
        original=copy.deepcopy(row)
        self.assertEqual(excluded_outcome_for_record(row),'Hypertension')
        self.assertEqual(scope_exclusion(row)['code'],'S2-DISEASE-MISMATCH')
        self.assertEqual(row,original)
        valid={**row,'extraction':{**row['extraction'],'outcome_name':'Myocardial infarction'}}
        self.assertIsNone(scope_exclusion(valid))

    def test_existing_registry_keeps_cvd_endpoints_without_hypertension(self):
        from effect_measure import load_disease_registry, resolve_disease
        names={r['canonical_name'] for r in load_disease_registry()}
        self.assertIn('Stroke',names)
        self.assertIn('Myocardial infarction',names)
        self.assertFalse(any(is_excluded_outcome_label(name) for name in names))
        with self.assertRaises(ValueError):
            resolve_disease('Hypertension')

    def test_r2_and_r3_enforce_scope_without_invalidating_saved_r1(self):
        from scripts import dual_screening as screening
        self.assertIn(OUTCOME_SCOPE_INSTRUCTIONS, screening.SECOND_INSTRUCTIONS)
        self.assertIn(OUTCOME_SCOPE_INSTRUCTIONS, screening.FULL_TEXT_INSTRUCTIONS)
        self.assertNotIn(OUTCOME_SCOPE_INSTRUCTIONS, screening.FIRST_INSTRUCTIONS)
        self.assertEqual(screening.FIRST_SCREEN_PROTOCOL_VERSION, 12)
        self.assertEqual(screening.GEMINI_FULL_TEXT_MODEL, "gemini-3.7-flash")

    def test_missing_metadata_does_not_trigger_keyword_inference(self):
        for value in (None, {}, {'title':'Hypertension'}, {'outcome':None},
                      {'extraction':{'evidence':{'outcome':{'excerpt':'hypertension'}}}}):
            self.assertIsNone(scope_exclusion(value))
        self.assertIn('S2-DISEASE-MISMATCH',OUTCOME_SCOPE_INSTRUCTIONS)
        self.assertIn('baseline',OUTCOME_SCOPE_INSTRUCTIONS)

if __name__ == '__main__':
    unittest.main()
