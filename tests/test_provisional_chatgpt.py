"""The three temporary review decisions are independent of future adjudications."""
import json
from pathlib import Path
import hashlib

import pytest

from scripts.provisional_chatgpt import apply_decision, decisions
from pooling_inputs import prepare_rows, independently_held
from cvd_summary import _selected_records, _pooled_estimate
from incidence_settings import DEFAULTS, resolve_incidence

ROOT = Path(__file__).resolve().parents[1]
RECEIPT = json.loads((ROOT/'data/provisional_chatgpt_receipt.json').read_text())
SOURCE = ROOT/'data/local_screening_views'/RECEIPT['base_view_id']


def packet(context, mode='yes', parent=False):
    _, exposure, disease = context.split('|')
    if parent:
        disease = 'Cardiovascular disease'
    path = SOURCE/'Subexposure_views'/mode/'Cached_results'/exposure.lower()/(disease.lower().replace(' ', '_')+'_incidence_true_all.json')
    return json.loads(path.read_bytes())['studies']


def test_public_review_receipt():
    assert len(decisions()) == 3 and len(RECEIPT['provisional_decisions']) == 3
    assert sum(RECEIPT['dispositions'].values()) == RECEIPT['historical_manual_contexts'] == 279
    assert RECEIPT['dispositions']['human_review_remaining'] == 0
    assert hashlib.sha256((SOURCE/'pre_r3_screening_coverage.json').read_bytes()).hexdigest() == RECEIPT['lineage_sha256']['base_screening_coverage']
    for entry in RECEIPT['provisional_decisions']:
        selection = decisions()[entry['context_id']]
        assert entry['decision'] == selection['decision']
        assert entry['chatgpt_arm'] == selection['arm']
        assert entry['source_pair_sha256'] == selection['pair_sha256']
        assert entry['selected_source_sha256'] == selection['source_sha256']


@pytest.mark.parametrize('mode',['yes','no'])
@pytest.mark.parametrize('context', list(decisions()))
def test_only_matched_estimates_enter_direct_pools(context, mode):
    _, exposure, disease = context.split('|')
    rows = packet(context, mode)
    decision = decisions()[context]
    originals = [r for r in rows if r.get('context_id') == context]
    if decision['decision'] == 'EXCLUDE':
        assert not originals
        return
    original, = originals
    selected, = prepare_rows(originals)
    assert original['manual_review_pending'] and original['display_only']
    assert not independently_held(selected)
    assert selected == prepare_rows([selected])[0]
    assert selected['provisional_chatgpt']['context'] == context
    assert all(selected[k] == v for k,v in decision['estimate'].items())
    for dietary in (True,False):
        result = _pooled_estimate(_selected_records(rows, dietary=dietary), disease, exposure,
                                  resolve_incidence(disease, DEFAULTS), {'filename':'fixture','sha256':'0'*64})
        assert result['provisional_chatgpt'].count(context) == 1
        assert result['source_effect_ids'].count(original['Effect ID']) == 1
        if exposure == 'Eggs':
            assert set(result['cohort_names']) >= {'ARIC','CHS','JHS','MESA','PHS','WACS','WHS'}
            assert '25303709' not in result['evidence_pmids']
            assert any(x['pmid']=='25303709' and x['retained_pmid']=='33932789'
                       and x['overlapping_cohort_ids']==['aric']
                       for x in result['cohort_selection']['excluded'])
    parent = _selected_records(packet(context, mode, parent=True))
    assert original['Effect ID'] not in {r['Effect ID'] for r in parent}
    for change in ({'context_id':'another'}, {'Effect Size':10}, {'clinical_hold':True},
                   {'operational_hold':True},{'display_only_reason':'New decision'},
                   {'reconciliation_receipt':dict(original['reconciliation_receipt'], selected_source_sha256='x')}):
        changed = dict(original, **change)
        assert apply_decision(changed) == changed
