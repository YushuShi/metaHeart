import copy
import csv
import hashlib
import json
import shutil
import subprocess
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import pandas as pd
import pytest

import app as web
import meta_analysis
from effect_measure import convert_ratio_to_rr, uses_rare_event_approximation
from incidence_settings import (
    ADDITIONAL_MATCHES, ADDITIONAL_SOURCE_PATH, HEMORRHAGIC_COMPONENTS,
    MATCHES, SEX_COLUMNS, SOURCE_PATH, SOURCE_REFERENCES, incidence_catalog,
    normalize_settings, resolve_incidence,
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
    assert actual['risk_percent'] == 24.308319
    assert actual['risk_percent'] != (28.969040 + 19.699826) / 2
    assert actual['source_details']['filename'] == SOURCE_PATH.name
    assert actual['source_details']['source_citation'] == SOURCE_REFERENCES['GBD2023']['source_citation']
    assert actual['source_details']['source_url'] == SOURCE_REFERENCES['GBD2023']['source_url']
    assert actual['source_key'] == 'GBD2023'
    assert actual['source_citation'] == SOURCE_REFERENCES['GBD2023']['source_citation']
    assert actual['source_url'] == SOURCE_REFERENCES['GBD2023']['source_url']
    assert actual['source_measure'] == 'IHME 2023 rate-based cumulative incidence (supplied table)'
    assert actual['source_row'] == 39


def test_all_additional_source_cells_preserve_values_availability_and_provenance():
    inverse = {source: target for target, source in ADDITIONAL_MATCHES.items()}
    count = 0
    with ADDITIONAL_SOURCE_PATH.open(newline='', encoding='utf-8-sig') as handle:
        for line, row in enumerate(csv.DictReader(handle), start=2):
            if row['disease'] == 'Hemorrhagic stroke':
                continue
            for sex in SEX_COLUMNS:
                prefix = 'overall' if sex == 'both' else sex
                settings = normalize_settings({'age': row['start_age'],
                                               'years': row['observation_years'], 'sex': sex})
                result = resolve_incidence(inverse[row['disease']], settings)
                available = row[f'{prefix}_available'] == 'Yes'
                expected = float(row[f'{prefix}_cumulative_incidence_percent']) if available else None
                assert result['available'] is available
                assert result['risk_percent'] == expected
                assert result['p0'] == (expected / 100 if available else None)
                assert result['source_details']['filename'] == ADDITIONAL_SOURCE_PATH.name
                assert result['source_row'] == line
                assert result['source_key'] == row['source_key']
                assert result['source_citation']
                assert result['source_url'] == SOURCE_REFERENCES[row['source_key']]['source_url']
                assert result['source_population'] == row['source_population']
                assert result['end_age'] == int(row['end_age'])
                count += 1
    assert count == 10 * 56 * 3


def test_hemorrhagic_stroke_is_the_sum_of_matching_primary_ihme_csv_cells():
    with SOURCE_PATH.open(newline='', encoding='utf-8-sig') as handle:
        rows = {(row['Disease'], int(row['Start age']), int(row['Observation period (years)'])): (line, row)
                for line, row in enumerate(csv.DictReader(handle), start=2)}
    for age, years in incidence_catalog()['intervals']:
        components = [rows[(name, age, years)] for name in HEMORRHAGIC_COMPONENTS]
        for sex, column in SEX_COLUMNS.items():
            expected = float(sum(Decimal(row[column]) for _, row in components))
            result = resolve_incidence('Hemorrhagic stroke', normalize_settings({'age': age, 'years': years, 'sex': sex}))
            assert result['risk_percent'] == expected
            assert result['p0'] == expected / 100
            assert result['source_details']['filename'] == SOURCE_PATH.name
            assert result['source_key'] == 'GBD2023'
            assert result['source_url'] == SOURCE_REFERENCES['GBD2023']['source_url']
            assert result['source_measure'] == (
                'IHME 2023 rate-based cumulative incidence; '
                'intracerebral hemorrhage + subarachnoid hemorrhage'
            )
            assert 'source_population' not in result
            assert result['source_rows'] == [line for line, _ in components]
            assert [entry['risk_percent'] for entry in result['components']] == [float(row[column]) for _, row in components]
    # The new rate-based primary components supersede the older additional-table values.
    assert resolve_incidence('Hemorrhagic stroke', normalize_settings({'sex': 'male'}))['risk_percent'] == .428989
    assert resolve_incidence('Hemorrhagic stroke', normalize_settings({'sex': 'female'}))['risk_percent'] == .357334


@pytest.mark.parametrize('disease,values', [
    ('Heart failure', {}), ('VTE', {}), ('ASCVD', {'sex': 'male'}),
    ('NSTEMI', {'sex': 'female'}), ('STEMI', {'sex': 'male'}),
    ('HFrEF', {}), ('HFpEF', {}), ('HFrEF', {'age': 65, 'sex': 'male'}),
    ('Atrial fibrillation', {'age': 40}), ('Aortic stenosis', {}),
])
def test_unsupported_age_or_sex_has_no_parent_proxy_extrapolation_or_sex_average(disease, values):
    baseline = resolve_incidence(disease, normalize_settings(values))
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
    p0 = .19699826
    expected = {'OR': 2 / (1 - p0 + 2 * p0),
                'HR': (1 - (1 - p0) ** 2) / p0,
                'IRR': (1 - (1 - p0) ** 2) / p0, 'RR': 2}[kind]
    assert result['headline']['pooled_es'] == round(expected, 2)
    assert result['headline']['baseline_risk'] == pytest.approx(p0)
    assert result['studies'][0]['Effect Size'] == 2
    assert result['studies'][0]['Cases'] == 100


def test_unavailable_returns_evidence_without_stale_headline_or_plots():
    baseline = resolve_incidence('Atrial fibrillation', normalize_settings({'age': 40}))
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
    assert SOURCE_PATH.name == 'metaHeart_IHME_2023_rate_based_cumulative_incidence.csv'
    assert catalog['source']['filename'] == SOURCE_PATH.name
    source_bytes = SOURCE_PATH.read_bytes()
    assert catalog['source']['sha256'] == hashlib.sha256(source_bytes).hexdigest()
    # Git normalizes the original CRLF table on Linux deployments.
    assert hashlib.sha256(source_bytes.replace(b'\r\n', b'\n')).hexdigest() == (
        '95d3e37bee7ac93a384a6bb7cb33fa632192b014ccaf09cb2f99f62c93c74978')
    assert 'IHME 2023 rate-based' in catalog['source']['label']
    assert len(catalog['diseases']) == 16
    assert len(catalog['records']) == 1512
    assert all(disease['source_disease'] for disease in catalog['diseases'])
    assert client.get('/api/incidence-source').data == SOURCE_PATH.read_bytes()
    assert client.get('/api/incidence-source?source=additional').data == ADDITIONAL_SOURCE_PATH.read_bytes()
    assert client.get('/api/incidence-source?source=../../app.py').status_code == 400
    assert {source['filename'] for source in catalog['sources']} == {SOURCE_PATH.name, ADDITIONAL_SOURCE_PATH.name}


@pytest.mark.parametrize('disease,values,expected_p0', [
    ('Cardiovascular disease', {'sex': 'male'}, .2896904),
    ('Myocardial infarction', {'sex': 'female'}, .012916),
    ('Hemorrhagic stroke', {'sex': 'male'}, .00428989),
    ('Heart failure', {'sex': 'female'}, .099901),
    ('Aortic stenosis', {}, None),
    ('Aortic stenosis', {'age': 65}, .012022),
])
def test_analyze_reanalyze_match_and_never_rewrite_cached_studies(disease, values, expected_p0):
    packet = {'canonical_track': 'chatgpt', 'studies': [study()],
              'headline': {'pooled_es': 99}, 'plot_url': 'old.png'}
    original = copy.deepcopy(packet)
    client = web.app.test_client()
    data = {'disease': disease, 'exposure': 'Coffee',
            'analysis_settings': {'age': 60, 'years': 10, **values}}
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
    assert analyzed.json['baseline']['p0'] == expected_p0
    if disease == 'Aortic stenosis':
        assert analyzed.json['headline']['pooled_es'] == 2
        assert analyzed.json['headline']['rare_event_approximation'] is True
    assert analyzed.json['plot_url'] is None
    assert packet == original


@pytest.mark.parametrize('kind', ['HR', 'OR', 'RR', 'adjusted HR', 'AOR'])
@pytest.mark.parametrize('values', [{}, {'age': 65}, {'baseline_source': 'manual', 'manual_risk_percent': 10}])
def test_aortic_stenosis_retains_ratio_and_ci_with_or_without_baseline(kind, values):
    baseline = resolve_incidence('Aortic stenosis', normalize_settings(values))
    source = {**study(kind), 'Cases': None}
    result = meta_analysis.perform_meta_analysis(pd.DataFrame([source]), 'Aortic stenosis',
        'Coffee', reference_baseline=baseline, generate_plots=False)
    assert result['success'], result
    assert result['headline']['pooled_es'] == 2
    assert result['headline']['ci_low'] == 1.5
    assert result['headline']['ci_upp'] == 2.5
    assert result['headline']['rare_event_approximation'] is True
    assert result['headline']['baseline_risk'] == baseline['p0']
    expected_cases = round(1000 * baseline['p0']) if baseline['available'] else None
    assert result['studies'][0]['Estimated Cases'] == expected_cases
    assert source['Cases'] is None


def test_aortic_stenosis_mixed_ratio_pool_uses_unchanged_ci_weights():
    baseline = resolve_incidence('Aortic stenosis', normalize_settings({}))
    rows = [{**study(kind), 'Study': f'Study {i}', 'PMID':str(110 + i), 'Effect Size': effect,
             'Lower CI': effect * .7, 'Upper CI': effect * 1.5}
            for i, (kind, effect) in enumerate([('OR', .8), ('HR', 1.3), ('RR', 1.8)])]
    mixed = meta_analysis.perform_meta_analysis(pd.DataFrame(rows), 'Aortic stenosis',
        'Coffee', reference_baseline=baseline, generate_plots=False)
    all_rr = meta_analysis.perform_meta_analysis(pd.DataFrame([{**row, 'Effect Type': 'RR'} for row in rows]),
        'Aortic stenosis', 'Coffee', reference_baseline=baseline, generate_plots=False)
    for field in ['pooled_es', 'ci_low', 'ci_upp', 'pi_low', 'pi_upp', 'i2', 'tau2', 'n_studies']:
        assert mixed['headline'][field] == all_rr['headline'][field]


def test_irr_requires_a_baseline_and_is_not_part_of_the_requested_equivalence():
    assert uses_rare_event_approximation('AS')
    assert not uses_rare_event_approximation('Atrial fibrillation')
    assert convert_ratio_to_rr(2, 'IRR', .2, rare_event_approximation=True) == pytest.approx(1.8)
    with pytest.raises(ValueError):
        convert_ratio_to_rr(2, 'IRR', None, rare_event_approximation=True)
    for value in [0, -1, float('inf'), float('nan')]:
        with pytest.raises(ValueError):
            convert_ratio_to_rr(value, 'OR', None, rare_event_approximation=True)
    baseline = resolve_incidence('Aortic stenosis', normalize_settings({}))
    result = meta_analysis.perform_meta_analysis(pd.DataFrame([study('OR'), study('IRR')]),
        'Aortic stenosis', 'Coffee', reference_baseline=baseline, generate_plots=False)
    assert result['headline']['n_studies'] == 1
    assert result['headline']['pooled_es'] == 2
    assert len(result['studies']) == 2


def test_aortic_stenosis_irr_only_without_baseline_is_a_normal_no_pooling_result():
    baseline = resolve_incidence('Aortic stenosis', normalize_settings({}))
    assert baseline['available'] is False
    result = meta_analysis.perform_meta_analysis(
        pd.DataFrame([study('IRR')]), 'Aortic stenosis', 'Coffee',
        reference_baseline=baseline, generate_plots=False,
    )
    assert result['success'] is True
    assert result['headline'] is None
    assert result['studies'][0]['Effect Type'] == 'IRR'
    assert result['baseline'] == baseline
    assert 'required to convert IRR' in result['summary_html']
    assert 'error' not in result


def test_reanalyze_aortic_stenosis_irr_only_without_baseline_has_stable_shape():
    payload = {
        'disease': 'Aortic stenosis', 'exposure': 'Coffee',
        'analysis_settings': {'age': 60, 'years': 10, 'sex': 'both'},
        'studies': [study('IRR')],
    }
    response = web.app.test_client().post('/reanalyze', json=payload)
    assert response.status_code == 200
    result = response.get_json()
    assert result['headline'] is None
    assert result['baseline']['available'] is False
    assert result['studies'][0]['Effect Type'] == 'IRR'
    assert 'required to convert IRR' in result['summary_html']
    assert 'error' not in result


@pytest.mark.skipif(shutil.which('node') is None, reason='Node is required for browser incidence behavior')
def test_browser_and_api_incidence_match_for_every_disease_sex_and_interval():
    catalog = incidence_catalog()
    expected = []
    for disease in catalog['diseases']:
        for age, years in catalog['intervals']:
            for sex in SEX_COLUMNS:
                settings = normalize_settings({'age': age, 'years': years, 'sex': sex})
                baseline = resolve_incidence(disease['label'], settings)
                expected.append({key: baseline[key] for key in
                                 ('disease', 'age', 'years', 'sex', 'available', 'risk_percent',
                                  'p0', 'rare_event_approximation', 'source_details')})
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(['node', 'tests/incidence_settings_runtime.cjs'], cwd=root,
                            input=json.dumps({'catalog': catalog, 'expected': expected}),
                            text=True, capture_output=True)
    assert result.returncode == 0, result.stdout + result.stderr


def test_native_latest_cohort_gate_keeps_inventory_and_ignores_invalid_newest():
    baseline = resolve_incidence('Cardiovascular disease', normalize_settings({}))
    rows = [
        {**study('RR'), 'PMID': '991', 'Effect ID': 'old', 'Cohort Name': 'NHS II', 'Year': 2010},
        {**study('RR'), 'PMID': '992', 'Effect ID': 'new', 'Cohort Name': "Nurses' Health Study II", 'Year': 2020,
         'Effect Size': 1.5, 'Lower CI': 1.2, 'Upper CI': 1.9},
        {**study('RR'), 'PMID': '993', 'Effect ID': 'round3', 'Cohort Name': 'NHS III', 'Year': 2000,
         'Effect Size': .8, 'Lower CI': .6, 'Upper CI': .95},
        {**study('RR'), 'PMID': '994', 'Effect ID': 'invalid', 'Cohort Name': 'NHS II', 'Year': 2025,
         'Effect Size': -1, 'Lower CI': -2, 'Upper CI': -.5},
    ]
    for row in rows:
        row['Study'] = 'Fixture ' + row['Effect ID']
    all_rows = meta_analysis.perform_meta_analysis(pd.DataFrame(rows), 'Cardiovascular disease',
        'Coffee', reference_baseline=baseline, generate_plots=False)
    latest = meta_analysis.perform_meta_analysis(pd.DataFrame(rows), 'Cardiovascular disease',
        'Coffee', reference_baseline=baseline, generate_plots=False, keep_latest_cohort=True)
    assert all_rows['headline']['n_studies'] == 2
    assert latest['headline']['n_studies'] == 2
    assert latest['cohort_selection']['excluded_record_keys'] == ['old']
    assert latest['headline']['pooled_es'] == all_rows['headline']['pooled_es']
    assert len(latest['studies']) == 4
    assert {row['Effect ID'] for row in latest['studies']} == {'old', 'new', 'round3', 'invalid'}


def test_latest_summary_counts_and_workbook_audit_follow_selected_publications(tmp_path):
    from scripts import build_summary_plots as builder
    from openpyxl import load_workbook
    rows = [{**study('RR'), 'Study': f'Source {i}', 'PMID': str(981 + i), 'Effect ID': f'record-{i}',
             'Cohort Name': name, 'Year': year, 'Effect Size': effect, 'Lower CI': effect * .7, 'Upper CI': effect * 1.3}
            for i, (name, year, effect) in enumerate([('NHS II', 2010, .8), ('NHS II', 2020, 1.5), ('NHS III', 2000, 1.2)])]
    source = tmp_path / 'cache.json'
    source.write_text(json.dumps({'studies': rows}))
    summary = builder.summarize_cache(source, 'Cardiovascular disease', 'Coffee', False, True)
    assert summary['number studies'] == 2
    assert summary['total N'] == 2000
    assert summary['total Cases'] == 200
    assert summary['cohort_selection']['excluded_rows'] == 1
    target = tmp_path / 'summary.xlsx'
    with patch.object(builder, 'KEEP_LATEST_COHORT', True):
        builder.workbook(target, [summary])
    book = load_workbook(target, read_only=True)
    audit = list(book['Cohort selection'].values)
    assert any(row[1:3] == ('981', '982') for row in audit)
    assert json.loads(source.read_text())['studies'] == rows


@pytest.mark.skipif(shutil.which('node') is None, reason='Node is required for browser cohort behavior')
def test_browser_cohort_updates_preserve_unevaluated_exclusions_and_manual_choices():
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(['node', 'tests/cohort_selection_runtime.cjs'], cwd=root,
                            text=True, capture_output=True)
    assert result.returncode == 0, result.stdout + result.stderr


def test_cohort_selection_marks_only_final_eligible_records_evaluated():
    from cohort_pooling import annotate_selection, select_pooling_frame
    rows = [dict(study('RR'), **{'Effect ID': 'old', 'PMID': '991', 'Cohort Name': 'NHS II', 'Year': 2010}),
            dict(study('RR'), **{'Effect ID': 'new', 'PMID': '992', 'Cohort Name': 'NHS II', 'Year': 2020}),
            dict(study('RR'), **{'Effect ID': 'hpfs', 'PMID': '991', 'Cohort Name': 'HPFS', 'Year': 2010})]
    selected, audit = select_pooling_frame(pd.DataFrame(rows), enabled=True)
    # Same-paper HPFS has identical labels/ES/CI but a different exact Effect ID.
    assert rows[0]['Study'] == rows[2]['Study']
    assert rows[0]['Effect Size'] == rows[2]['Effect Size']
    assert set(selected['Effect ID']) == {'new', 'hpfs'}
    displayed = annotate_selection(rows + [{'Effect ID': 'ineligible'}], audit)
    assert [row['cohort_selection_evaluated'] for row in displayed] == [True, True, True, False]
    assert [row['cohort_latest_excluded'] for row in displayed] == [True, False, False, False]


@pytest.mark.skipif(shutil.which('node') is None, reason='Node is required for browser settings behavior')
def test_inline_cohort_controls_sync_settings_and_trigger_reanalysis():
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(['node', 'tests/cohort_controls_runtime.cjs'], cwd=root,
                            input=json.dumps(incidence_catalog()), text=True, capture_output=True)
    assert result.returncode == 0, result.stdout + result.stderr
