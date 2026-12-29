"""Audit active summary inputs without modifying caches or making network calls.

Run from the repository root with the project interpreter. Output is JSON on
stdout. Use --details to list unresolved identities, publication decisions and
source rows, or --sex all to check three independently selected populations.
Counts are for the named scope. Never add totals across sex or measurement views.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from cohort_identity import (enrich_cohort_records, load_registry, population_key,
                             select_latest_cohort_records)
from cohort_pooling import record_key
from cvd_summary import _cached_sources, _eligible_pool_rows
from incidence_settings import normalize_settings, resolve_incidence
from population_selection import prepare_population, sex_of
from scripts.local_screening_view import load_view
from scripts.subexposure_views import view_root


def audit_context(rows, disease, exposure, baseline, *, details=False):
    """Follow the runtime's clinical, sex, then latest-publication gates."""
    eligible = enrich_cohort_records(_eligible_pool_rows(rows, disease, exposure, baseline), ROOT)
    candidates, population = prepare_population(eligible, disease, baseline)
    retained, audit = select_latest_cohort_records(candidates, group_fields=[], repo_root=ROOT)
    counts = Counter(eligible_rows=len(eligible), sex_omissions=len(population['omitted']),
                     synthesized_pairs=len(population['combined']), post_sex_rows=len(candidates),
                     retained_rows=len(retained), omitted_rows=len(audit['excluded']))
    counts.update(r['selection_method'] for r in audit['excluded'])
    by_name = defaultdict(dict)
    unresolved, violations, identifiers = [], [], defaultdict(set)
    registry = load_registry(ROOT)
    for row in retained:
        publication, names, independent = population_key(row, ROOT)
        pmid = str(row.get('PMID') or '').removesuffix('.0').strip()
        identifier = str(publication) if isinstance(publication, str) else ''
        identifier = identifier or record_key(row)
        item = {'pmid': pmid, 'record': record_key(row)}
        if not names:
            # Ambiguous records are left unmerged. Neither a shared data
            # source nor matching sample sizes prove cohort membership.
            status = registry.get(pmid, {}).get('status')
            if status not in ('not_reported', 'ambiguous'):
                status = 'unresolved'
            identifiers[status].add(identifier)
            counts[status + '_retained'] += 1
            unresolved.append(dict(item, status=status))
        else:
            counts['identified_retained'] += 1
            identifiers['identified'].add(identifier)
            for name in names:
                previous = by_name[name]
                if previous and (len(previous) != 1 or identifier not in previous or
                                 not independent or '' in previous[identifier] or
                                 independent in previous[identifier]):
                    violations.append(dict(item, cohort=name, issue='repeated cohort'))
                previous.setdefault(identifier, set()).add(independent)
        if (baseline['sex'] in ('female','male') and sex_of(row) in ('female','male')
                and sex_of(row) != baseline['sex']):
            violations.append(dict(item, issue='opposite sex'))
    counts['violations'] = len(violations)
    expected = len(eligible) - counts['sex_omissions'] - counts['synthesized_pairs']
    if expected != len(candidates) or len(candidates) != len(retained) + counts['omitted_rows']:
        raise ValueError(f'Candidate accounting failed for {disease} / {exposure} / {baseline["sex"]}')
    result = {'disease': disease, 'exposure': exposure, 'counts': dict(counts),
              'violations': violations}
    if details:
        result.update(unresolved=unresolved, omitted=audit['excluded'],
                      sex_omissions=population['omitted'],
                      retained=[{'pmid': str(row.get('PMID', '')), 'record': record_key(row),
                                 'cohorts': list(population_key(row, ROOT)[1]),
                                 'sources': row.get('_sex_source_keys', [record_key(row)])}
                                for row in retained])
    return result, identifiers


def audit_selection(sources, settings, measurement, details=False):
    counts, ids = Counter(), defaultdict(set)
    contexts, problems, baselines = [], [], {}
    for source in sources:
        disease = source['disease']
        if disease not in baselines:
            baselines[disease] = resolve_incidence(disease, settings)
        check, identifiers = audit_context(source[measurement], disease, source['exposure'],
                                           baselines[disease], details=details)
        if not check['counts']['eligible_rows']:
            continue
        counts.update(check['counts'])
        counts['contexts'] += 1
        if check['counts']['omitted_rows']:
            counts['contexts_with_omissions'] += 1
        if details:
            contexts.append(dict(check, source=source['source']))
        if check['violations']:
            problems.append(check)
        for status, keys in identifiers.items():
            ids[status].update(keys)
    result = {'settings': settings, 'measurement': measurement, 'totals': dict(counts),
              'publication_ids_by_status': {k:sorted(v) for k,v in sorted(ids.items())},
              'violations': problems}
    if details:
        result['contexts'] = contexts
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--sex', choices=('both', 'male', 'female', 'all'), default='both')
    parser.add_argument('--measurement', choices=('combined','dietary'), default='combined')
    parser.add_argument('--subexposures', choices=('yes','no'), default='yes')
    parser.add_argument('--preprints', action='store_true')
    parser.add_argument('--details', action='store_true')
    args = parser.parse_args()
    pointer = json.loads((ROOT/'data/local_screening_active.json').read_bytes())
    active = load_view(ROOT, selection=pointer)
    cache = view_root(active['cache_root'], args.subexposures == 'yes')
    sources = _cached_sources(str(cache), args.subexposures, (), args.preprints)
    if not sources:
        raise RuntimeError(f'No active summary sources found in {cache}')
    sexes = ('both','male','female') if args.sex == 'all' else (args.sex,)
    reports = [audit_selection(sources, normalize_settings({'sex': sex, 'include_preprints': args.preprints}),
                               args.measurement, args.details) for sex in sexes]
    output = {'view':pointer['view_id'], 'screening_coverage_sha256':pointer['coverage_sha256'],
              'cohort_registry_sha256':hashlib.sha256((ROOT/'data/cohort_registry.json').read_bytes()).hexdigest(),
              'subexposures':args.subexposures, 'scope':'Active CVD summary inputs, before statistical combination',
              'limitations':'Unidentified and ambiguous cohorts may overlap. Publication ID lists can overlap across contexts.',
              'reports':reports}
    print(json.dumps(output, ensure_ascii=False, indent=2, allow_nan=False))
    return int(any(r['violations'] for r in reports))


if __name__ == '__main__':
    raise SystemExit(main())
