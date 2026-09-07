import copy,importlib.util,math,sys,unittest
from pathlib import Path
from scripts import dual_screening as ds
from scripts.relaxed_poolability import complete
from tests.test_dual_screening import extraction

class CurrentPolicyTests(unittest.TestCase):
 def test_ci_only_and_adjusted_alias(self):
  r=extraction();r.update(effect_type='aHR',effect_size=None,p_value=None,ci_lower=.6,ci_upper=1.5,ci_confidence_level=None,cases=None,exposure_measurement_type=None)
  r['evidence']['confidence_interval']=None;r['evidence']['p_value']=None
  e=ds._normalise_extraction(r)
  self.assertAlmostEqual(e['effect_size'],math.sqrt(.9))
  self.assertTrue(e['effect_is_adjusted']);self.assertTrue(e['ci_level_assumed'])
  self.assertTrue(ds.is_poolable(e,{'grade':'Moderate'}))
 def test_log_ci_midpoint(self):
  r={'effect_type':'aOR','ci_lower':math.log(.7),'ci_upper':math.log(1.4),'ci_scale':'log','total_n':200}
  ds.add_wald_derivations(r);self.assertAlmostEqual(r['effect_size'],math.sqrt(.98))
  self.assertTrue(ds.is_poolable(r,{'grade':'Good'}))
 def test_exact_p_without_explicit_wald_assertion(self):
  r={'effect_type':'RR','effect_size':2,'p_value':.02,'total_n':200}
  self.assertTrue(ds.is_poolable(r,{'grade':'Good'}))
  self.assertTrue(r['ci_imputed'])
 def test_first_stage_digest_is_unchanged(self):
  p=Path(__file__).resolve().parents[1]/'data/quantitative_policy_2026-09-05/original_code/scripts/dual_screening.py'
  spec=importlib.util.spec_from_file_location('heart_policy_prior',p);old=importlib.util.module_from_spec(spec);sys.modules[spec.name]=old;spec.loader.exec_module(old)
  self.assertEqual(ds.FIRST_SCREEN_PROTOCOL_VERSION,old.FIRST_SCREEN_PROTOCOL_VERSION)
  payload={'articles':[{'pmid':'123','title':'Coffee and incidence'}]}
  self.assertEqual(ds.screening_input_digest('first',ds.CHATGPT_FIRST_MODEL,payload),old.screening_input_digest('first',old.CHATGPT_FIRST_MODEL,payload))
  self.assertNotEqual(ds.screening_input_digest('second',ds.CHATGPT_SECOND_MODEL,payload),old.screening_input_digest('second',old.CHATGPT_SECOND_MODEL,payload))

 def test_explicit_inverse_numeric_dose_is_not_overwritten(self):
  r={'comparison_type':'0 g/day versus 30 g/day','needs_inversion':True,'evidence':{'comparison':{'excerpt':'We compared participants consuming 0 g/day versus 30 g/day.'}}}
  ds.impute_effect_direction(r)
  self.assertEqual(r['comparison_type'],'0 g/day versus 30 g/day')
  self.assertTrue(r['needs_inversion']);self.assertFalse(r['effect_direction_imputed'])
