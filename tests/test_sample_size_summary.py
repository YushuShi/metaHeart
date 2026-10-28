"""Regression coverage for planning formulas and the read-only summary contract."""
import math
from pathlib import Path
import pytest
from flask import Flask
import sample_size_summary as summary
from sample_size_planning import planning, total_sample_size


def test_equal_allocation_matches_main_two_group_formulas():
    from statistics import NormalDist
    options = planning({})
    rr, p0 = .8, .1
    a, b = NormalDist().inv_cdf(.975), NormalDist().inv_cdf(.8)
    p1, average = p0*rr, (p0+p0*rr)/2
    per_group = math.ceil((a*math.sqrt(2*average*(1-average))+b*math.sqrt(p0*(1-p0)+p1*(1-p1)))**2/(p1-p0)**2)
    assert total_sample_size(rr, p0, 'prospective', options)[0] == 2*per_group
    odds = rr*(1-p0)/(1-p0*rr)
    q0 = .5
    q1 = odds*q0/(1-q0+odds*q0)
    average = (q0+q1)/2
    cases = math.ceil((a*math.sqrt(2*average*(1-average))+b*math.sqrt(q0*(1-q0)+q1*(1-q1)))**2/(q1-q0)**2)
    assert total_sample_size(rr, p0, 'retrospective', options)[0] == 2*cases


@pytest.mark.parametrize('values', [{'alpha':0}, {'alpha':float('nan')}, {'power':1}, {'allocation_ratio':0}, {'control_exposure_percent':100}, {'sidedness':'invalid'}])
def test_invalid_planning_inputs_are_rejected(values):
    with pytest.raises(ValueError):
        planning(values)


def test_null_and_impossible_effects_are_unavailable():
    options = planning({})
    assert total_sample_size(1, .1, 'prospective', options)[0] is None
    assert total_sample_size(1, .1, 'retrospective', options)[0] is None
    assert total_sample_size(2, .8, 'prospective', options)[0] is None
    assert total_sample_size(.8, None, 'prospective', options)[0] is None
    assert total_sample_size(.8, None, 'retrospective', options)[0] > 0


def test_power_alpha_and_control_exposure_change_total():
    baseline = total_sample_size(.8, .1, 'prospective', planning({}))[0]
    assert total_sample_size(.8, .1, 'prospective', planning({'power':.9}))[0] > baseline
    assert total_sample_size(.8, .1, 'prospective', planning({'alpha':.01}))[0] > baseline
    assert total_sample_size(.8, .1, 'prospective', planning({'sidedness':'one'}))[0] < baseline
    a = total_sample_size(.8, .1, 'retrospective', planning({}))[0]
    b = total_sample_size(.8, .1, 'retrospective', planning({'control_exposure_percent':10}))[0]
    assert b > a


def test_two_estimates_from_one_report_are_one_study():
    assert summary._distinct_count([{'PMID':'123'}, {'PMID':123.0}]) == 1
    assert summary._distinct_count([{'PMID':'123'}, {'PMID':'456'}]) == 2


def test_api_gates_study_count_and_returns_four_design_panels(monkeypatch):
    app = Flask(__name__)
    scope = {'value':'Example disease','label':'Example disease','disease':'Example disease','aliases':['Example disease','example_native'],'endpoint':'Incidence'}
    settings = {'keep_latest_cohort':True,'include_preprints':False}
    monkeypatch.setattr(summary, '_settings', lambda *args: settings)
    monkeypatch.setattr(summary, '_scopes', lambda *args: [scope])
    monkeypatch.setattr(summary, '_baseline', lambda *args: {'p0':.1,'risk_percent':10})
    monkeypatch.setattr(summary, '_exposures', lambda *args: ['Two studies','One study'])
    monkeypatch.setattr(summary, '_source', lambda *args: (None, {'studies':[]}))
    monkeypatch.setattr(summary, '_native_rows', lambda *args: [])
    monkeypatch.setattr(summary, '_pool', lambda namespace, repo, scope, exposure, rows, baseline, settings, dietary: (.8, 1 if exposure=='One study' or dietary else 2))
    summary.install_app(app, {'__file__':str(Path(__file__).resolve().parents[1]/'app.py'),'DEFAULT_DISEASE':'Example disease'})
    client=app.test_client()
    response=client.get('/api/sample-size-summary')
    assert response.status_code == 200
    panels=response.get_json()['panels']
    assert [(p['measurement'],p['design']) for p in panels] == [('all','prospective'),('all','retrospective'),('dietary','prospective'),('dietary','retrospective')]
    assert [[point['exposure'] for point in panel['points']] for panel in panels] == [['Two studies'],['Two studies'],[],[]]
    assert panels[0]['points'][0]['effect_size'] == .8
    assert panels[1]['points'][0]['effect_size'] == pytest.approx(.8*.9/.92)
    assert client.get('/api/sample-size-summary/catalog').get_json()['diseases'][0]['aliases'] == ['Example disease','example_native']
    assert client.get('/api/sample-size-summary?disease=example_native').status_code == 200
    assert client.get('/api/sample-size-summary?alpha=0').status_code == 400
    assert client.get('/api/sample-size-summary?disease=unknown').status_code == 400


def test_subcategory_catalog_preserves_native_selection_aliases():
    namespace = {
        'get_subcategory_result_path': lambda *args: None,
        'get_scope_config': lambda: {
            'uterus': {'disease':'Uterine cancer','label':'Uterine cancer',
                       'subcategories':[{'slug':'clear_cell_carcinoma','label':'Clear cell carcinoma'}]},
            'ovary': {'disease':'Ovarian cancer','label':'Ovarian cancer',
                      'subcategories':[{'slug':'clear_cell_carcinoma','label':'Clear cell carcinoma'}]},
        },
    }
    scopes = summary._scopes(namespace, {})
    parent, uterine, _, ovarian = scopes
    assert parent['aliases'] == ['Uterine cancer']
    assert set(uterine['aliases']) == {'Uterine cancer::clear_cell_carcinoma','uterus::clear_cell_carcinoma'}
    assert set(ovarian['aliases']) == {'Ovarian cancer::clear_cell_carcinoma','ovary::clear_cell_carcinoma'}
    assert uterine['value'] != ovarian['value']
