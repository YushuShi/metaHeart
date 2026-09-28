"""Publish the narrowly scoped PMID 14717057 human adjudication offline.

No source/model screening packet is rewritten. Only the exact selected release
rows, their changed analysis, affected summary workbook rows and integrity chain
are updated. The default command writes a reviewable plan, not release assets.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import os
import subprocess
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

for _key in ('OPENBLAS_NUM_THREADS', 'OMP_NUM_THREADS', 'MKL_NUM_THREADS',
             'VECLIB_MAXIMUM_THREADS', 'NUMEXPR_NUM_THREADS'):
    os.environ[_key] = '1'
os.environ.setdefault('MPLCONFIGDIR', '/tmp/meta-selection-mpl')
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)
from scripts import pmid14717057_adjudication as adjudication

BASE_COMMIT = '07757a3644760fbfdefcc1da220aa71a98dcade6'
AUDIT = ROOT / 'evidence-revisions/2026-09-28-pmid14717057-p-values'


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load(path):
    return json.loads(path.read_text())


def write(path, data, *, compact=False):
    from scripts.monthly_evidence_update import json_compatible
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + '.tmp')
    formatting = {'sort_keys': True, 'separators': (',', ':')} if compact else {'indent': 2}
    temporary.write_text(json.dumps(json_compatible(data), ensure_ascii=False, allow_nan=False, **formatting) + '\n')
    temporary.replace(path)


def original(path):
    return json.loads(subprocess.check_output(['git', 'show', BASE_COMMIT + ':' + str(path.relative_to(ROOT))]))


def revised_rows(packet, mode):
    """Use existing election; never change unrelated rows or disease gates."""
    from scripts import subexposure_policy as policy
    from scripts.subexposure_views import pooling_candidate
    old = packet.get('studies') or []
    rows = [adjudication.apply_saved_row(row) for row in old]
    sources = defaultdict(list)
    for index, row in enumerate(rows):
        sources[row.get('Direct Exposure') or packet['exposure']].append({**row, '_curator_index': index})
    hierarchy = {name: [packet['exposure']] for name in sources if name != packet['exposure']}
    elected = policy.project_rows(sources, packet['exposure'], hierarchy, include=mode != 'no',
                                  eligible=policy.eligible_for_selection if mode is None else pooling_candidate)
    for row in elected:
        index = row['_curator_index']
        if str(row.get('PMID')) != adjudication.DECISION['pmid']:
            if row.get('subexposure_pooling_selected') != old[index].get('subexposure_pooling_selected'):
                raise ValueError('An unrelated selection would change: ' + str(row.get('PMID')))
            continue
        for key in ('subexposure_pooling_selected', 'subexposure_projection_id', 'subexposure_pooling_reason'):
            if key in row:
                rows[index][key] = row[key]
            else:
                rows[index].pop(key, None)
    return rows


def numeric_pool(rows):
    import pandas as pd
    import meta_analysis
    from scripts.subexposure_views import pooling_candidate, selected_pooling_rows
    fields = ('PMID', 'Direct Exposure', 'Direct Disease', 'Effect Type', 'Effect Size',
              'Lower CI', 'Upper CI', 'Sample Size', 'Cases', 'Gender')
    candidates = [row for row in selected_pooling_rows(rows) if pooling_candidate(row)]
    selected = meta_analysis.poolable_meta_analysis_rows(pd.DataFrame(candidates))
    return sorted([tuple(str(row.get(key)) for key in fields) for row in selected.to_dict(orient='records')])


def plan():
    from scripts.local_screening_view import load_view
    view_info = load_view(ROOT)
    view = Path(view_info['directory'])
    entries = []
    for folder, mode in ((view / 'Cached_results', None),
                         (view / 'Subexposure_views/no/Cached_results', 'no'),
                         (view / 'Subexposure_views/yes/Cached_results', 'yes')):
        for path in sorted(folder.glob('*/*_true_*.json')):
            packet = load(path)
            if not any(str(row.get('PMID')) == adjudication.DECISION['pmid'] for row in packet.get('studies', [])):
                continue
            rows = revised_rows(packet, mode)
            entries.append({'path': str(path.relative_to(ROOT)), 'mode': mode, 'before_sha256': sha(path),
                            'rows_before_sha256': adjudication.digest(packet['studies']),
                            'rows_after_sha256': adjudication.digest(rows),
                            'numeric_pool_before': numeric_pool(packet['studies']), 'numeric_pool_after': numeric_pool(rows),
                            'affected_rows': [{'before': before, 'after': after} for before, after in zip(packet['studies'], rows)
                                              if before != after]})
    if len(entries) != 40 or sum(len(item['affected_rows']) for item in entries) != 56:
        raise ValueError('The reviewed release row scope has changed.')
    result = {'version': adjudication.VERSION, 'decision_sha256': adjudication.DECISION_SHA256,
              'base_commit': BASE_COMMIT, 'view_id': view.name, 'created_at': datetime.now(timezone.utc).isoformat(),
              'cache_files': entries, 'numeric_cache_changes': sum(item['numeric_pool_before'] != item['numeric_pool_after'] for item in entries),
              'original_pointer': load(ROOT / 'data/local_screening_active.json'),
              'original_assets_sha256': sha(view / 'output_assets.json'),
              'original_coverage_sha256': sha(view / 'screening_coverage.json')}
    write(AUDIT / 'plan.json', result)
    return result


def update_caches(plan_data):
    import pandas as pd
    import meta_analysis
    from scripts.subexposure_views import pooling_candidate, selected_pooling_rows
    from scripts.reconciled_screening_apply import valid_combined_cache
    outputs = []
    numeric = []
    view = ROOT / 'data/local_screening_views' / plan_data['view_id']
    for entry in plan_data['cache_files']:
        path = ROOT / entry['path']
        packet = original(path)
        if adjudication.digest(packet['studies']) != entry['rows_before_sha256']:
            raise ValueError('Base commit source differs from reviewed plan.')
        current = load(path)
        if sha(path) != entry['before_sha256'] and current.get('p_value_adjudication_sha256') != adjudication.DECISION_SHA256:
            raise ValueError('Unreviewed concurrent cache change: ' + entry['path'])
        rows = revised_rows(packet, entry['mode'])
        if adjudication.digest(rows) != entry['rows_after_sha256']:
            raise ValueError('Effective rows differ from plan.')
        pool = [row for row in selected_pooling_rows(rows) if pooling_candidate(row)]
        stats = copy.deepcopy(packet.get('screening_stats') or {})
        if entry['numeric_pool_before'] != entry['numeric_pool_after']:
            stats['pooling_records'] = len(pool)
            if 'unique_pooling_articles' in stats:
                stats['unique_pooling_articles'] = len({str(row['PMID']) for row in pool})
            if len(pool) != 1 or str(pool[0]['PMID']) != '14717057' or packet['exposure'] != 'Dihomo-gamma-linolenic acid':
                raise ValueError('Unexpected numerical scope; only the reviewed single-study DGLA result may change.')
            namespace = 'local_screening/' + view.name
            if entry['mode']:
                namespace += '/subexposure_plots/' + entry['mode']
            result = meta_analysis.perform_meta_analysis(pd.DataFrame(pool), packet.get('disease') or packet['cancer'],
                packet['exposure'], outcome='Incidence', exclude_meta=True, df_all=pd.DataFrame(rows),
                screening_stats=stats, generate_plots=True, plot_namespace=namespace)
            if not result.get('success'):
                raise RuntimeError(str(result))
            for key in ('success', 'headline', 'summary_html', 'plot_layout_version', 'plot_url', 'funnel_plot_url', 'baujat_plot_url'):
                if key in result:
                    value = result[key]
                    if key.endswith('_url') and value:
                        value = value.split('?', 1)[0] + '?v=' + adjudication.DECISION_SHA256[:12]
                    packet[key] = value
            numeric.append({'path': entry['path'], 'before_headline': original(path).get('headline'),
                            'after_headline': packet.get('headline')})
        packet.update(studies=rows, screening_stats=stats, reconciled_cache_rows_sha256=adjudication.digest(rows),
                      p_value_adjudication_sha256=adjudication.DECISION_SHA256,
                      p_value_adjudication_version=adjudication.VERSION)
        if not valid_combined_cache(packet):
            raise ValueError('Updated cache is not sealed to its exact rows.')
        write(path, packet, compact=True)
        outputs.append({'path': entry['path'], 'sha256': sha(path)})
    write(AUDIT / 'cache_refresh.json', {'caches': outputs, 'numerical_changes': numeric})
    return outputs


def summary_payload(plan_data):
    """Refresh only the new one-study workbook entry; prove plots are unchanged."""
    from scripts import build_summary_plots as plots
    from scripts.refresh_summary_prediction_intervals import read_rows
    view = ROOT / 'data/local_screening_views' / plan_data['view_id']
    workbooks = []
    comparisons = []
    for mode in ('no', 'yes'):
        folder = view / 'Plot' / ('subexposures_' + mode)
        manifest = load(folder / 'summary_manifest.json')
        scope = manifest['scopes']['coronary_heart_disease']
        name = scope['workbooks']['combined']['filename']
        path = folder / name
        rows = read_rows(path)
        if any(row['Exposure'] == 'dihomo_gamma_linolenic_acid' for row in rows):
            raise ValueError('Workbook already contains the adjudicated result; use a verified checkpoint.')
        target = view / 'Subexposure_views' / mode / 'Cached_results/dihomo_gamma_linolenic_acid/coronary_heart_disease_incidence_true_all.json'
        row = plots.summarize_cache(target, 'Coronary heart disease', 'dihomo_gamma_linolenic_acid', False)
        if row is None or row['number studies'] != 1 or row['Pooled RR'] != 1.31:
            raise ValueError('Unexpected single-study DGLA summary.')
        updated = sorted(rows + [row], key=lambda item: item['Pooled RR'])
        for kind in ('protective', 'harmful'):
            if plots._ordered_plot_rows(rows, kind) != plots._ordered_plot_rows(updated, kind):
                raise ValueError('A summary forest requires a rebuild.')
        for kind in ('effect', 'egger'):
            if plots.heterogeneity_rows(rows, kind) != plots.heterogeneity_rows(updated, kind):
                raise ValueError('A diagnostic summary requires a rebuild.')
        comparisons.append({'mode': mode, 'disease': 'Coronary heart disease',
                            'all_forest_and_diagnostic_plot_inputs_unchanged': True,
                            'reason': 'DGLA now has one eligible study; existing forest minimum is two, effect diagnostic three and Egger diagnostic ten.',
                            'new_summary_row': row})
        workbooks.append({'path': str(path.relative_to(ROOT)), 'before_sha256': sha(path),
                          'headers': plots.COLUMNS, 'rows': [[r.get(key) for key in plots.COLUMNS] for r in updated],
                          'mode': mode, 'old_row_count': len(rows), 'new_row_count': len(updated)})
    write(AUDIT / 'workbook_payload.json', {'workbooks': workbooks, 'plot_comparisons': comparisons})
    return workbooks


def seal(plan_data):
    view = ROOT / 'data/local_screening_views' / plan_data['view_id']
    workbooks = load(AUDIT / 'workbook_payload.json')['workbooks']
    for item in workbooks:
        from scripts.refresh_summary_prediction_intervals import read_rows
        actual = [[row.get(column) for column in item['headers']] for row in read_rows(ROOT / item['path'])]
        if actual != item['rows']:
            raise ValueError('Updated workbook differs from the exact reviewed calculation payload.')
        manifest_path = (ROOT / item['path']).parent / 'summary_manifest.json'
        manifest = load(manifest_path)
        manifest['scopes']['coronary_heart_disease']['workbooks']['combined'].update(
            available=True, exposure_count=item['new_row_count'])
        manifest.update(p_value_adjudication_version=adjudication.VERSION,
                        p_value_adjudication_sha256=adjudication.DECISION_SHA256,
                        generated_at=datetime.now(timezone.utc).isoformat())
        write(manifest_path, manifest)
    receipt = {'version': adjudication.VERSION, 'decision_sha256': adjudication.DECISION_SHA256,
               'decision_path': 'data/curator_p_value_adjudications.json',
               'authority': 'human_user_adjudication', 'source_packets_modified': 0,
               'cache_files_updated': len(plan_data['cache_files']),
               'numerical_cache_changes': plan_data['numeric_cache_changes'],
               'original_coverage_sha256': plan_data['original_coverage_sha256'],
               'original_output_assets_sha256': plan_data['original_assets_sha256']}
    write(view / 'p_value_adjudication_receipt.json', receipt)
    asset_path = view / 'output_assets.json'
    coverage_path = view / 'screening_coverage.json'
    assets = load(asset_path)
    files = [path for folder in (view, ROOT / 'static/local_screening' / view.name)
             for path in folder.rglob('*') if path.is_file() and path not in {asset_path, coverage_path}]
    current_assets = {str(path.relative_to(ROOT)): sha(path) for path in sorted(files)}
    old_assets = original(asset_path)['assets']
    allowed = {item['path'] for item in plan_data['cache_files']}
    allowed.update(item['path'] for item in workbooks)
    allowed.update(str((ROOT / item['path']).parent.relative_to(ROOT) / 'summary_manifest.json') for item in workbooks)
    allowed.add(str((view / 'p_value_adjudication_receipt.json').relative_to(ROOT)))
    for item in plan_data['cache_files']:
        if item['numeric_pool_before'] != item['numeric_pool_after']:
            for field in ('plot_url', 'funnel_plot_url'):
                allowed.add(load(ROOT / item['path'])[field].split('?', 1)[0])
    changed = {name for name in set(old_assets) | set(current_assets) if old_assets.get(name) != current_assets.get(name)}
    if changed - allowed or set(old_assets) - set(current_assets):
        raise ValueError('Unreviewed asset mutation while sealing: ' + str(sorted(changed - allowed)))
    assets['assets'] = current_assets
    assets['p_value_adjudication_sha256'] = adjudication.DECISION_SHA256
    write(asset_path, assets)
    coverage = load(coverage_path)
    coverage.update(output_assets_sha256=sha(asset_path), p_value_adjudication_sha256=adjudication.DECISION_SHA256,
                    p_value_adjudication_receipt_sha256=sha(view / 'p_value_adjudication_receipt.json'),
                    updated_at=datetime.now(timezone.utc).isoformat())
    write(coverage_path, coverage)
    pointer_path = ROOT / 'data/local_screening_active.json'
    pointer = load(pointer_path)
    pointer.update(coverage_sha256=sha(coverage_path), p_value_adjudication_sha256=adjudication.DECISION_SHA256,
                   reason='Study-specific human adjudication of PMID 14717057 p-value semantics; other clinical and duplicate-population restrictions preserved.')
    write(pointer_path, pointer)
    from scripts.local_screening_view import load_view
    load_view(ROOT)
    write(AUDIT / 'seal_verification.json', {'active_view_validated': True, 'assets': len(files),
        'changed_assets': {name: current_assets[name] for name in sorted(changed)},
        'unchanged_assets': len(set(old_assets) - changed),
        'verified_workbook_sha256': {item['path']: sha(ROOT / item['path']) for item in workbooks},
        'output_assets_sha256': sha(asset_path), 'coverage_sha256': sha(coverage_path), 'pointer_sha256': sha(pointer_path)})


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--phase', choices=('plan', 'caches', 'summary-payload', 'seal'), default='plan')
    args = parser.parse_args()
    if args.phase == 'plan':
        data = plan()
        print(json.dumps({'cache_files': len(data['cache_files']), 'numeric_cache_changes': data['numeric_cache_changes']}))
    else:
        data = load(AUDIT / 'plan.json')
        if data['decision_sha256'] != adjudication.DECISION_SHA256:
            raise ValueError('Adjudication changed after planning.')
        {'caches': update_caches, 'summary-payload': summary_payload, 'seal': seal}[args.phase](data)
