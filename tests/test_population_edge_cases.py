"""Population and interval checks for inputs that can appear in saved evidence."""

import pytest

from cohort_identity import estimate_rank, public_estimate_row, select_latest_cohort_records
from pooling_inputs import prepare_interval
from population_selection import prepare_population


def _row(key, sex, value, measure='RR', **extra):
    return {
        'PMID': '99999777', 'Effect ID': key, 'Gender': sex, 'Effect Type': measure,
        'Effect Size': value, 'Lower CI': .8 * value, 'Upper CI': 1.25 * value,
        'comparison_type': 'Q5 vs Q1', **extra,
    }


def _both_without_reference(rows):
    reference = {'sex': 'both', 'source': 'manual', 'available': False, 'p0': None}
    candidates, audit = prepare_population(rows, 'Stroke', reference)
    selected, _ = select_latest_cohort_records(candidates, group_fields=[])
    assert len(selected) == 1
    return selected[0], audit


@pytest.mark.parametrize('unusable', [
    [_row('overall', 'mixed', 1.3, 'HR')],
    [_row('hr-m', 'male', .8, 'HR', fully_adjusted=True),
     _row('hr-f', 'female', 1.1, 'HR', fully_adjusted=True)],
])
def test_unconvertible_measure_does_not_displace_valid_pair(unusable):
    male, female = _row('m', 'male', .6), _row('f', 'female', 1.8)
    selected, audit = _both_without_reference([*unusable, male, female])
    assert selected['Effect Size'] == pytest.approx(1.2)
    assert selected['_sex_source_keys'] == ['m', 'f']
    assert set(audit['omitted']) == {row['Effect ID'] for row in unusable}
    assert [pair['sources'] for pair in audit['combined']] == [['m', 'f']]


def test_reported_stratum_risks_still_allow_conversion_without_site_reference():
    rows = [_row('m', 'male', .6, 'OR', baseline_incidence=.2),
            _row('f', 'female', 1.8, 'OR', baseline_incidence=.1)]
    selected, audit = _both_without_reference(rows)
    expected = (2 * .6 / (.8 + .2 * .6) + 1.8 / (.9 + .1 * 1.8)) / 3
    assert selected['Effect Type'] == 'RR'
    assert selected['Effect Size'] == pytest.approx(expected)
    assert not audit['omitted']


@pytest.mark.parametrize('target,opposite', [
    ('male', 'women_only'), ('female', 'male_only'), ('male', 'female_only'),
])
def test_opposite_sex_is_not_unspecified_for_underscored_labels(target, opposite):
    rows, _ = prepare_population([_row('opposite', opposite, 1.3)], 'Stroke', {'sex': target})
    assert not rows


@pytest.mark.parametrize('mixed', [' mixed ', 'mixed-sex', 'both_sexes'])
def test_combined_label_suppresses_pairing_for_the_same_population(mixed):
    source = [_row('overall', mixed, .95), _row('m', 'male', .6), _row('f', 'female', 1.8)]
    selected, audit = _both_without_reference(source)
    assert selected['Effect ID'] == 'overall'
    assert not audit['combined']


@pytest.mark.parametrize('label,value', [
    ('p_value_type', 'trend'), ('p_value_kind', 'interaction'), ('p_value_sidedness', 'one-sided'),
])
def test_contradictory_test_label_prevents_wald_completion(label, value):
    source = _row('p', 'both', 1.2, **{
        'Lower CI': None, 'Upper CI': None, 'P Value': .03,
        'p_value_targets_selected_estimate': True, 'p_value_is_two_sided_wald': True,
        label: value,
    })
    result = prepare_interval(source)
    assert result['Lower CI'] is None and result['Upper CI'] is None


@pytest.mark.parametrize('category,high,mid,low', [
    ('categorical', 'Q5', 'Q3', 'Q1'), ('quartiles', '4', '3', '1'),
])
def test_separate_category_and_model_fields_drive_priority(category, high, mid, low):
    intermediate = _row('a', 'mixed', 2.6, comparison_type=category, exposure_category=mid,
                        reference_category=low, adjusted_model='fully adjusted')
    unadjusted = _row('b', 'mixed', 2.4, comparison_type=category, comparison_group=high,
                      reference_group=low, adjustment_model='crude')
    preferred = _row('z', 'mixed', 1.1, comparison_type=category,
                     combined_source_extraction={'comparison_group': high,
                                                 'reference_group': low,
                                                 'adjusted_model': 'fully_adjusted'})
    selected, _ = _both_without_reference([intermediate, unadjusted, preferred])
    assert selected['Effect ID'] == 'z'


@pytest.mark.parametrize('different', [
    {'adjusted_model': 'Model 2'}, {'comparison_group': 'Q3'}, {'reference_group': 'Q2'},
    {'scale': 'per gram'}, {'follow_up': '20 years'},
])
def test_pairing_checks_model_and_categories_in_saved_extraction(different):
    male = _row('m', 'male', .6, comparison_type='categorical', reference_category='Q1',
                exposure_category='Q5', adjustment_model='Model 3', follow_up='10 years')
    female = _row('f', 'female', 1.8, comparison_type='categorical',
                  combined_source_extraction={'reference_group': 'Q1', 'comparison_group': 'Q5',
                                              'adjusted_model': 'Model 3', 'follow_up': '10 years'})
    selected, _ = _both_without_reference([male, female])
    assert selected['_sex_source_keys'] == ['m', 'f']
    female['combined_source_extraction'].update(different)
    candidates, audit = prepare_population([male, female], 'Stroke', {'sex': 'both', 'p0': .1})
    assert not candidates
    assert not audit['combined']


def test_public_estimate_metadata_preserves_explicit_alias_and_omits_other_extraction_fields():
    source = _row('a', 'mixed', 1.2, adjusted_model='crude', combined_source_extraction={
        'adjustment_model': 'fully adjusted', 'comparison_type': 'Q2 vs Q1',
        'covariates': {'age': 'source note', 'BMI': 'source note'},
        'unit': 'g/day', 'scale': 'per gram', 'followup_years': 12,
        'effect_size': 3.8, 'evidence': {'excerpt': 'source note'},
    })
    result = public_estimate_row(source)
    assert result['adjusted_model'] == 'crude' and 'adjustment_model' not in result
    assert result['comparison_type'] == 'Q5 vs Q1'
    assert result['adjusted_for'] == ['age', 'BMI']
    assert (result['unit'], result['scale'], result['follow_up']) == ('g/day', 'per gram', 12)
    assert not {'combined_source_extraction', 'effect_size', 'evidence'}.intersection(result)
    assert 'source note' not in str(result)
    assert estimate_rank(source) == estimate_rank(result)
    assert 'combined_source_extraction' in source


def test_offline_reanalysis_keeps_preferred_model_and_reported_risks():
    import pandas as pd
    from meta_analysis import perform_meta_analysis

    rows = []
    for key, sex, value, baseline in [('m', 'male', .6, .1), ('f', 'female', 1.8, .3)]:
        for model_id, model, point in [('a', 'crude', 2.6), ('z', 'fully adjusted', value)]:
            row = _row(model_id + key, sex, point, Study='Fixture 2021',
                       baseline_incidence=baseline, comparison_type='categorical',
                       combined_source_extraction={'adjustment_model': model,
                                                   'comparison_group': 'Q5', 'reference_group': 'Q1',
                                                   'follow_up': '10 years', 'unit': 'g/day'})
            row['Quality Score'] = 'Good'
            rows.append(row)
    for _ in range(2):
        result = perform_meta_analysis(pd.DataFrame(rows), 'Cardiovascular disease', 'Coffee',
                                       generate_plots=False)
        assert result['headline']['pooled_es'] == pytest.approx(1.5)
        pair, = result['cohort_selection']['population_selection']['combined']
        assert pair['sources'] == ['zm', 'zf']
        assert pair['risks'] == [.1, .3]
        rows = result['studies']
        assert all('combined_source_extraction' not in row for row in rows)
        assert [row['adjustment_model'] for row in rows] == ['crude', 'fully adjusted'] * 2
        assert all(row['comparison_group'] == 'Q5' and row['reference_group'] == 'Q1' for row in rows)
