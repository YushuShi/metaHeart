"""Request-local quantitative preparation shared by web and offline analyses."""
from collections.abc import Mapping
import math

from population_selection import first, text
from scripts.provisional_chatgpt import apply_decision
from scripts.relaxed_poolability import wald_ci_from_extraction
from scripts.subexposure_policy import restore_projection_candidates

CI_FIELDS = ('ci_method', 'ci_source_p_value', 'ci_imputed', 'ci_confidence_level',
             'ci_source_p_value_role', 'p_value_method', 'p_value_reported_as',
             'p_value_relation', 'p_value_test', 'p_value_is_exact',
             'p_value_targets_selected_estimate','wald_inputs_same_estimate',
             'p_value_is_two_sided_wald','p_value_is_two_sided','p_value_is_wald',
             'p_value_imputed', 'p_value_kind', 'p_value_type', 'p_value_sidedness')


def prepare_interval(original):
    """Complete both missing bounds only for an exact, matched two-sided Wald test."""
    row = dict(original)
    if text(row.get('Lower CI')) or text(row.get('Upper CI')):
        return row
    source = row.get('combined_source_extraction')
    source = source if isinstance(source, Mapping) else {}
    effect = first(row,'Effect Size','effect_size')
    kind = first(row,'Effect Type','effect_type')
    if not text(effect) or not text(kind):
        return row
    if source:
        # Do not borrow an article P for an edited/reoriented effect or replace
        # a reported CI that has been removed in the interactive editor.
        if text(source.get('ci_lower')) or text(source.get('ci_upper')):
            return row
        try:
            if not math.isclose(float(source['effect_size']),float(effect),rel_tol=1e-10):
                return row
        except (TypeError, ValueError, KeyError):
            return row
        if text(source.get('effect_type')).upper()!=text(kind).upper():
            return row
    e = dict(source)
    e.update({k:row[k] for k in CI_FIELDS if text(row.get(k))})
    evidence = row.get('evidence') or row.get('extraction_evidence')
    if isinstance(evidence,Mapping):
        e['evidence']=evidence
    p = first(row,'P Value','p_value')
    if p is not None and text(source.get('p_value')):
        try:
            if float(p)!=float(source['p_value']):
                return row
        except (ValueError,TypeError):
            return row
    e.update(effect_type=kind, effect_size=effect, p_value=p if p is not None else source.get('p_value'),
             ci_lower=first(row,'ci_lower'), ci_upper=first(row,'ci_upper'))
    patch=wald_ci_from_extraction(e)
    if patch:
        row.update({k:v for k,v in patch.items() if k in CI_FIELDS})
        row.update({'Lower CI':patch['ci_lower'],'Upper CI':patch['ci_upper'],'SE':patch['standard_error']})
    return row


def prepare_rows(rows):
    return restore_projection_candidates([prepare_interval(apply_decision(r)) for r in rows])


def prepare_frame(frame):
    """Preserve the index of an offline projection, including nonconsecutive labels."""
    if frame.empty:
        return frame.copy()
    import pandas as pd
    return pd.DataFrame(prepare_rows(frame.to_dict(orient='records')), index=frame.index)


def independently_held(row):
    """Quantitative completion never authorizes release of a clinical or manual hold."""
    def marked(name, truth):
        return text(row.get(name)).casefold() in (('1','1.0','true','yes') if truth else ('0','0.0','false','no'))
    if any(marked(k,True) for k in ('manual_review_pending','full_text_pooling_block','clinical_hold',
                                   'operational_hold','requires_key_review','manual_review_required',
                                   'scientific_hold','clinical_exclusion','direction_review_required')):
        return True
    if any(marked(k,False) for k in ('scientific_pooling_eligible','manual_pooling_eligible',
                                    'manual_poolable','scientific_poolable','policy_poolable',
                                    'poolable','disease_scope_pooling_selected')):
        return True
    status = text(row.get('final_status')).upper()
    if status in ('EXCLUDE','ELIGIBLE_SUBTYPE_REVIEW'):
        return True
    return (not marked('fair_quality_opted_in',True) and
            (status == 'ELIGIBLE_NOT_POOLABLE' or marked('display_only',True) or marked('ui_display_only',True)))
