from copy import deepcopy
import math
from statistics import NormalDist
import pandas as pd
import pytest

from incidence_settings import DEFAULTS, normalize_settings, resolve_incidence
from population_selection import prepare_population
from pooling_inputs import prepare_interval
from meta_analysis import perform_meta_analysis
from cvd_summary import _pooled_estimate, _selected_records

DISEASE='Cardiovascular disease'


def record(tag,sex,effect,**extra):
    return {'Effect ID':tag,'Gender':sex,'Study':'Sample study','PMID':'99999883',
            'Effect Size':effect,'Lower CI':effect/1.25,'Upper CI':effect*1.25,
            'Effect Type':'RR','Quality Score':'Good','comparison_type':'Q5 vs Q1',
            **extra}


def pool(rows,target='both',**options):
    baseline=resolve_incidence(DISEASE,normalize_settings({'sex':target,**options}))
    single=perform_meta_analysis(pd.DataFrame(rows),DISEASE,'Coffee',generate_plots=False,
                                 reference_baseline=baseline)
    assert 'error' not in single,single.get('error')
    matrix=_pooled_estimate(_selected_records(rows), DISEASE, 'Coffee', baseline,
                            {'filename':'fixture','sha256':'0'*64})
    if single.get('headline') is None:
        assert matrix is None
    else:
        assert single['headline']['pooled_es']==pytest.approx(matrix['rr'])
        assert single['headline']['ci_low']==pytest.approx(matrix['ci_low'])
        assert single['headline']['ci_upp']==pytest.approx(matrix['ci_high'])
        assert single['headline']['n_studies']==matrix['n_evidence']
    return single


def test_default_window_and_mandatory_latest():
    assert (DEFAULTS['age'],DEFAULTS['years'])==(60,10)
    assert normalize_settings({'keep_latest_cohort':False})['keep_latest_cohort']


@pytest.mark.parametrize('target,expected', [('both',1.3),('female',1.1),('male',.75)])
def test_target_priority_and_original_inventory(target,expected):
    rows=[record('unknown','NA',2),record('mixed','Both sexes',1.3),record('f','Women',1.1),
          record('m','Male',.75)]
    before=deepcopy(rows)
    result=pool(rows,target)
    assert result['headline']['pooled_es']==expected
    assert len(result['studies'])==4 and result['headline']['n_studies']==1
    assert rows==before
    assert not result['cohort_selection']['population_selection']['combined']


@pytest.mark.parametrize('target,opposite', [('male','F'),('female','Male')])
def test_never_borrow_opposite_sex(target,opposite):
    row=record('op',opposite,2)
    result=pool([row],target)
    assert result['headline'] is None
    assert result['cohort_selection']['excluded_record_keys']==['op']
    assert pool([row],'both')['headline']['pooled_es']==2
    unknown=record('na','Unclear',.9)
    assert pool([row,unknown],target)['headline']['pooled_es']==.9
    assert pool([row,unknown,record('mix','mixed',1.2)],target)['headline']['pooled_es']==1.2


def test_pair_weighted_by_matching_risks_delta_ci_and_audit():
    rows=[record('m','male',1.1,baseline_incidence=.3),record('f','female',.7,baseline_incidence=.1)]
    res=pool(rows)
    h=res['headline']
    assert h['pooled_es']==1 and h['n_studies']==1
    audit=res['cohort_selection']['population_selection']['combined'][0]
    assert audit['weights']==pytest.approx([.75,.25])
    assert audit['population_shares']==[.5,.5] and audit['retained']
    assert audit['sources']==['m','f']
    assert audit['ci_lower']==pytest.approx(math.exp(-math.log(1.25)*math.hypot(.75*1.1,.25*.7)))
    assert all(r['Sample Size'] is None or pd.isna(r['Sample Size']) for r in res['studies'])


def test_matching_reference_table_and_missing_risk_fallback():
    rows=[record('m','male',2),record('f','female',1)]
    out=pool(rows)
    assert out['headline']['pooled_es']==round((2*.2896904+.19699826)/(.2896904+.19699826),2)
    out=pool(rows,baseline_source='manual',manual_risk_percent=10)
    assert out['headline']['pooled_es']==1.5
    assert out['cohort_selection']['population_selection']['combined'][0]['risks']==[None,None]


def test_incompatible_contrasts_are_not_summed():
    rows=[record('m','male',1.2),record('f','female',.7,comparison_type='per 1 SD')]
    assert pool(rows)['headline'] is None
    assert pool(rows,'female')['headline']['pooled_es']==.7


def test_wald_matching_case_no_n_and_retained_bounds():
    row=record('x','mixed',1.5,**{'P Value':.02,'Lower CI':None,'Upper CI':None,
                 'p_value_is_two_sided_wald':True,'wald_inputs_same_estimate':True})
    res=pool([row])
    assert res['headline']['n_studies']==1
    derived=res['studies'][0]
    sigma=math.log(1.5)/NormalDist().inv_cdf(.99)
    assert derived['Lower CI']==pytest.approx(1.5*math.exp(-NormalDist().inv_cdf(.975)*sigma))
    assert derived['ci_imputed'] and 'Wald' in derived['ci_method']
    pooled=_pooled_estimate(_selected_records([row]), DISEASE, 'Coffee', resolve_incidence(DISEASE,DEFAULTS),
                            {'filename':'sample','sha256':'0'*64})
    assert pooled['derived_intervals'][0]['p_value']==.02
    assert 'Wald' in pooled['derived_intervals'][0]['method']
    for fields in [{'p_value_is_two_sided_wald':False},{'p_value_targets_selected_estimate':False},
                   {'p_value_imputed':True},{'P Value':'<0.02'},{'p_value_test':'trend'},
                   {'p_value_method':'one-sided Wald'},{'Upper CI':2}]:
        assert prepare_interval({**row,**fields})['Lower CI'] is None
    assert prepare_interval({**row,'Lower CI':1.2,'Upper CI':1.7})['Upper CI']==1.7
    assert pool([{**row,'manual_review_pending':True}])['headline'] is None


def test_latest_eligible_wins_and_invalid_newer_does_not_displace():
    r=record('old','Both',2,Year=1998,**{'Cohort Name':'Rotterdam Study'})
    r2={**r,'PMID':'99999884','Effect ID':'new','Year':2015,'Effect Size':1,'Lower CI':.8,'Upper CI':1.2}
    r3={**r2,'PMID':'99999885','Effect ID':'bad','Year':2018,'Lower CI':10}
    res=pool([r,r2,r3])
    assert res['headline']['pooled_es']==1
    assert res['cohort_selection']['excluded_record_keys']==['old']


def test_extreme_and_adjustment_not_maximum_association():
    rows=[record('x','both',3,comparison_type='Q3 vs Q1',fully_adjusted=True),
          record('y','both',2,comparison_type='Q5 vs Q1',adjustment='crude'),
          record('z','both',1.05,comparison_type='Q5 vs Q1',fully_adjusted=True)]
    assert pool(rows)['headline']['pooled_es']==1.05


@pytest.mark.parametrize('conflict', [
    {'covariates': ['age', 'smoking']}, {'subgroup': 'age 70+'}
])
def test_dissimilar_adjustment_sets_and_age_strata_not_combined(conflict):
    rows = [record('m','male',1.2,covariates=['age','BMI'],subgroup='age 60–69'),
            record('f','female',.7,**{'covariates':['BMI','age'],'subgroup':'age 60–69',**conflict})]
    assert pool(rows)['headline'] is None


@pytest.mark.parametrize('gate', [{'final_status':'EXCLUDE'}, {'poolable':False},
                                  {'disease_scope_pooling_selected':False}])
def test_agree_on_independent_holds_even_when_no_n(gate):
    assert pool([record('hold','both',1.3,**gate)])['headline'] is None


def test_egger_results_agree_for_array_and_series_and_missing_totals_stay_unknown():
    rows=[record(str(i),'both',1+i/10,**{'PMID':str(99001001+i),'Upper CI':1.15+i/5})
          for i in range(4)]
    output=pool(rows)
    summary=_pooled_estimate(_selected_records(rows),DISEASE,'Coffee',resolve_incidence(DISEASE,DEFAULTS),
                             {'filename':'sample','sha256':'0'*64})
    assert summary['total_n'] is None and summary['total_cases'] is None
    assert summary['egger_p'] is not None
    assert summary['egger_p']==pytest.approx(output['headline']['eggers_p'],abs=.001)
