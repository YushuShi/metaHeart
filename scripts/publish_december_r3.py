"""Materialize the reviewed December 2026 journal evidence in the selected view.

Run with the ledger on a clean checkout of its base snapshot, with the release
code installed. Original full text and model packets are never published.
The ledger records the source hashes and the quantitative decisions in reported
orientation. The study mapper applies reciprocal contrasts exactly once.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import shutil
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import cvd_summary as summary
from incidence_settings import normalize_settings, resolve_incidence
from scripts import monthly_evidence_update as monthly
from scripts import subexposure_views as views
from scripts.local_screening_view import load_view, refresh_asset_receipts
from scripts.provisional_chatgpt import decisions
from scripts.reconciled_screening_apply import valid_combined_cache
from scripts.subexposure_policy import key

REVIEW = 'r3_2026-12-28'
BASE = 'dc5791c642d51ff24bfb0101b04be7541531a44bfd87fa38abad40054d9e1afb'


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def encode(data, indent=None):
    return (json.dumps(data, ensure_ascii=False, sort_keys=True, indent=indent,
                       allow_nan=False) + '\n').encode()


def digest(data):
    return sha(json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(',', ':'),
                          allow_nan=False).encode())


def check_ledger(ledger):
    if ledger['base_coverage_sha256'] != BASE or ledger['version'] != 1:
        raise ValueError('Different R3 input snapshot')
    records = ledger['contexts']
    counts = Counter(r['history'] for r in records.values())
    if counts != {'R3': 1452, 'Previous': 177, 'Both': 51}:
        raise ValueError(f'Incomplete R3 coverage {counts}')
    if {k for k, r in records.items() if r['status'] == 'original_chatgpt'} != set(decisions()):
        raise ValueError('Original provisional decisions changed')
    for cid, review in records.items():
        if review['status'] not in ('include', 'display', 'hold', 'exclude', 'original_chatgpt'):
            raise ValueError(f'Unresolved status {cid}')
        if (review['history'] != 'Previous' and
                set(review.get('reviews_sha256', {})) != {'haiku', 'luna'}):
            raise ValueError(f'Missing reviewer pair {cid}')
        if review['recommendation'] == 'paper conflict':
            if not (review.get('paper_conflict') and review.get('provisional')):
                raise ValueError(f'Unmarked provisional conflict {cid}')
        if review['status'] == 'include':
            if not review['effects']:
                raise ValueError(f'No estimate {cid}')
            for effect in review['effects']:
                if effect.get('display_only'):
                    continue
                e = effect['extraction']
                if (effect['jbi']['grade'] not in ('Good', 'Moderate')
                        or e['effect_type'] not in ('HR', 'RR', 'IRR', 'OR')
                        or not (0 < e['ci_lower'] <= e['effect_size'] <= e['ci_upper']
                                and e['ci_lower'] < e['ci_upper'])
                        or e['ci_confidence_level'] != 95):
                    raise ValueError(f'Invalid selected interval {cid}')
                if e.get('ci_imputed'):
                    from scripts.relaxed_poolability import exact_two_sided_wald_p
                    if not exact_two_sided_wald_p(e):
                        raise ValueError(f'Unverified Wald interval {cid}')
    return records


def study_rows(cid, review):
    pmid, exposure, disease = cid.split('|')
    if review['status'] in ('exclude', 'original_chatgpt'):
        return
    article = dict(review['article'], pmid=pmid, exposure=exposure, cancer=disease,
                   outcome='Incidence', context_id=cid)
    pair_sexes = defaultdict(set)
    for estimate in review['effects']:
        if not estimate.get('display_only'):
            pair_sexes[estimate.get('independent_population_id')].add(estimate['extraction'].get('gender'))
    for index, item in enumerate(review['effects'] or [{}]):
        e = item.get('extraction', {})
        held = review['status'] != 'include' or bool(item.get('display_only'))
        source = item.get('source') or 'adjudication'
        if review.get('chatgpt_arm'):
            source = 'chatgpt'
        receipt = dict(kind=REVIEW, selected_track=source, decision_sha256=digest(review))
        record = dict(article, extraction=e, jbi=item.get('jbi', {}))
        for target in monthly.evidence_hierarchy_projections(record):
            row = monthly.study_row(target)
            row.update(context_id=cid, canonical_track='combined', combined_source=source,
                       combined_source_estimate_index=index, combined_source_extraction=e,
                       publication_date=article.get('published_date'),
                       reconciliation_receipt=receipt, manual_review_pending=False,
                       final_status='ELIGIBLE_NOT_POOLABLE' if held else 'INCLUDE_META',
                       display_only=held, scientific_pooling_eligible=not held,
                       policy_poolable=not held, manual_poolable=not held,
                       manual_pooling_eligible=not held,
                       r3_review={'date': '2026-12-28', 'recommendation': review['recommendation'],
                                  'history': review['history'], 'status': review['status']})
            row['Effect ID'] = 'r3:' + digest([cid, index, e])[:24]
            row['Screening Record ID'] = f'{cid}#r3-estimate={index + 1}'
            row['Primary Estimate'] = not held
            if e.get('cases') is not None:
                row['Cases'] = int(e['cases'])
            for field in ('stratum', 'independent_population_id'):
                if item.get(field):
                    row[field] = item[field]
            # A reviewed matched contrast can have different category cutoffs
            # or wording for men and women. Preserve the literal labels as well.
            if (e.get('gender') in ('male', 'female') and
                    {'male', 'female'} <= pair_sexes[item.get('independent_population_id')]):
                row['r3_matched_contrast'] = digest([cid, item.get('independent_population_id')])
            if review.get('cohorts'):
                row['cohort_names'] = review['cohorts']['names']
            if review.get('sex_cohorts'):
                row['r3_sex_cohorts'] = review['sex_cohorts']
            if review.get('sample_size_note'):
                row['r3_review']['sample_size_note'] = review['sample_size_note']
            if review.get('paper_conflict'):
                row['paper_conflict'] = review['paper_conflict']
            if review.get('provisional'):
                row['provisional_chatgpt'] = {'context': cid, 'status': 'provisional',
                                              'basis': 'article conflict', 'arm': review.get('chatgpt_arm', 'Luna')}
            if held:
                reason = item.get('hold_reason') or review['reason']
                row.update(pooling_exclusion_reason=reason, display_only_reason=reason,
                           subexposure_pooling_selected=False)
            else:
                row.pop('pooling_exclusion_reason', None)
            yield (target['exposure'], target['cancer']), row


def write_packet(stage, folder, scope, rows, template, mode, review_hash, settings):
    exposure, disease = scope
    relative = folder.relative_to(ROOT)
    name = relative / key(exposure) / (key(disease) + '_incidence_true_all.json')
    out = stage / name
    out.parent.mkdir(parents=True, exist_ok=True)
    baseline = resolve_incidence(disease, settings)
    source = {'filename': str(name), 'sha256': digest(rows)}
    estimate = summary._pooled_estimate(summary._selected_records(rows), disease, exposure, baseline, source, True)
    headline = None
    if estimate:
        headline = {k: estimate[v] for k, v in {
            'pooled_es': 'rr', 'ci_low': 'ci_low', 'ci_upp': 'ci_high',
            'pi_low': 'pi_low', 'pi_upp': 'pi_high', 'i2': 'i2', 'eggers_p': 'egger_p',
            'n_studies': 'n_studies', 'total_n': 'total_n', 'total_cases': 'total_cases',
            'baseline_risk': 'baseline_risk', 'baseline_risk_percent': 'baseline_risk_percent'
        }.items()}
    packet = {k: template[k] for k in ('reconciliation_manifest', 'reconciliation_manifest_sha256',
                                       'screening_models_by_track', 'screening_input_digests_by_track')
              if k in template}
    packet.update(canonical_track='combined', exposure=exposure, cancer=disease, disease=disease,
                  outcome='Incidence', studies=rows, success=True, headline=headline,
                  plot_url=None, funnel_plot_url=None, baujat_plot_url=None,
                  summary_html='<p>See the current analysis for the selected population.</p>' if estimate
                  else '<p>No estimates meet the current pooling criteria.</p>',
                  reconciled_cache_rows_sha256=source['sha256'], r3_ledger_sha256=review_hash,
                  screening_stats={'display_records': len(rows), 'pooling_records': estimate['n_selected'] if estimate else 0,
                                   'unique_display_articles': len({r['PMID'] for r in rows}),
                                   'unique_pooling_articles': estimate['n_studies'] if estimate else 0})
    if mode:
        packet.update(include_subexposures=mode, subexposure_policy_version=views.VERSION,
                      subexposure_plots_generated=False)
    blob = encode(packet)
    out.write_bytes(blob)
    out.with_name(out.name.replace('_all.json', '_core.json')).write_bytes(blob)


def materialize(directory, ledger_path, stage):
    ledger = json.loads(ledger_path.read_bytes())
    records = check_ledger(ledger)
    review_hash = sha(ledger_path.read_bytes())
    cache = directory / 'Cached_results'
    hierarchy = views.hierarchy_for(cache)
    settings = normalize_settings({})
    changed, additions, direct = set(), defaultdict(list), {}
    templates = {}
    for cid, decision in records.items():
        for scope, row in study_rows(cid, decision):
            additions[scope].append(row)
            changed.add(scope)
    print('Mapped reviews', len(records), 'scopes with reviewed evidence', len(changed), flush=True)
    for path in sorted(cache.glob('*/*_incidence_true_core.json')):
        packet = json.loads(path.read_bytes())
        if not valid_combined_cache(packet):
            raise ValueError('Invalid original packet ' + str(path))
        scope = (packet['exposure'], packet['disease'])
        templates[scope] = {k: v for k, v in packet.items() if k.startswith(('screening_models_', 'screening_input_', 'reconciliation_manifest'))}
        saved = []
        for row in packet['studies']:
            cid = row.get('context_id')
            if cid in records and records[cid]['status'] != 'original_chatgpt':
                changed.add(scope)
                if any(row.get(k) for k in ('clinical_hold', 'operational_hold', 'clinical_exclusion',
                                             'scientific_hold', 'manual_review_required')):
                    raise ValueError('Independent hold requires preservation ' + cid)
            elif row.get('Direct Exposure', scope[0]) == scope[0]:
                saved.append(row)
        direct[scope] = saved
    for scope, rows in additions.items():
        direct.setdefault(scope, []).extend(r for r in rows if r['Direct Exposure'] == scope[0])
    # Include transitive parents even for an exclusion that removed the last child.
    for exp, disease in list(changed):
        changed.update((p, disease) for p in monthly.inherited_exposures(exp))
    if len({x['reconciliation_manifest_sha256'] for x in templates.values()}) != 1:
        raise ValueError('Mixed parent reconciliation manifests')
    print('Refreshing', len(changed), 'source groups and their hierarchy views', flush=True)
    for n, scope in enumerate(sorted(changed)):
        exp, disease = scope
        packet = templates.get(scope, next(iter(templates.values())))
        if key(exp) not in summary.exposure_labels():
            raise ValueError('Unregistered exposure ' + exp)
        sources = {name: direct[(name, disease)] for name in [exp] + views.descendants(exp, hierarchy)
                   if (name, disease) in direct}
        for mode in ('yes', 'no'):
            folder = views.view_root(cache, mode == 'yes')
            rows = views.projection(sources, exp, hierarchy, mode == 'yes')
            write_packet(stage, folder, scope, rows, packet, mode, review_hash, settings)
            if mode == 'yes':
                write_packet(stage, cache, scope, rows, packet, None, review_hash, settings)
        if n % 100 == 0:
            print('Rebuilt', n, exp, disease, flush=True)
    dest = stage / directory.relative_to(ROOT)
    shutil.copyfile(ledger_path, dest / (REVIEW + '.json'))
    return dest


def install(ledger_path, stage, timestamp):
    pointer = ROOT / 'data/local_screening_active.json'
    selection = json.loads(pointer.read_bytes())
    if selection['coverage_sha256'] != BASE:
        raise ValueError('Build from the unmodified base snapshot')
    view = load_view(ROOT, selection=selection)
    directory = Path(view['directory'])
    coverage_path = directory / 'screening_coverage.json'
    new = materialize(directory, ledger_path, stage)
    shutil.copyfile(coverage_path, directory / 'pre_r3_screening_coverage.json')
    shutil.copytree(new, directory, dirs_exist_ok=True)
    ledger = json.loads(ledger_path.read_bytes())
    records = ledger['contexts']
    audit = {'review_date': ledger['review_date'], 'ledger_sha256': sha(ledger_path.read_bytes()),
             'paired_contexts': sum(r['history'] != 'Previous' for r in records.values()),
             'paired_papers': len({k.split('|')[0] for k,r in records.items() if r['history'] != 'Previous'}),
             'dispositions': dict(Counter(r['status'] for r in records.values())),
             'conflict_flags': sum(bool(r.get('paper_conflict')) for r in records.values()),
             'provisional_conflicts': sum(r['recommendation']=='paper conflict' for r in records.values()),
             'original_provisional': len(decisions()), 'previous_only': 177, 'distinct_contexts': len(records)}
    for mode in ('yes', 'no'):
        payload = summary.load_snapshot(directory/'Plot', directory/'Plot'/('subexposures_'+mode)/'cohort_latest'/'summary_manifest.json',
                                        directory/'Cached_results', mode=='yes', {})
        # Omit working-directory and mtime dependent cache keys.
        result = {'settings':payload['analysis_settings'], 'include_subexposures':mode,
                  'results':payload['results'], 'sources':payload['sources']}
        path = directory / f'{REVIEW}_pooled_{mode}.json'
        path.write_bytes(encode(result))
        audit[mode] = {'groups':len(payload['results']), 'sha256':sha(path.read_bytes())}
    refresh_asset_receipts(ROOT)
    coverage = json.loads(coverage_path.read_bytes())
    coverage.update(r3_release=audit, updated_at=timestamp, prior_coverage_sha256=BASE,
                    notice='Includes the December 28 journal reviews. Missing evidence and ineligible estimates remain outside pooled results.')
    coverage_path.write_bytes(encode(coverage, 2))
    selection.update(coverage_sha256=sha(coverage_path.read_bytes()),
                     reason='December journal R3 reviews and reconciled earlier decisions, including provisional ChatGPT selections.')
    pointer.write_bytes(encode(selection, 2))
    load_view(ROOT)
    print(json.dumps(audit, indent=2),flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('ledger', type=Path)
    parser.add_argument('--timestamp', default=datetime.now(timezone.utc).isoformat())
    args = parser.parse_args()
    from tempfile import TemporaryDirectory
    with TemporaryDirectory() as stage:
        install(args.ledger.resolve(), Path(stage), args.timestamp)
