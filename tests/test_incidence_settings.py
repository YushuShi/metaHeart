import copy
import csv
from unittest.mock import patch

import pandas as pd
import pytest

import app as web
import meta_analysis
from incidence_settings import (
    MATCHES, SEX_COLUMNS, SOURCE_PATH, incidence_catalog, normalize_settings, resolve_incidence,
)


def test_all_matching_source_cells_are_used_without_averaging_or_annualizing():
    inverse = {source: target for target, source in MATCHES.items()}
    count = 0
    with SOURCE_PATH.open(newline='', encoding='utf-8-sig') as handle:
        for row in csv.DictReader(handle):
            if row['Disease'] not in inverse:
                continue
            for sex, column in SEX_COLUMNS.items():
                settings = normalize_settings({'age': row['Start age'],
                                               'years': row['Observation period (years)'], 'sex': sex})
                result = resolve_incidence(inverse[row['Disease']], settings)
                assert result['risk_percent'] == float(row[column])
                assert result['p0'] == float(row[column]) / 100
                assert result['end_age'] == int(row['End age'])
                count += 1
    assert count == 5 * 56 * 3


def test_overall_is_source_estimate_and_not_average_of_sexes():
    actual = resolve_incidence('CVD', normalize_settings({}))
    assert actual['risk_percent'] == 5.2146
    assert actual['risk_percent'] != (6.5736 + 4.0127) / 2
    assert actual['source_details']['filename'] == SOURCE_PATH.name
    assert actual['source_row'] == 39


@pytest.mark.parametrize('disease', [d['label'] for d in incidence_catalog()['diseases'] if not d['source_disease']])
def test_no_parent_proxy_or_subtype_sum(disease):
    baseline = resolve_incidence(disease, normalize_settings({}))
    assert baseline['available'] is False
    assert baseline['p0'] is None
    assert baseline['risk_percent'] is None


@pytest.mark.parametrize('values', [None, [], {'age': True}, {'age': 32}, {'age': 85},
    {'years': 0}, {'years': 31}, {'age': 80, 'years': 15}, {'sex': 'unknown'},
    {'age': float('inf')}, {'baseline_source': 'lifetime'},
    {'baseline_source': 'manual', 'manual_risk_percent': None},
    {'baseline_source': 'manual', 'manual_risk_percent': True},
    {'baseline_source': 'manual', 'manual_risk_percent': 0},
    {'baseline_source': 'manual', 'manual_risk_percent': 100},
    {'baseline_source': 'manual', 'manual_risk_percent': float('nan')}])
def test_invalid_inputs_rejected(values):
    with pytest.raises(ValueError):
        normalize_settings(values)


def test_last_interval_and_manual_override_are_explicit():
    settings = normalize_settings({'age': 80, 'years': 10, 'sex': 'female',
                                   'baseline_source': 'manual', 'manual_risk_percent': 2.5})
    result = resolve_incidence('Heart failure', settings)
    assert result['p0'] == .025
    assert result['end_age'] == 90
    assert result['source'] == 'manual'
    assert result['source_disease'] is None


def study(kind='OR'):
    return {'Study': 'Example 2020', 'PMID': '12345', 'Effect Type': kind,
            'Effect Size': 2., 'Lower CI': 1.5, 'Upper CI': 2.5, 'SE': .1,
            'Cases': 100, 'Sample Size': 1000, 'Quality Score': 'Good',
            'Baseline Risk': .5795, 'Gender': 'mixed', 'Design': 'Cohort'}


@pytest.mark.parametrize('kind', ['OR', 'HR', 'IRR', 'RR'])
def test_pooling_recomputes_original_ratio_with_selected_interval(kind):
    settings = normalize_settings({'sex': 'female'})
    baseline = resolve_incidence('CVD', settings)
    frame = pd.DataFrame([study(kind)])
    result = meta_analysis.perform_meta_analysis(frame.copy(), 'Cardiovascular disease', 'Coffee',
                                                 generate_plots=False, reference_baseline=baseline)
    p0 = .040127
    expected = {'OR': 2 / (1 - p0 + 2 * p0),
                'HR': (1 - (1 - p0) ** 2) / p0,
                'IRR': (1 - (1 - p0) ** 2) / p0, 'RR': 2}[kind]
    assert result['headline']['pooled_es'] == round(expected, 2)
    assert result['headline']['baseline_risk'] == pytest.approx(p0)
    assert result['studies'][0]['Effect Size'] == 2
    assert result['studies'][0]['Cases'] == 100


def test_unavailable_returns_evidence_without_stale_headline_or_plots():
    baseline = resolve_incidence('Atrial fibrillation', normalize_settings({}))
    result = meta_analysis.perform_meta_analysis(pd.DataFrame([study()]), 'Atrial fibrillation',
                                                 'Coffee', reference_baseline=baseline)
    assert len(result['studies']) == 1
    assert all(result[field] is None for field in ['headline', 'plot_url', 'funnel_plot_url', 'baujat_plot_url'])


def test_api_preview_and_invalid_settings():
    client = web.app.test_client()
    data = {'disease': 'PAD', 'analysis_settings': {'sex': 'male', 'age': 40, 'years': 20}}
    response = client.post('/api/incidence', json=data)
    assert response.status_code == 200
    assert response.json['baseline'] == resolve_incidence('PAD', normalize_settings(data['analysis_settings']))
    assert client.post('/api/incidence', json={'analysis_settings': {'age': 80, 'years': 30}}).status_code == 400
    for route in ['/analyze', '/reanalyze']:
        assert client.post(route, json={'analysis_settings': {'sex': 'bogus'}}).status_code == 400
    catalog = client.get('/api/incidence-catalog').json
    assert len(catalog['diseases']) == 16
    assert len(catalog['records']) == 896
    assert client.get('/api/incidence-source').data == SOURCE_PATH.read_bytes()


def test_analyze_reanalyze_match_and_never_rewrite_cached_studies():
    packet = {'canonical_track': 'chatgpt', 'studies': [study()],
              'headline': {'pooled_es': 99}, 'plot_url': 'old.png'}
    original = copy.deepcopy(packet)
    client = web.app.test_client()
    data = {'disease': 'Cardiovascular disease', 'exposure': 'Coffee',
            'analysis_settings': {'age': 60, 'years': 10, 'sex': 'male'}}
    real_analysis = meta_analysis.perform_meta_analysis
    def without_plots(*args, **kwargs):
        return real_analysis(*args, **{**kwargs, 'generate_plots': False})
    with patch.object(web, 'get_cache_path', return_value=__file__), \
         patch.object(web, 'load_json', side_effect=lambda *a: copy.deepcopy(packet)), \
         patch.object(web, '_load_verifications_for_update', return_value={}), \
         patch.object(meta_analysis, 'perform_meta_analysis', side_effect=without_plots):
        analyzed = client.post('/analyze', json=data)
        reanalyzed = client.post('/reanalyze', json={**data, 'studies': [study()]})
    assert analyzed.status_code == reanalyzed.status_code == 200
    assert analyzed.json['headline']['pooled_es'] == reanalyzed.json['headline']['pooled_es']
    assert analyzed.json['baseline']['p0'] == .065736
    assert analyzed.json['plot_url'] is None
    assert packet == original
