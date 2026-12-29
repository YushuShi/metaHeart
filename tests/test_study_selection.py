from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import study_selection as selection


def first(pmid, context, decision='PASS'):
    return {'pmid': pmid, 'context_id': context, 'decision': decision}


def final(pmid, context, status, code=None):
    return {'pmid': pmid, 'context_id': context, 'final_status': status, 'exclusion_code': code}


def test_publication_counts_deduplicate_effects_and_conflicting_disease_contexts():
    initial = [first('1', 'a'), first('1', 'b', 'FAIL'), first('2', 'c'),
               first('2', 'd'), first('3', 'e', 'FAIL'), first('4', 'f')]
    detailed = [final('1', 'a', 'INCLUDE_META'), final('1', 'a', 'INCLUDE_META'),
                final('2', 'c', 'EXCLUDE', 'S2-REVIEW'), final('2', 'd', 'EXCLUDE', 'S2-ANIMAL'),
                final('4', 'f', 'ELIGIBLE_NOT_POOLABLE')]
    flow = selection._report_counts(initial, detailed, {'1', '4'}, {'1'})
    assert (flow['screened'], flow['screening_excluded'], flow['assessed']) == (4, 1, 3)
    assert (flow['eligibility_excluded'], flow['included_reports']) == (1, 2)
    assert (flow['poolable_reports'], flow['nonpoolable_reports']) == (1, 1)
    assert flow['reasons'] == [{'label': 'Multiple recorded exclusion criteria', 'count': 1}]


def test_missing_and_pending_eligibility_are_never_counted_as_exclusions():
    initial = [first('1', 'a'), first('2', 'b'), first('3', 'c')]
    partial = selection._report_counts(initial, [final('1', 'a', 'EXCLUDE', 'S2-REVIEW'),
                final('2', 'b', 'PENDING')], set(), set())
    assert partial['eligibility_excluded'] == 1 and partial['pending_reports'] == 2
    unknown = selection._report_counts(initial, None, {'3'}, set())
    assert unknown['eligibility_excluded'] is None and unknown['pending_reports'] is None
    assert unknown['included_reports'] == 1 and not unknown['complete']


@pytest.mark.parametrize('initial,detailed,saved,pool', [
    ([first('1','a'), first('1','a')], [], set(), set()),
    ([first('1','a','PENDING')], [], set(), set()),
    ([first('1','a')], [final('2','a','INCLUDE_META')], {'2'}, {'2'}),
    ([first('1','a','FAIL')], [final('1','a','INCLUDE_META')], {'1'}, {'1'}),
    ([first('1','a')], [final('1','a','EXCLUDE')], {'1'}, {'1'}),
])
def test_invalid_or_mismatched_ledgers_are_rejected(initial, detailed, saved, pool):
    with pytest.raises(ValueError):
        selection._report_counts(initial, detailed, saved, pool)


def test_current_saved_results_remain_read_only_and_route_is_accessible():
    import app as web
    web.app.testing = True
    config = selection._configuration()
    source = next(config['cache_root'].glob('*/*_true_core.json'))
    before = source.read_bytes()
    client = web.app.test_client()
    page = client.get('/study-selection')
    assert page.status_code == 200
    html = page.get_data(as_text=True)
    assert 'Disease scope' in html and 'Exposure' in html
    assert 'PRISMA 2020' in html and 'Publications (PMID)' in html
    assert 'Study selection' in client.get('/').get_data(as_text=True)
    assert client.get('/study-selection?disease=../../unrelated').status_code == 400
    assert source.read_bytes() == before


def test_catalog_returns_fresh_choices():
    choices = selection.selection_catalog()
    disease = next(iter(choices))
    choices[disease].clear()
    assert selection.selection_catalog()[disease]


def test_active_incomplete_heart_view_reports_known_counts_and_leaves_gaps_unknown():
    import app as web
    flow = selection.build_selection_flow('Cardiovascular disease', 'Vitamin D', scopes=web.get_scope_config())
    assert flow['screened'] == flow['screening_excluded'] + flow['assessed']
    assert (flow['screened'], flow['screening_excluded'], flow['assessed']) == (5418, 3406, 2012)
    assert (flow['included_reports'], flow['poolable_reports'], flow['nonpoolable_reports']) == (125, 31, 94)
    assert flow['eligibility_excluded'] is None and not flow['complete']
    assert any('Screening incomplete' in note for note in flow['notes'])
    assert len(flow['provenance']) == 4
    assert any(item['path'].endswith('_pooled_no.json') for item in flow['provenance'])
    assert all(len(item['sha256']) == 64 for item in flow['provenance'])
    assert len(flow['catalog']) == 16


def test_nonpoolable_reasons_partition_publications_without_counting_effect_rows():
    initial = [first(str(i), str(i)) for i in range(1, 6)]
    detailed = [final(str(i), str(i), 'ELIGIBLE_NOT_POOLABLE') for i in range(1, 6)]
    detailed += [dict(detailed[0]), dict(detailed[0])]
    reasons = {'1': {'Required quantitative estimate incomplete'},
               '2': {'Verified full text unavailable', 'Awaiting manual review'},
               '3': {'A reason belonging to a pooled article'},
               '4': set()}
    flow = selection._report_counts(initial, detailed, {'1','2','3','4','5'}, {'3'}, reasons)
    assert flow['nonpoolable_reports'] == 4
    assert sum(item['count'] for item in flow['nonpoolable_reasons']) == 4
    labels = {item['label']: item['count'] for item in flow['nonpoolable_reasons']}
    assert labels['Specific pooling reason not recorded'] == 2
    assert labels['Required quantitative estimate incomplete'] == 1
    assert labels['Multiple recorded reasons: Awaiting manual review; Verified full text unavailable'] == 1
    assert 'A reason belonging to a pooled article' not in labels


def test_saved_reason_fields_do_not_turn_positive_prose_or_absence_into_exclusions():
    assert selection._row_pooling_reasons({'pooling_exclusion_reason':
        'The title, abstract, and MeSH extraction contains complete Moderate-or-Good evidence for pooling.'}) == set()
    assert selection._row_pooling_reasons({'Quality Score': 'Fair', 'Sample Size': None}) == set()
    assert selection._row_pooling_reasons({'pooling_exclusion_reason': 'Retained source is not eligible for pooling.'}) == set()
    assert selection._row_pooling_reasons({'manual_review_pending': True}) == {'Awaiting manual review'}
    assert selection._row_pooling_reasons({'display_only_reason':
        'Use the non-excluded pipeline for display; quantitative inputs remain incomplete.'}) == {'Required quantitative estimate incomplete'}


def test_all_current_selections_have_a_reconciled_nonpoolable_reason_partition():
    import app as web
    config = selection._configuration()
    audit = selection._audit(config)
    scopes = web.get_scope_config()
    entries = selection._saved_catalog(tuple(selection._signature(path) for path in
        sorted(config['cache_root'].glob('*/*_true_core.json'))))
    assert entries
    for (disease, exposure, outcome), saved in entries.items():
        names = selection._scope_diseases(disease, scopes)
        initial = [row for name in names for row in audit['first'].get((name, exposure, outcome), [])]
        detailed = ([row for name in names for row in audit['final'].get((name, exposure, outcome), [])]
                    if audit['final'] is not None else None)
        flow = selection._report_counts(initial, detailed, saved['saved'], saved['pool'],
                                         saved['nonpoolable_reasons_by_pmid'])
        assert sum(item['count'] for item in flow['nonpoolable_reasons']) == flow['nonpoolable_reports']


def test_print_action_and_vertical_pooled_stage_keep_reason_box_in_diagram():
    import app as web
    web.app.testing = True
    html = web.app.test_client().get('/study-selection').get_data(as_text=True)
    assert '<h1>Study selection</h1><button type="button"' in html
    assert 'id="print-selection">Print diagram</button>' in html
    assert html.index('Why reports are outside the current pool') < html.index('flow-stage flow-stage--pooled')
    assert 'flow-box flow-box--included flow-next' in html
    script = (selection.ROOT / 'static/study-selection.js').read_text()
    assert "getElementById('print-selection')?.addEventListener('click', () => window.print())" in script
    css = (selection.ROOT / 'static/study-selection.css').read_text()
    assert '.flow-stage--pooled .flow-box--pool { grid-column: 2; }' in css
    assert '@media (max-width:' not in css
    assert '@media print' in css and '.selection-print-button, .selection-filters' in css
