"""The actual pooling engine uses current incidence for its optional cutoff."""
import copy
from unittest.mock import patch

import pandas as pd
import pytest

import app as web
import meta_analysis
from incidence_settings import normalize_settings, resolve_incidence


def rows():
    return [{'Study': f'Example {index}', 'PMID': str(1000 + index), 'Effect Type': 'RR',
             'Effect Size': 1.1 + index * .02, 'Lower CI': .9, 'Upper CI': 1.5, 'SE': .1,
             'Cases': cases, 'Sample Size': 1000, 'Quality Score': 'Good', 'Design': 'Cohort'}
            for index, cases in enumerate([0, 1, 49, 50, 51, None])]


@pytest.mark.parametrize('risk,minimum,expected', [(1, 0, 6), (1, 50, 2), (10, 50, 3), (10, 1001, 0)])
def test_actual_pooling_uses_selected_estimates(risk, minimum, expected):
    studies = rows()
    original = copy.deepcopy(studies)
    settings = normalize_settings({'baseline_source': 'manual', 'manual_risk_percent': risk})
    baseline = resolve_incidence('CVD', settings)
    result = meta_analysis.perform_meta_analysis(pd.DataFrame(studies), 'Cardiovascular disease', 'Coffee',
        reference_baseline=baseline, min_cases=minimum, generate_plots=False)
    assert result.get('success'), result
    assert (result.get('headline') or {}).get('n_studies', 0) == expected
    assert result['studies'][-1]['Estimated Cases'] == round(1000 * risk / 100)
    assert result['studies'][0]['Cases'] == 0
    assert studies == original


def test_requests_match_without_changing_cached_evidence():
    studies = rows()
    packet = {'canonical_track': 'chatgpt', 'studies': studies, 'headline': {'pooled_es': 99}, 'success': True}
    original = copy.deepcopy(packet)
    data = {'disease': 'CVD', 'exposure': 'Coffee', 'outcome': 'Incidence', 'exclude_meta': True,
            'analysis_settings': {'baseline_source': 'manual', 'manual_risk_percent': 10}, 'min_cases': 50}
    real = meta_analysis.perform_meta_analysis
    def without_plots(*args, **kwargs):
        return real(*args, **{**kwargs, 'generate_plots': False})
    with patch.object(web, 'get_cache_path', return_value=__file__), \
         patch.object(web, 'load_json', side_effect=lambda *a: copy.deepcopy(packet)), \
         patch.object(web, '_load_verifications_for_update', return_value={}), \
         patch.object(meta_analysis, 'perform_meta_analysis', side_effect=without_plots):
        client = web.app.test_client()
        first = client.post('/analyze', json=data)
        second = client.post('/reanalyze', json={**data, 'studies': studies})
    assert first.status_code == second.status_code == 200
    assert first.json['headline']['n_studies'] == second.json['headline']['n_studies'] == 3
    assert first.json['studies'][-1]['Estimated Cases'] == second.json['studies'][-1]['Estimated Cases'] == 100
    assert packet == original
