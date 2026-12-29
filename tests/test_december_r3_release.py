"""Publication checks against the actual evidence served by metaHeart."""
from collections import defaultdict
import hashlib
import json
from pathlib import Path

import pytest

from scripts.publish_december_r3 import REVIEW, check_ledger, digest
from scripts.subexposure_policy import key
from scripts.provisional_chatgpt import decisions
from cvd_summary import _selected_records
from incidence_settings import normalize_settings, resolve_incidence
from population_selection import prepare_population, sex_of

ROOT = Path(__file__).resolve().parents[1]
POINTER = json.loads((ROOT / 'data/local_screening_active.json').read_bytes())
VIEW = ROOT / 'data/local_screening_views' / POINTER['view_id']
COVERAGE = json.loads((VIEW / 'screening_coverage.json').read_bytes())
AUDIT = COVERAGE['r3_release']
LEDGER = VIEW / (REVIEW + '.json')
RECORDS = check_ledger(json.loads(LEDGER.read_bytes()))


def packet(mode, exposure, disease):
    return VIEW / 'Subexposure_views' / mode / 'Cached_results' / key(exposure) / (
        key(disease) + '_incidence_true_all.json')


def test_review_counts_and_release_provenance():
    assert AUDIT['ledger_sha256'] == hashlib.sha256(LEDGER.read_bytes()).hexdigest()
    assert len(RECORDS) == 1680
    pairs = [k for k,r in RECORDS.items() if 'reviews_sha256' in r]
    assert len(pairs) == 1503 and len({k.split('|')[0] for k in pairs}) == 959
    assert sum(bool(r.get('paper_conflict')) for r in RECORDS.values()) == 46
    conflicts = [r for r in RECORDS.values() if r['recommendation'] == 'paper conflict']
    assert len(conflicts) == 9 and all(r['provisional'] for r in conflicts)
    assert sum(r['status'] == 'include' for r in conflicts) == 7
    assert not COVERAGE['full_campaign_complete']


@pytest.mark.parametrize('mode', ['yes', 'no'])
def test_exact_default_sources_and_no_stale_decisions(mode):
    file = VIEW / f'{REVIEW}_pooled_{mode}.json'
    assert AUDIT[mode]['sha256'] == hashlib.sha256(file.read_bytes()).hexdigest()
    bundle = json.loads(file.read_bytes())
    assert bundle['settings'] == normalize_settings({})
    assert len(bundle['results']) == AUDIT[mode]['groups']
    contributed = set()
    for pair in bundle['results']:
        for estimate in (pair['combined'], pair['dietary']):
            if not estimate:
                continue
            source = ROOT / estimate['source_cache']
            raw = source.read_bytes()
            assert hashlib.sha256(raw).hexdigest() == estimate['source_cache_sha256']
            rows = json.loads(raw)['studies']
            for number in estimate['source_record_numbers']:
                record = rows[number - 1]
                cid = record.get('context_id')
                if cid in RECORDS:
                    assert RECORDS[cid]['status'] in ('include', 'original_chatgpt')
                    assert not record.get('display_only') or cid in decisions()
                    contributed.add(cid)
    assert any(RECORDS[cid].get('optional_n_reassessment') for cid in contributed)
    # The old ATTICA report is still displayed but is displaced by the newer report.
    assert '18593800|Mediterranean diet|Cardiovascular disease' not in contributed
    assert '40373540|Mediterranean diet|Cardiovascular disease' in contributed
    assert '36100703|Vitamin B6|Stroke' in contributed


def test_direct_display_and_reciprocal_orientation():
    expected = defaultdict(dict)
    for cid, review in RECORDS.items():
        _, exposure, disease = cid.split('|')
        expected[packet('no', exposure, disease)][cid] = review
    for file, batch in expected.items():
        rows = defaultdict(list)
        if file.exists():
            for row in json.loads(file.read_bytes())['studies']:
                rows[row.get('context_id')].append(row)
        for cid, review in batch.items():
            if cid in decisions():
                continue
            if review['status'] == 'exclude':
                assert not rows[cid]
                continue
            assert len(rows[cid]) == max(1, len(review['effects'])), cid
            for row in rows[cid]:
                assert row['reconciliation_receipt']['decision_sha256'] == digest(review)
                if review.get('provisional'):
                    assert row['provisional_chatgpt']['status'] == 'provisional'
                    assert row['paper_conflict']
                if review['status'] != 'include':
                    assert row['display_only']
                    continue
                e = review['effects'][row['combined_source_estimate_index']]['extraction']
                x, lo, hi = e['effect_size'], e['ci_lower'], e['ci_upper']
                reported = (1/x, 1/hi, 1/lo) if e.get('needs_inversion') else (x, lo, hi)
                assert (row['Effect Size'], row['Lower CI'], row['Upper CI']) == pytest.approx(reported)


@pytest.mark.parametrize('pmid,disease,overall', [('10217054','Stroke',False),
                                                   ('26399866','Myocardial infarction',True)])
def test_matched_sexes_and_published_overall(pmid, disease, overall):
    rows = json.loads(packet('yes', 'Eggs', disease).read_bytes())['studies']
    selected = _selected_records([r for r in rows if r['context_id'] == f'{pmid}|Eggs|{disease}'])
    for sex in ('male','female','both'):
        baseline = resolve_incidence(disease, normalize_settings({'sex':sex}))
        prepared, audit = prepare_population(selected, disease, baseline)
        assert prepared
        if sex == 'both':
            assert len(audit['combined']) == int(not overall)
            assert any(sex_of(r) == 'mixed' for r in prepared)
        else:
            assert any(sex_of(r) == sex for r in prepared)
            assert all(sex_of(r) in (sex, 'mixed', 'NA') for r in prepared)
