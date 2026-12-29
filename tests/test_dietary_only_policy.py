import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import app as web
import meta_analysis
from scripts.dietary_only_policy import apply_row, apply_record, is_dietary_only_exposure, prompt_note, config
from scripts import subexposure_views as views
from scripts import monthly_evidence_update as monthly

ROOT=Path(__file__).resolve().parents[1]

class DietaryOnlyTests(unittest.TestCase):
    def row(self):
        return {'PMID':'1','Study':'Saved study','Direct Exposure':'Dairy','Quality Score':'Fair',
                'Effect Type':'RR','Effect Size':0.8,'Lower CI':0.6,'Upper CI':1.1,
                'Sample Size':1000,'Cases':None,'exposure_measurement_type':'human_biospecimen'}

    def test_approved_groups_and_isolated_constituent_boundary(self):
        self.assertEqual(len(config()['exposures']),239)
        for name in ['Dairy','Eggs','DASH diet','Ginger','Grape seed extract','Mushrooms','Tomato','Peppermint oil']:
            self.assertTrue(is_dietary_only_exposure(name),name)
        for name in ['Quercetin','Curcumin','Cannabidiol','Vitamin D','Fish oil','Alcohol']:
            self.assertFalse(is_dietary_only_exposure(name),name)

    def test_article_method_is_copying_idempotent_and_retains_source_and_fair(self):
        source=self.row();before=copy.deepcopy(source)
        changed=apply_row(source,'Dairy')
        self.assertEqual(source,before)
        self.assertEqual(changed['exposure_measurement_type'],'human_biospecimen')
        self.assertEqual(changed['exposure_measurement_type_original'],'human_biospecimen')
        for field in ['Quality Score','Sample Size','Cases','Effect Size','Lower CI','Upper CI']:
            self.assertEqual(changed[field],source[field])
        self.assertEqual(apply_row(changed,'Dairy'),changed)

    def test_nullable_dataframe_audit_column_does_not_lose_original(self):
        for missing in [None,float('nan')]:
            source=self.row();source['exposure_measurement_original_fields']=missing
            result=apply_row(source,'Dairy')
            self.assertEqual(result['exposure_measurement_type_original'],'human_biospecimen')

    def test_effective_nested_records_do_not_rewrite_raw_response(self):
        source={'exposure':'Tea','final_status':'EXCLUDE','extraction':{'exposure_measurement_type':'human_biospecimen'},
                'additional_extractions':[{'exposure_measurement_type':'NA'}],
                'raw_response':{'exposure_measurement_type':'human_biospecimen'}}
        result=apply_record(source)
        self.assertEqual(result['extraction']['exposure_measurement_type'],'human_biospecimen')
        self.assertEqual(result['additional_extractions'][0]['exposure_measurement_type'],'NA')
        self.assertEqual(result['raw_response'],source['raw_response'])
        self.assertEqual(result['final_status'],'EXCLUDE')

    def test_parent_and_child_preserve_article_method(self):
        source=self.row();source['Direct Exposure']='Quercetin'
        data={'Quercetin':[source]};hierarchy={'Quercetin':['Tea']}
        parent=views.projection(data,'Tea',hierarchy,True)[0]
        child=views.projection(data,'Quercetin',hierarchy,False)[0]
        self.assertEqual(parent['exposure_measurement_type'],'human_biospecimen')
        self.assertEqual(parent['exposure_measurement_type_original'],'human_biospecimen')
        self.assertEqual(child['exposure_measurement_type'],'human_biospecimen')
        self.assertFalse(parent['subexposure_pooling_selected'])

    def test_future_study_rows_apply_rule_without_mutating_extraction(self):
        item={'exposure':'Dairy','cancer':web.DEFAULT_DISEASE,'pmid':'1','jbi':{'grade':'Fair'},
              'extraction':{'effect_type':'RR','effect_size':.8,'ci_lower':.6,'ci_upper':1.1,
                            'total_n':1000,'exposure_measurement_type':'human_biospecimen'}}
        before=copy.deepcopy(item)
        row=monthly.study_row(item)
        self.assertEqual(row['exposure_measurement_type'],'human_biospecimen')
        self.assertEqual(row['exposure_measurement_type_original'],'human_biospecimen')
        self.assertEqual(item,before)
        self.assertIn('Dietary intake or supplement',prompt_note('Dairy'))
        self.assertEqual(prompt_note('Quercetin'),prompt_note('Dairy'))

    def test_adjustment_preference_preserves_original_measurement_strata(self):
        from scripts.relaxed_poolability import prefer_adjusted
        common={'effect_type':'RR','pmid':'1','exposure':'Tea','effect_size':.8}
        records=[apply_row({**common,'exposure_measurement_type':'human_biospecimen','effect_is_adjusted':True},'Tea'),
                 apply_row({**common,'exposure_measurement_type':'dietary_intake','effect_is_adjusted':False},'Tea')]
        self.assertEqual(len(prefer_adjusted(records)),2)

    def test_project_classification_does_not_remove_source_subtype_guard(self):
        from scripts.dual_screening import apply_whole_food_subtype_disposition
        source={'exposure':'Tomato','final_status':'INCLUDE_META',
                'extraction':{'exposure_subtype':'whole_food','comparison_type':'High vs low tomato',
                              'exposure_measurement_type':'human_biospecimen'}}
        before=apply_whole_food_subtype_disposition(source)
        after=apply_whole_food_subtype_disposition(apply_record(source))
        self.assertEqual(before['final_status'],'ELIGIBLE_SUBTYPE_REVIEW')
        self.assertEqual(after['final_status'],before['final_status'])
        self.assertEqual(after['subtype_review_reasons'],before['subtype_review_reasons'])

    def test_api_returns_policy_metadata_in_both_modes(self):
        web.app.config['TESTING']=True
        client=web.app.test_client();disease=web.DEFAULT_DISEASE
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)/'Cached_results';source=root/'dairy'/f'{views.key(disease)}_incidence_true_core.json'
            source.parent.mkdir(parents=True)
            source.write_text(json.dumps({'exposure':'Dairy','cancer':disease,'studies':[self.row()]}))
            before=source.read_bytes()
            with patch.object(web,'CACHE_DIR',str(root)),patch.object(views,'hierarchy_for',return_value={}),patch.object(web,'_load_verifications_for_update',return_value={}):
                for mode in ['yes','no']:
                    response=client.post('/analyze',json={'disease':disease,'exposure':'Dairy','exclude_meta':True,'include_subexposures':mode})
                    self.assertEqual(response.status_code,200,response.get_json())
                    row=response.get_json()['studies'][0]
                    self.assertEqual(row['exposure_measurement_type'],'human_biospecimen')
                    self.assertEqual(row['exposure_measurement_type_original'],'human_biospecimen')
                    self.assertEqual(row['Quality Score'],'Fair')
            self.assertEqual(source.read_bytes(),before)

if __name__=='__main__':unittest.main()
