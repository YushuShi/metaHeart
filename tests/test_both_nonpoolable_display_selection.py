import copy
import unittest
from scripts.nonpoolable_display_selection import information_profile, select_display_source
REPO = 'metaHeart'
if REPO == 'metaHeart':
    from scripts.screening_comparison import nonpoolable_status_resolution
else:
    from scripts.key_comparison_policy import nonpoolable_status_resolution


def record(**updates):
    return dict(context_id='1|Tea|Cancer', pmid='1', exposure='Tea', cancer='Cancer',
        outcome='Incidence', eligibility='INCLUDE', final_status='ELIGIBLE_NOT_POOLABLE',
        jbi={'grade':'Fair', 'answers':{'q1':'Yes'}},
        extraction={'effect_type':'RR', 'effect_size':.8, 'ci_lower':.7, 'ci_upper':.9, 'total_n':100}, **updates)

class BothNonpoolableDisplayTests(unittest.TestCase):
    def test_richer_source_retains_whole_bundle_and_own_jbi(self):
        a=record();b=record();b['extraction'].update(country='Japan', effect_size=1.5, ci_lower=1.1, ci_upper=2)
        a['jbi']['grade']='Good';a['title']='Title';b['title']='Title';b['jbi']['grade']='Moderate'
        frozen=copy.deepcopy([a,b])
        self.assertEqual(nonpoolable_status_resolution(a,b)['retained_track'],'claude_gemini')
        if REPO == 'metaThyroid':
            from scripts.recompare_current_results import combine_context
            merged,comparison,fills,resolutions=combine_context(a,b)
            self.assertFalse(comparison['pairs']);self.assertFalse(fills);self.assertFalse(resolutions)
        elif REPO == 'metaHeart':
            from scripts.screening_comparison import compare_final_packets
            packet=compare_final_packets({'results':[a]},{'results':[b]})
            self.assertFalse(packet['records'])
            merged=packet['nonpoolable_status_resolutions'][0]['record']
        else:
            from scripts.reconcile_screening_tracks import reconcile_context,app_row
            merged,entries,issues=reconcile_context(a,b)
            self.assertFalse(issues)
            row=app_row(entries[0]);self.assertFalse(row['policy_poolable']);self.assertFalse(row['scientific_pooling_eligible'])
        self.assertEqual(merged['jbi'],b['jbi'])
        for k in ('effect_size','ci_lower','ci_upper','total_n','country'):self.assertEqual(merged['extraction'][k],b['extraction'][k])
        self.assertFalse(merged['scientific_pooling_eligible'])
        self.assertEqual([a,b],frozen)

    def test_tie_ignores_grade_prose_and_duplicate_aliases(self):
        a=record();b=record();b['jbi']['grade']='Good';b['raw_response']='a'*100000
        b['extraction']['Sample Size']=100;b['extraction']['evidence']={'quote':'a'*100000}
        self.assertEqual(information_profile(a),information_profile(b))
        self.assertEqual(nonpoolable_status_resolution(a,b)['retained_track'],'chatgpt')
        self.assertEqual(select_display_source(a,b),select_display_source(a,b))

    def test_human_and_prior_exact_status_behavior_preserved(self):
        a=record();b=record();b['manual_review']={'decision':'human'}
        self.assertIsNone(nonpoolable_status_resolution(a,b))
        b=record();b['final_status']='EXCLUDE'
        self.assertEqual(nonpoolable_status_resolution(a,b)['retained_track'],'chatgpt')
        a['final_status']='INCLUDE_META'
        self.assertIsNone(nonpoolable_status_resolution(a,b))
