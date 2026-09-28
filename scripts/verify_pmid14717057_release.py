"""Numerical, selection and source-preservation release verification.

Saved evidence is read-only. The actual analyze route may create disposable
interactive plot previews, which are outside the sealed release view.
"""
from __future__ import annotations
import concurrent.futures
import hashlib
import json
import math
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts import pmid14717057_adjudication as authority

AUDIT = ROOT / 'evidence-revisions/2026-09-28-pmid14717057-p-values'


def load(path):
    return json.loads(path.read_text())


def file_hash(relative):
    with (ROOT / relative).open('rb') as handle:
        return relative, hashlib.file_digest(handle, 'sha256').hexdigest()


def verify_served_outputs(view):
    """Exercise actual routes and compare downloads with release files."""
    from app import app
    from scripts.apply_pmid14717057_adjudication import numeric_pool
    app.config['TESTING'] = True
    checks = []
    with app.test_client() as client:
        for mode in ('no', 'yes'):
            for exposure in ('Dihomo-gamma-linolenic acid', 'Arachidonic acid',
                             'Omega-6 fatty acids', 'Polyunsaturated fat (PUFA)'):
                response = client.post('/analyze', json={
                    'disease': 'Coronary heart disease', 'exposure': exposure,
                    'outcome': 'Incidence', 'exclude_meta': True, 'include_subexposures': mode})
                assert response.status_code == 200, (mode, exposure, response.get_json())
                packet = response.get_json()
                selected = [row for row in numeric_pool(packet['studies']) if row[0] == '14717057']
                assert len(selected) <= 1
                if exposure == 'Dihomo-gamma-linolenic acid':
                    assert packet['headline']['n_studies'] == 1 and len(selected) == 1
                    row = next(row for row in packet['studies'] if str(row['PMID']) == '14717057')
                    assert row['P Value'] == .05 and math.isclose(row['Upper CI'], 1.7161)
                    assert row[authority.RECEIPT_FIELD]['decision_authority'] == 'human_user_adjudication'
                elif selected:
                    assert selected[0][1] == 'Arachidonic acid'
                checks.append({'route': '/analyze', 'mode': mode, 'exposure': exposure,
                               'n_studies': (packet.get('headline') or {}).get('n_studies'),
                               'selected_pmid14717057_estimates': selected})
            folder = ROOT / view / 'Plot' / ('subexposures_' + mode)
            manifest = load(folder / 'summary_manifest.json')['scopes']['coronary_heart_disease']
            response = client.get('/summary/workbooks/coronary_heart_disease/combined',
                                  query_string={'include_subexposures': mode})
            assert response.status_code == 200
            path = folder / manifest['workbooks']['combined']['filename']
            assert response.data == path.read_bytes()
            checks.append({'route': '/summary/workbooks/coronary_heart_disease/combined', 'mode': mode,
                           'sha256': hashlib.sha256(response.data).hexdigest()})
            for plot_name, plot in manifest['plots'].items():
                if not plot['available']:
                    continue
                for language, filename in plot['locales'].items():
                    response = client.get('/summary/plots/coronary_heart_disease/' + plot_name,
                        query_string={'include_subexposures': mode, 'lang': language})
                    assert response.status_code == 200 and response.data.startswith(b'%PDF-')
                    assert response.data == (folder / filename).read_bytes()
                    checks.append({'route': '/summary/plots/coronary_heart_disease/' + plot_name,
                                   'mode': mode, 'language': language,
                                   'sha256': hashlib.sha256(response.data).hexdigest()})
        response = client.get('/study-selection', query_string={'disease': 'Coronary heart disease',
            'exposure': 'Dihomo-gamma-linolenic acid', 'outcome': 'Incidence'})
        assert response.status_code == 200 and b'Study selection' in response.data
        checks.append({'route': '/study-selection', 'status_code': 200})
    return checks


def main():
    plan = load(AUDIT / 'plan.json')
    before = load(AUDIT / 'artifacts_before.json')
    sealed = load(AUDIT / 'seal_verification.json')
    view = 'data/local_screening_views/' + plan['view_id']
    allowed = set(sealed['changed_assets']) | {view + '/output_assets.json', view + '/screening_coverage.json',
                                             'data/local_screening_active.json'}
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as executor:
        after = dict(executor.map(file_hash, before))
    changed = {name: {'before': before[name], 'after': after[name]} for name in before if before[name] != after[name]}
    if set(changed) - allowed:
        raise ValueError('Unrelated saved artifacts changed: ' + str(sorted(set(changed) - allowed)))
    checks = []
    actual_pools = []
    for entry in plan['cache_files']:
        packet = load(ROOT / entry['path'])
        old = json.loads(subprocess.check_output(['git', 'show', plan['base_commit'] + ':' + entry['path']], cwd=ROOT))
        if authority.digest(packet['studies']) != entry['rows_after_sha256']:
            raise ValueError('Saved rows do not match reviewed plan.')
        if len(packet['studies']) != len(old['studies']):
            raise ValueError('An estimate was added or removed.')
        for first, second in zip(old['studies'], packet['studies']):
            if str(first.get('PMID')) != '14717057':
                assert first == second
                continue
            for field in ('Effect Size', 'Sample Size', 'Cases', 'Effect Type', 'Quality Score', 'Quality %',
                          'Effect ID', 'Screening Record ID', 'Direct Disease', 'Direct Exposure',
                          'pool_in_disease_parent_meta_analysis', 'pool_in_exposure_parent_meta_analysis',
                          'pool_in_parent_meta_analysis', 'reconciliation_receipt'):
                assert first.get(field) == second.get(field), (entry['path'], field)
            assert second['combined_source_extraction']['evidence'] == first['combined_source_extraction']['evidence']
            if second['Direct Exposure'] == 'Arachidonic acid':
                assert [second[k] for k in ('Lower CI', 'Upper CI', 'P Value', 'SE')] == [first[k] for k in ('Lower CI', 'Upper CI', 'P Value', 'SE')]
            else:
                assert second['P Value'] == .05
                assert math.isclose(second['Lower CI'], 1., abs_tol=1e-14)
                assert math.isclose(second['Upper CI'], 1.7161, rel_tol=1e-14)
            assert authority.apply_saved_row(second) == second
        numerical = entry['numeric_pool_before'] != entry['numeric_pool_after']
        if numerical:
            headline = packet['headline']
            assert headline['n_studies'] == 1
            assert (headline['pooled_es'], headline['ci_low'], headline['ci_upp']) == (1.31, 1., 1.72)
            assert headline.get('pi_low') is None and headline.get('pi_upp') is None
            assert packet['screening_stats']['pooling_records'] == 1
            for key in ('plot_url', 'funnel_plot_url'):
                path = ROOT / packet[key].split('?', 1)[0]
                assert path.read_bytes().startswith(b'\x89PNG\r\n\x1a\n')
        else:
            assert packet.get('headline') == old.get('headline')
            assert packet.get('summary_html') == old.get('summary_html')
            assert packet.get('screening_stats') == old.get('screening_stats')
        checks.append({'path': entry['path'], 'sha256': after[entry['path']], 'numerical_result_changed': numerical,
                       'unrelated_rows_and_hierarchy_gates_unchanged': True})
    # The backend enforces every recorded parent gate after exposure election.
    # Record its exact inputs separately from the original candidate-level plan.
    from scripts.apply_pmid14717057_adjudication import numeric_pool
    for entry in plan['cache_files']:
        packet = load(ROOT / entry['path'])
        old = json.loads(subprocess.check_output(['git', 'show', plan['base_commit'] + ':' + entry['path']], cwd=ROOT))
        first, second = numeric_pool(old['studies']), numeric_pool(packet['studies'])
        assert (first != second) == (entry['numeric_pool_before'] != entry['numeric_pool_after'])
        # Every pool contains at most one of this cohort's correlated CE/PL/AA/DGLA estimates.
        assert sum(row[0] == '14717057' for row in second) <= 1
        actual_pools.append({'path': entry['path'], 'before': first, 'after': second})
    from scripts.local_screening_view import load_view
    load_view(ROOT)
    from study_selection import build_selection_flow
    flow = build_selection_flow('Coronary heart disease', 'Dihomo-gamma-linolenic acid', 'Incidence')
    assert flow['included_reports'] == 2 and flow['poolable_reports'] == 1 and flow['nonpoolable_reports'] == 1
    assert flow['complete'] is False
    assert sum(item['count'] for item in flow['nonpoolable_reasons']) == 1
    summary = {name: digest for name, digest in after.items()
               if name.startswith(view + '/Plot/') and name.endswith(('.pdf', '.png'))}
    assert all(before[name] == digest for name, digest in summary.items())
    forests = [name for name in summary if '/forest_' in name and name.endswith('.pdf')]
    assert len(forests) == 410
    result = {'decision_sha256': authority.DECISION_SHA256, 'protected_artifacts': len(before),
              'unchanged_protected_artifacts': len(before) - len(changed), 'changed_existing_artifacts': changed,
              'all_summary_figures_unchanged': len(summary), 'summary_forest_pdfs_unchanged': len(forests),
              'cache_checks': checks, 'exact_backend_pool_comparisons': actual_pools,
              'source_screening_packets_changed': 0, 'analysis_rows_added': 0,
              'prisma': {key: flow[key] for key in ('screened', 'assessed', 'included_reports', 'poolable_reports',
                  'nonpoolable_reports', 'nonpoolable_reasons', 'complete', 'notes')},
              'active_view_validated': True, 'model_calls': 0,
              'served_output_checks': verify_served_outputs(view)}
    (AUDIT / 'final_verification.json').write_text(json.dumps(result, indent=2, ensure_ascii=False) + '\n')
    print(json.dumps({key: result[key] for key in ('protected_artifacts', 'unchanged_protected_artifacts',
                                                'all_summary_figures_unchanged', 'summary_forest_pdfs_unchanged')}))


if __name__ == '__main__':
    main()
