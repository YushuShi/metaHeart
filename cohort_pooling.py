"""Connect calculation inputs, synthesized strata and displayed evidence."""
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
import math

from cohort_identity import select_latest_cohort_records

ROOT = Path(__file__).resolve().parent
_CONTEXT = ContextVar('metaheart_latest_cohort', default=None)


def record_key(row):
    def text(value):
        if value is None or isinstance(value, float) and math.isnan(value):
            return ''
        result = str(value).strip()
        return '' if result.lower() in {'', '-', 'nan', 'none', 'null', 'na', 'n/a'} else result
    effect_id = text(row.get('Effect ID')) or text(row.get('record_id'))
    if effect_id:
        return effect_id
    return '|'.join(text(row.get(field)) for field in
                    ('PMID', 'Study', 'Effect Type', 'Gender', 'Direct Exposure', 'Direct Disease'))


@contextmanager
def latest_cohort_pooling(enabled=True):
    context = {'enabled': bool(enabled)}
    token = _CONTEXT.set(context)
    try:
        yield context
    finally:
        _CONTEXT.reset(token)


def select_pooling_frame(frame, enabled=False):
    context = _CONTEXT.get()
    enabled = bool(enabled or context and context['enabled'])
    rows = frame.to_dict(orient='records')
    selected, audit = select_latest_cohort_records(rows, enabled=enabled, repo_root=ROOT, group_fields=[])
    excluded = {item['row_index']: item for item in audit['excluded']}
    keys = []
    synthesis = []
    for i, row in enumerate(rows):
        key = record_key(row)
        members = row.get('_sex_source_keys')
        source_keys = [str(x) for x in members if x] if isinstance(members, (tuple, list)) else []
        keys.append(list(dict.fromkeys([key, *source_keys])))
        if source_keys:
            synthesis.append({'row_index': i, 'record_key': key, 'source_keys': source_keys,
                              'retained': i not in excluded})
    # If legacy display identifiers collide, never mark a winning row off.
    # The full row-index audit remains unambiguous for the numerical analysis.
    winners = {key for i, ids in enumerate(keys) if i not in excluded for key in ids}
    reasons = {key: excluded[i]['reason'] for i, ids in enumerate(keys)
               if i in excluded for key in ids if key not in winners}
    audit['evaluated_record_keys'] = list(dict.fromkeys(key for ids in keys for key in ids))
    audit['excluded_record_keys'] = list(reasons)
    audit['exclusion_reasons_by_key'] = reasons
    audit['sex_syntheses'] = synthesis
    result = frame.iloc[[i for i in range(len(frame)) if i not in excluded]].copy()
    if context is not None:
        context.update(rows=selected, audit=audit)
    return result, audit


def annotate_selection(rows, audit):
    excluded = set(audit.get('excluded_record_keys', []))
    evaluated = set(audit.get('evaluated_record_keys', []))
    output = []
    for raw in rows:
        row = dict(raw)
        key = record_key(row)
        row['cohort_selection_evaluated'] = key in evaluated
        row['cohort_latest_excluded'] = key in excluded
        row.pop('cohort_selection_reason', None)
        if row['cohort_latest_excluded']:
            row['cohort_selection_reason'] = audit.get('exclusion_reasons_by_key', {}).get(
                key, 'A later publication from the same cohort was retained for this poolable comparison.')
        output.append(row)
    return output
