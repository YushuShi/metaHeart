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
    monkeypatch.setattr(summary, '_exposures', lambda *args: ['Two studies','No trial','One study'])
    monkeypatch.setattr(summary, '_source', lambda *args: (None, {'studies':[]}))
    monkeypatch.setattr(summary, '_native_rows', lambda *args: [])
    monkeypatch.setattr(summary, '_pool', lambda namespace, repo, scope, exposure, rows, baseline, settings, dietary: (.8, 1 if exposure=='One study' or dietary else 2, False, summary.trial_direction([] if exposure=='No trial' else [{'Design':'RCT', 'Effect Size':.9}], .8)))
    summary.install_app(app, {'__file__':str(Path(__file__).resolve().parents[1]/'app.py'),'DEFAULT_DISEASE':'Example disease'})
    client=app.test_client()
    response=client.get('/api/sample-size-summary')
    assert response.status_code == 200
    panels=response.get_json()['panels']
    assert [(p['measurement'],p['design']) for p in panels] == [('all','prospective'),('all','retrospective'),('dietary','prospective'),('dietary','retrospective')]
    assert [[point['exposure'] for point in panel['points']] for panel in panels] == [['Two studies','No trial'],['Two studies','No trial'],[],[]]
    for panel in panels[:2]:
        assert panel['points'][1]['rct_marker'] == ''
        assert panel['points'][1]['rct_count'] == 0
    assert panels[0]['points'][0]['effect_size'] == .8
    assert panels[1]['points'][0]['effect_size'] == pytest.approx(.8*.9/.92)
    for panel in panels[:2]:
        point = panel['points'][0]
        assert point['total_n'] == total_sample_size(.8, .1, panel['design'], planning({}))[0]
        assert point['rct_marker'] == '*'
        assert point['rct_count'] == 1
        assert {key: point[key] for key in ('category', 'dot_color', 'label_color')} == summary._point_style('Two studies', Path(__file__).resolve().parents[1])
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


def test_point_colors_match_native_summary_taxonomy_and_aliases():
    from scripts.exposure_taxonomy import CATEGORY_COLORS, exposure_category
    repo = Path(__file__).resolve().parents[1]
    for exposure in ('Vitamin D', 'Olive oil intake', 'Fish oil', 'Antioxidants', 'Fermented foods', 'Soy', 'Unmapped example'):
        category = exposure_category(exposure, repo)
        assert summary._point_style(exposure, repo) == {
            'category': category, 'dot_color': CATEGORY_COLORS[category], 'label_color': CATEGORY_COLORS[category]}


def test_point_color_tracks_native_hierarchy_changes(tmp_path):
    import json
    hierarchy = tmp_path / 'data/exposure_hierarchy.json'
    hierarchy.parent.mkdir()
    hierarchy.write_text(json.dumps({'Unmapped component': ['omega_3_fatty_acids']}))
    assert summary._point_style('Unmapped component', tmp_path)['category'] == 'Fatty Acids & Lipids'
    hierarchy.write_text(json.dumps({'Unmapped component': ['folic_acid']}))
    assert summary._point_style('Unmapped component', tmp_path)['category'] == 'B Vitamins'


def test_preprint_source_color_matches_native_summary_scatter_policy(tmp_path):
    from scripts.exposure_taxonomy import CATEGORY_COLORS
    regular = summary._point_style('Vitamin D', tmp_path, True)
    assert regular['label_color'] == '#000080'
    assert regular['dot_color'] == CATEGORY_COLORS['Vitamins A, C, D, E, K']
    heart = summary._point_style('Vitamin D', tmp_path / 'metaHeart', True)
    assert heart['label_color'] == heart['dot_color'] == '#000080'


def test_preprint_color_depends_on_selected_pooling_rows(monkeypatch):
    from types import SimpleNamespace
    repo = Path(__file__).resolve().parents[1]
    if repo.name == 'metaHeart':
        from cohort_pooling import _CONTEXT as context
        context_field = 'rows'
    else:
        from analysis_settings_backend import _ACTIVE as context
        context_field = 'pooled_plot_rows'
    rows = [dict(Study='A', PMID='1', **{'Effect Size':.8, 'Lower CI':.7, 'Upper CI':.9,
             'Effect Type':'RR', 'Quality Score':'Good', 'preprint_derived':True, 'Design':'RCT', 'converted_ES':1.2}),
            dict(Study='B', PMID='2', **{'Effect Size':.8, 'Lower CI':.7, 'Upper CI':.9,
             'Effect Type':'RR', 'Quality Score':'Good'})]
    selected = [rows[1]]
    def engine(*args, **kwargs):
        context.get()[context_field] = list(selected)
        return {'headline': {'pooled_es': .8}}
    namespace = {'meta_analysis': SimpleNamespace(perform_meta_analysis=engine)}
    if repo.name == 'metaHeart':
        namespace['resolve_incidence'] = lambda *args: None
    scope = {'disease': 'Example disease', 'endpoint': 'Incidence'}
    options = {'keep_latest_cohort': True}
    assert summary._pool(namespace, repo, scope, 'Vitamin D', rows, {'p0':.1}, options, False) == (.8, 1, False, summary.trial_direction([], .8))
    selected[:] = rows
    result = summary._pool(namespace, repo, scope, 'Vitamin D', rows, {'p0':.1}, options, False)
    assert result[:3] == (.8, 2, True)
    assert result[3]['rct_marker'] == '#'
    assert result[3]['rct_count'] == 1


def test_deployed_heart_preprint_colors_do_not_depend_on_directory_name(monkeypatch, tmp_path):
    deployed = tmp_path / 'app'
    app = Flask(__name__)
    scope = {'value':'Example disease', 'disease':'Example disease',
             'aliases':['Example disease'], 'endpoint':'Incidence'}
    monkeypatch.setattr(summary, '_settings', lambda *args: {'keep_latest_cohort':True, 'include_preprints':True})
    monkeypatch.setattr(summary, '_scopes', lambda *args: [scope])
    monkeypatch.setattr(summary, '_baseline', lambda *args: {'p0':.1, 'risk_percent':10})
    monkeypatch.setattr(summary, '_exposures', lambda *args: ['Vitamin D'])
    monkeypatch.setattr(summary, '_source', lambda *args: (None, {'studies':[]}))
    monkeypatch.setattr(summary, '_native_rows', lambda *args: [])
    monkeypatch.setattr(summary, '_pool', lambda *args: (.8, 2, True, summary.trial_direction([], .8)))
    summary.install_app(app, {'__file__':str(deployed/'app.py'),
                             'DEFAULT_DISEASE':'Example disease', 'resolve_incidence':lambda *args: None})
    response = app.test_client().get('/api/sample-size-summary')
    assert response.status_code == 200
    for panel in response.get_json()['panels']:
        point = panel['points'][0]
        assert point['label_color'] == point['dot_color'] == '#000080'
        assert point['pooled_rr'] == .8 and point['study_count'] == 2
        assert point['total_n'] == total_sample_size(.8, .1, panel['design'], planning({}))[0]
        expected_effect = .8 if panel['design'] == 'prospective' else .8*.9/.92
        assert point['effect_size'] == pytest.approx(expected_effect)
