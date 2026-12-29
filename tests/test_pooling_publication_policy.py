"""Regression tests for the calculation-only cohort and estimate selection."""
from copy import deepcopy
import json

import pandas as pd
import pytest

from cohort_identity import estimate_rank, population_key, select_latest_cohort_records
from cohort_pooling import annotate_selection, select_pooling_frame
from scripts.subexposure_policy import eligible_for_selection, project_rows, restore_projection_candidates
from scripts.subexposure_views import pooling_candidate


def study(pmid, cohort='Study A', year=2024, **extra):
    return {'PMID': str(pmid), 'Cohort Name': cohort, 'Year': year,
            'Effect ID': f'id-{pmid}', 'Effect Size': 1.09, 'Lower CI': .99,
            'Upper CI': 1.26, 'Effect Type': 'RR', 'Quality Score': 'Good',
            'Primary Estimate': True, **extra}


def selected(rows, repo_root):
    return select_latest_cohort_records(rows, group_fields=[], repo_root=repo_root, enabled=False)


def test_current_pool_uses_most_recent_before_ranking_and_preserves_disjoint_cohorts(tmp_path):
    old = study(1, 'NHS II', 2011, comparison_type='Highest versus lowest', fully_adjusted=True)
    new = study(2, 'Nurses’ Health Study II', 2018, comparison_type='Per SD')
    third = study(3, 'NHS III', 2001)
    unrelated = study(4, '', 2023)
    other = study(5, '', 2023)
    rows = [old, new, third, unrelated, other]
    original = deepcopy(rows)
    retained, audit = selected(rows, tmp_path)
    assert retained == [new, third, unrelated, other]
    assert rows == original
    assert audit['enabled']
    assert audit['excluded'][0]['selection_method'] == 'later_publication'
    assert audit['excluded'][0]['retained_pmid'] == '2'


def test_date_ties_and_missing_dates_do_not_duplicate_the_cohort(tmp_path):
    a = study(1, year=None)
    b = study(2, year=2021)
    c = study(3, year='2021-11-03', comparison_type='Q5 versus Q1')
    d = study(4, year='2021-11-03', comparison_type='Per SD')
    for rows in [[a, b, c, d], [d, c, b, a]]:
        retained, audit = selected(rows, tmp_path)
        assert retained == [c]
        assert audit['unknown_date_rows'] == 1
        assert audit['date_tiebreaks'] == 3
    assert len(selected([d, c], tmp_path)[0]) == 1


def test_whole_coefficient_excluded_before_unrelated_older_publication_is_considered(tmp_path):
    rows = [study(1, 'HPFS', 2008), study(2, 'NHS II; HPFS', 2009), study(3, 'NHS II', 2010)]
    retained, audit = selected(rows, tmp_path)
    assert retained == [rows[0], rows[2]]
    assert audit['excluded'][0]['overlapping_cohort_ids'] == ['nhs 2']


def test_extreme_then_most_fully_adjusted_never_largest_ratio_or_n(tmp_path):
    a = study(1, comparison_type='Quintile 4 vs quintile 1', fully_adjusted=True,
              **{'Effect ID': 'a', 'Effect Size': 2.45, 'Upper CI': 3.2, 'Sample Size': 8000})
    b = study(1, comparison_type='Q5 versus Q1', Model='Crude',
              **{'Effect ID': 'b', 'Effect Size': 2.05, 'Upper CI': 3.0, 'Sample Size': 5000})
    c = study(1, comparison_type='Q5 vs Q1', Model='Fully adjusted',
              **{'Effect ID': 'c', 'Effect Size': 1.03, 'Sample Size': None})
    d = study(1, comparison_type='Continuous', Model='Fully adjusted',
              **{'Effect ID': 'd', 'Sample Size': 7500})
    assert estimate_rank(c) < estimate_rank(b) < estimate_rank(a)
    assert selected([d, a, b, c], tmp_path)[0] == [c]
    assert selected([c, b, a, d], tmp_path)[0] == [c]
    assert estimate_rank(c) == estimate_rank({**c, 'Effect Size': .9, 'P Value': .0001, 'Sample Size': 5})
    # A sex-specific eligible row precedes a pooled-sex fallback.
    assert selected([{**c, '_sex_priority': 1}, {**d, '_sex_priority': 0}], tmp_path)[0][0]['Effect ID'] == 'd'


def test_unrelated_samples_and_registry_specific_cohort_membership(tmp_path):
    (tmp_path/'data').mkdir()
    (tmp_path/'data'/'cohort_registry.json').write_text(json.dumps({'records':{
        '1':{'cohort_names':['NHS II', 'HPFS'], 'publication_date':'2019-04-01',
             'row_cohort_names':{'a':['NHS II'], 'b':['HPFS']}}}}))
    a = study(1, '', **{'Effect ID':'a'})
    b = study(1, '', **{'Effect ID':'b'})
    c = study(2, 'HPFS', 2020)
    assert population_key(a, tmp_path) != population_key(b, tmp_path)
    assert selected([a, b, c], tmp_path)[0] == [a, c]
    first = study(1, independent_population_id='first')
    second = study(1, independent_population_id='second')
    assert selected([first, second], tmp_path)[0] == [first, second]
    assert len(selected([study(1), second], tmp_path)[0]) == 1
    assert len(selected([study('', ''), study('', '')], tmp_path)[0]) == 2


def test_calculation_audit_returns_both_synthesized_source_keys():
    old = study('1212121212', year=2010, _sex_source_keys=['m1', 'f1'])
    new = study('1313131313', year=2018, _sex_source_keys=['m2', 'f2'])
    selected_frame, audit = select_pooling_frame(pd.DataFrame([old, new]))
    assert list(selected_frame['PMID']) == ['1313131313']
    displayed = annotate_selection([{'Effect ID': k} for k in ['m1','f1','m2','f2']], audit)
    assert [r['cohort_latest_excluded'] for r in displayed] == [True,True,False,False]
    assert all(r['cohort_selection_evaluated'] for r in displayed)
    assert [item['retained'] for item in audit['sex_syntheses']] == [False,True]


@pytest.mark.parametrize('n', [None, '', 'NA', 'not reported', float('nan')])
def test_projection_allows_missing_n_without_releasing_manual_decisions(n):
    row = study(1, **{'Sample Size':n})
    assert eligible_for_selection(row)
    assert pooling_candidate(row)
    legacy = {**row, 'subexposure_projection_id':'generated', 'subexposure_pooling_selected':False}
    assert restore_projection_candidates([legacy])[0]['subexposure_pooling_selected']
    for fields in [{'manual_review_pending':True}, {'Primary Estimate':False}, {'display_only':True},
                   {'manual_poolable':False}, {'pool_in_parent_meta_analysis':False},
                   {'pool_in_disease_parent_meta_analysis':False}, {'subexposure_pooling_reason':'Clinical hold'},
                   {'final_status':'ELIGIBLE_NOT_POOLABLE'}, {'Quality Score':'Fair'}]:
        assert not restore_projection_candidates([{**legacy, **fields}])[0]['subexposure_pooling_selected']
    assert not legacy['subexposure_pooling_selected']


def test_projection_eligibility_then_reopen_earlier_overlap_for_request():
    base = study('1200000001', **{'Sample Size':300, 'Direct Exposure':'Food', 'Effect ID':'a'},
                 comparison_type='per 1-SD', effect_is_adjusted=True)
    preferred = {**base, 'Effect ID':'b', 'Sample Size':None,
                 'comparison_type':'highest quintile versus lowest quintile'}
    result = project_rows({'Food':[base, preferred]},'Food',{})
    assert [r['subexposure_pooling_selected'] for r in result] == [False, True]
    assert all(r['subexposure_pooling_selected'] for r in restore_projection_candidates(result))
    assert not result[0]['subexposure_pooling_selected']


@pytest.mark.parametrize('full,abbreviation',[
    ('Atherosclerosis Risk in Communities Study', 'ARIC'),
    ('Framingham Heart Study (FHS)', 'FHS'),
    ('Kuopio Ischaemic Heart Disease Risk Factor Study', 'KIHD'),
    ('Diet, Cancer and Health Cohort Study', 'Danish Diet Cancer and Health Study'),
    ('Reasons for Geographic and Racial Differences in Stroke', 'REGARDS'),
])
def test_alias_spellings_keep_one_report(full, abbreviation, tmp_path):
    a, b = study(1, full, 2015), study(2, abbreviation, 2025)
    assert selected([a, b], tmp_path)[0] == [b]


def test_audit_applies_target_sex_before_deduplicating_recent_papers():
    from scripts.audit_pooling_cohorts import audit_context
    male = study(101010101, 'ARIC', 2020, Gender='Male')
    female = study(202020202, 'ARIC', 2025, Gender='Female')
    baseline = {'sex':'male', 'p0':.1, 'available':True}
    report, ids = audit_context([male, female], 'Stroke', 'Coffee', baseline, details=True)
    assert report['counts']['sex_omissions'] == 1
    assert report['counts']['omitted_rows'] == 0
    assert report['retained'][0]['pmid'] == male['PMID']
    assert ids['identified'] == {male['PMID']}
    assert not report['violations']


def test_audit_records_source_members_of_combined_sex_estimates():
    from scripts.audit_pooling_cohorts import audit_context
    male = study(101010101, 'ARIC', 2025, Gender='Male', **{'Effect ID':'men'})
    female = study(101010101, 'ARIC', 2025, Gender='Female', **{'Effect ID':'women'})
    older = study(202020202, 'ARIC', 2021, Gender='Both')
    baseline = {'sex':'both', 'p0':.1, 'available':True}
    report, _ = audit_context([male, female, older], 'Stroke', 'Coffee', baseline, details=True)
    assert report['counts']['synthesized_pairs'] == 1
    assert report['counts']['later_publication'] == 1
    assert report['retained'][0]['sources'] == ['men','women']
    assert not report['violations']
