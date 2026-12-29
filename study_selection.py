"""Read-only publication-level study selection from released screening evidence.

Never infer search retrieval counts from cache screening_stats: those counters
may describe an entire campaign rather than this disease/exposure/outcome.
"""
from collections import Counter, defaultdict
from functools import lru_cache
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent
RETAINED = {'INCLUDE_META', 'ELIGIBLE_NOT_POOLABLE', 'ELIGIBLE_SUBTYPE_REVIEW'}
REASON_LABELS = {
    'S2-REVIEW': 'Publication is a review or meta-analysis',
    'S2-NONPRIMARY': 'Not an eligible primary study',
    'S2-ANIMAL': 'Animal, laboratory, or preclinical study',
    'S2-EXPOSURE-MISMATCH': 'Exposure outside the review scope',
    'S2-COMPOUND': 'Target exposure inseparable from a mixture',
    'S2-DISEASE-MISMATCH': 'Disease outside the review scope',
    'S2-CANCER-MISMATCH': 'Disease outside the review scope',
    'S2-WRONG-OUTCOME': 'Outcome outside the review scope',
    'S2-POSTDIAGNOSIS': 'Exposure assessed only after diagnosis',
    'S2-MENDELIAN-RANDOMIZATION': 'Mendelian randomization or genetic instruments',
    'S2-GENOTYPE-INTERACTION': 'Genotype-specific effect or gene–exposure interaction',
    'S2-GENETIC-FOCUS': 'Genetic focus without a population-wide exposure estimate',
    'S2-DIAGNOSTIC-MECHANISTIC': 'Diagnostic or mechanistic research',
    'S2-NO-TARGET-ESTIMATE': 'No separable target estimate',
    'S2-DUPLICATE': 'Duplicate or overlapping analysis at eligibility review',
}


def _signature(path):
    stat = path.stat()
    return str(path), stat.st_mtime_ns, stat.st_size


def _read(path):
    raw = path.read_bytes()
    return json.loads(raw), {'path': str(path.relative_to(ROOT)), 'sha256': hashlib.sha256(raw).hexdigest()}


def _context(row):
    return (str(row.get('disease') or row.get('cancer') or '').casefold(),
            row.get('exposure'), row.get('endpoint') or row.get('outcome') or 'Incidence')


def _index(rows):
    result = defaultdict(list)
    for row in rows:
        result[_context(row)].append(row)
    return dict(result)


def _compact(row):
    return {key: row[key] for key in ('context_id', 'pmid', 'exposure', 'disease', 'cancer',
            'endpoint', 'outcome', 'decision', 'final_status', 'exclusion_code',
            'reason', 'manual_review_pending', 'requires_key_review', *POOLING_REASON_FIELDS) if key in row}


POOLING_REASON_FIELDS = ('subexposure_pooling_reason', 'pooling_exclusion_reason',
                         'manual_pooling_reason', 'display_only_reason',
                         'reconciliation_hold_reason')
UNKNOWN_POOLING_REASON = 'Specific pooling reason not recorded'


def _row_pooling_reasons(row):
    """Use recorded exclusion explanations; never infer one from missing values."""
    values = [row.get(field) for field in POOLING_REASON_FIELDS]
    if row.get('final_status') == 'ELIGIBLE_NOT_POOLABLE':
        values.append(row.get('reason'))
    labels = set()
    for value in values:
        if not isinstance(value, str) or not value.strip():
            continue
        text = value.strip().casefold()
        if 'another exposure estimate' in text and 'counting' in text:
            labels.add('Another estimate selected to avoid counting the same population twice')
        elif 'invalid_or_missing_pmid_pmcid' in text:
            labels.add('Missing or invalid publication identifiers')
        elif 'no_verified_substantive_full_text' in text:
            labels.add('Verified full text unavailable')
        elif 'full text was indicated but no pmcid was available' in text:
            labels.add('Full text indicated but no PMCID available')
        elif 'did not resolve all disputed fields' in text:
            labels.add('Disputed evidence unresolved after full-text review')
        elif 'conflicting jbi quality' in text:
            labels.add('Conflicting quality assessments awaiting manual review')
        elif ('quantitative inputs remain incomplete' in text
              or 'neither pipeline supplies a complete eligible estimate' in text
              or any(term in text for term in ('missing effect size', 'missing numeric effect',
                  'no separable numeric estimate', 'missing required quantitative',
                  'incomplete quantitative'))):
            labels.add('Required quantitative estimate incomplete')
        elif any(term in text for term in ('not poolable because',
                 'cannot be pooled', 'ineligible for pooling because', 'excluded from pooling because')):
            # Keep a specific saved explanation verbatim when no concise mapping
            # exists. Generic nonpoolable statuses and positive inclusion prose
            # are not specific explanations and remain explicitly unknown.
            labels.add(value.strip())
    if row.get('manual_review_pending') is True or row.get('requires_key_review') is True:
        labels.add('Awaiting manual review')
    return labels


def _nonpoolable_reasons(pmids, saved_reasons=None, final_rows=()):
    """Assign every retained, unpooled publication exactly one reason group."""
    by_pmid = defaultdict(set)
    for pmid, reasons in (saved_reasons or {}).items():
        by_pmid[str(pmid)].update(reasons)
    for row in final_rows:
        if row.get('final_status') in RETAINED:
            by_pmid[str(row.get('pmid') or '')].update(_row_pooling_reasons(row))
    counts = Counter()
    for pmid in pmids:
        reasons = sorted(by_pmid[str(pmid)])
        label = (UNKNOWN_POOLING_REASON if not reasons else reasons[0] if len(reasons) == 1
                 else 'Multiple recorded reasons: ' + '; '.join(reasons))
        counts[label] += 1
    return [{'label': label, 'count': count} for label, count in
            sorted(counts.items(), key=lambda item: (-item[1], item[0]))]


def _report_counts(first, final, saved_pmids, pooled_pmids, saved_reasons=None):
    """Partition unique PMIDs; unresolved evidence is never an exclusion."""
    contexts = {}
    for row in first:
        cid = row.get('context_id')
        pmid = str(row.get('pmid') or '').strip()
        if not cid or cid in contexts or not pmid or row.get('decision') not in {'PASS', 'FAIL'}:
            raise ValueError('First-screen ledger has missing, duplicate, or unresolved decisions.')
        contexts[cid] = row
    screened = {str(row['pmid']) for row in first}
    assessed = {str(row['pmid']) for row in first if row['decision'] == 'PASS'}
    pool = set(pooled_pmids)
    saved = set(saved_pmids)
    if not pool <= saved:
        raise ValueError('Current pooling reports do not match the saved evidence.')
    result = dict(screened=len(screened) if first else None,
                  screening_excluded=len(screened - assessed) if first else None,
                  assessed=len(assessed) if first else None,
                  eligibility_excluded=None, pending_reports=None,
                  included_reports=len(saved), poolable_reports=len(pool),
                  nonpoolable_reports=len(saved - pool), reasons=[], complete=False,
                  nonpoolable_reasons=_nonpoolable_reasons(saved - pool, saved_reasons))
    if final is None or not first:
        return result
    final_by_pmid = defaultdict(list)
    resolved = set()
    for row in final:
        prior = contexts.get(row.get('context_id'))
        if not prior or str(prior['pmid']) != str(row.get('pmid')):
            raise ValueError('Eligibility ledger does not match the selected first-screen cohort.')
        status = row.get('final_status')
        if prior['decision'] == 'FAIL':
            if status != 'EXCLUDE':
                raise ValueError('Retained report did not pass initial screening.')
            continue
        if status in RETAINED | {'EXCLUDE'}:
            resolved.add(row['context_id'])
        final_by_pmid[str(row['pmid'])].append(row)
    retained = {pmid for pmid, rows in final_by_pmid.items()
                if any(row.get('final_status') in RETAINED for row in rows)}
    if not pool <= retained:
        raise ValueError('Current pool includes reports absent from the eligibility ledger.')
    unresolved = {str(row['pmid']) for cid, row in contexts.items()
                  if row['decision'] == 'PASS' and cid not in resolved}
    pending = (unresolved | {pmid for pmid, rows in final_by_pmid.items()
               if any(row.get('final_status') not in RETAINED | {'EXCLUDE'} for row in rows)}) - retained
    excluded = assessed - retained - pending
    reasons = Counter()
    for pmid in excluded:
        codes = {row.get('exclusion_code') or 'UNSPECIFIED' for row in final_by_pmid[pmid]}
        label = ('Multiple recorded exclusion criteria' if len(codes) > 1 else
                 REASON_LABELS.get(next(iter(codes)), 'Other recorded eligibility criterion'))
        reasons[label] += 1
    result.update(eligibility_excluded=len(excluded), pending_reports=len(pending),
                  included_reports=len(retained), nonpoolable_reports=len(retained - pool),
                  reasons=[{'label': label, 'count': n} for label, n in sorted(reasons.items(), key=lambda v: (-v[1], v[0]))],
                  complete=not pending,
                  nonpoolable_reasons=_nonpoolable_reasons(retained - pool, saved_reasons, final))
    return result


@lru_cache(maxsize=3)
def _saved_catalog(signatures):
    catalog = {}
    for path, _mtime, _size in signatures:
        packet, provenance = _read(Path(path))
        if packet.get('canonical_track') != 'combined':
            continue
        disease = packet.get('disease') or packet.get('cancer')
        exposure = packet.get('exposure')
        outcome = packet.get('endpoint') or packet.get('outcome') or 'Incidence'
        if not disease or not exposure:
            continue
        rows = packet.get('studies') or []
        saved = {str(row['PMID']).strip() for row in rows if str(row.get('PMID') or '').strip()}
        pool = {str(row['PMID']).strip() for row in rows if str(row.get('PMID') or '').strip()
                and row.get('subexposure_pooling_selected') is True
                and row.get('disease_hierarchy_pooling_selected') is not False
                and row.get('disease_scope_pooling_selected') is not False
                and row.get('pool_in_disease_parent_meta_analysis') is not False
                and row.get('display_only') is not True} if packet.get('headline') else set()
        saved_reasons = defaultdict(set)
        for row in rows:
            if str(row.get('PMID') or '').strip():
                saved_reasons[str(row['PMID']).strip()].update(_row_pooling_reasons(row))
        catalog[(disease, exposure, outcome)] = {'saved': saved, 'pool': pool,
            'nonpoolable_reasons_by_pmid': dict(saved_reasons), 'provenance': provenance}
    return catalog


def selection_catalog():
    config = _configuration()
    signatures = tuple(_signature(path) for path in sorted(config['cache_root'].glob('*/*_true_core.json')))
    entries = _saved_catalog(signatures)
    catalog = {}
    for disease, exposure, outcome in sorted(entries, key=lambda key: tuple(v.casefold() for v in key)):
        catalog.setdefault(disease, {}).setdefault(exposure, []).append(outcome)
    return catalog


def _scope_diseases(disease, scopes):
    chosen = next((key for key, scope in scopes.items() if scope['disease'] == disease), None)
    result = {disease.casefold()}
    if chosen is None:
        return result
    queue = [chosen]
    seen = set()
    while queue:
        key = queue.pop()
        if key in seen:
            continue
        seen.add(key)
        scope = scopes.get(key, {})
        result.add(str(scope.get('disease') or key).casefold())
        for child in scope.get('children', []):
            child_key = child if child in scopes else next((k for k, s in scopes.items() if s['disease'] == child), None)
            if child_key:
                queue.append(child_key)
    return result


@lru_cache(maxsize=2)
def _reviewed_pool(signature, expected):
    """Use the direct-view selections after population and cohort checks."""
    bundle, provenance = _read(Path(signature[0]))
    if provenance['sha256'] != expected or bundle['include_subexposures'] != 'no':
        raise ValueError('Direct pooled publication ledger changed.')
    return {pair['combined']['source_cache']: set(pair['combined']['evidence_pmids'])
            for pair in bundle['results'] if pair.get('combined')}, provenance


def build_selection_flow(disease=None, exposure=None, outcome=None, scopes=None):
    config = _configuration()
    catalog = selection_catalog()
    if not catalog:
        return {'available': False, 'catalog': {}, 'notes': ['No current saved selection evidence is available.']}
    selected_disease = disease or next(iter(catalog))
    if selected_disease not in catalog:
        raise ValueError('Choose a disease scope from the study-selection list.')
    exposures = catalog[selected_disease]
    selected_exposure = exposure or ('Vitamin D' if 'Vitamin D' in exposures else next(iter(exposures)))
    if selected_exposure not in exposures:
        raise ValueError('Choose an exposure available for this disease scope.')
    outcomes = exposures[selected_exposure]
    selected_outcome = outcome or ('Incidence' if 'Incidence' in outcomes else outcomes[0])
    if selected_outcome not in outcomes:
        raise ValueError('Choose an outcome available for this disease and exposure.')
    signatures = tuple(_signature(path) for path in sorted(config['cache_root'].glob('*/*_true_core.json')))
    saved = _saved_catalog(signatures)[(selected_disease, selected_exposure, selected_outcome)]
    notes = list(config['notes'])
    provenance = [saved['provenance']]
    release = config.get('coverage', {}).get('r3_release')
    if release:
        path = config['cache_root'].parents[2] / 'r3_2026-12-28_pooled_no.json'
        selections, receipt = _reviewed_pool(_signature(path), release['no']['sha256'])
        source = provenance[0]['path'].removesuffix('_core.json') + '_all.json'
        saved = {**saved, 'pool': selections.get(source, set())}
        provenance.append(receipt)
    first, final = [], None
    diseases = _scope_diseases(selected_disease, scopes or {})
    try:
        audit = _audit(config)
        provenance.extend(audit['provenance'])
        for name in diseases:
            key = (name, selected_exposure, selected_outcome)
            first.extend(audit['first'].get(key, []))
        if audit['final'] is not None:
            ids = {row['context_id'] for row in first}
            final = [row for name in diseases for row in audit['final'].get((name, selected_exposure, selected_outcome), [])
                     if row['context_id'] in ids]
        counts = _report_counts(first, final, saved['saved'], saved['pool'], saved['nonpoolable_reasons_by_pmid'])
    except (OSError, ValueError, KeyError, TypeError) as exc:
        counts = _report_counts([], None, saved['saved'], saved['pool'], saved['nonpoolable_reasons_by_pmid'])
        notes.append('The screening ledger cannot be reconciled with this saved view. Earlier-stage counts are unavailable; saved evidence counts remain visible.')
    if counts['eligibility_excluded'] is None:
        notes.append('A complete publication-level eligibility ledger linked to the current saved view is unavailable. Exclusions and unresolved reports after detailed assessment are not estimated from the difference between screening and saved evidence counts.')
    notes.append('This flow uses direct exposures, with disease descendants included where the selected scope groups them. Counts describe the saved default analysis, before any interactive analysis filters.')
    return dict(available=True, catalog=catalog, disease=selected_disease, exposure=selected_exposure,
                outcome=selected_outcome, exposures=list(exposures), outcomes=outcomes,
                notes=notes, provenance=provenance, **counts)


def _configuration():
    pointer_path = ROOT / 'data/local_screening_active.json'
    pointer = json.loads(pointer_path.read_text())
    view = str(pointer['view_id'])
    directory = ROOT / 'data/local_screening_views' / view
    if directory.resolve().parent != (ROOT / 'data/local_screening_views').resolve():
        raise ValueError('Invalid active screening view.')
    coverage, provenance = _read(directory / 'screening_coverage.json')
    if provenance['sha256'] != pointer['coverage_sha256']:
        raise ValueError('The active screening coverage receipt has changed.')
    return {'cache_root': directory / 'Subexposure_views/no/Cached_results',
            'coverage': coverage, 'coverage_provenance': provenance,
            'first_path': ROOT / 'data/monthly_updates/all_history_through_2026-09-02/chatgpt_first_screen.json',
            'notes': ['Screening incomplete. ' + coverage['notice']]}


@lru_cache(maxsize=2)
def _heart_first(signature):
    packet, provenance = _read(Path(signature[0]))
    rows = [_compact(row) for row in packet['results']]
    return {'first': _index(rows), 'final': None, 'provenance': [provenance],
            'contexts': len(rows), 'passes': sum(row['decision'] == 'PASS' for row in rows)}


def _audit(config):
    audit = _heart_first(_signature(config['first_path']))
    coverage = config['coverage']
    if (audit['contexts'] != coverage['original_r1_contexts']
            or audit['passes'] != coverage['original_r1_pass_contexts']):
        raise ValueError('First-screen coverage no longer matches the active release.')
    return {**audit, 'provenance': audit['provenance'] + [config['coverage_provenance']]}
