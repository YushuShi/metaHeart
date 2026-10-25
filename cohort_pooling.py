"""Request and offline adapters for optional latest-publication selection."""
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
    excluded = {item['row_index'] for item in audit['excluded']}
    audit['evaluated_record_keys'] = [record_key(row) for row in rows]
    audit['excluded_record_keys'] = [record_key(row) for i, row in enumerate(rows) if i in excluded]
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
            row['cohort_selection_reason'] = 'A later publication from the same cohort was retained for this poolable comparison.'
        output.append(row)
    return output
