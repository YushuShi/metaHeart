"""Study-specific human interpretation; immutable publisher text is not corrected.

Only the four exact exposure/fraction/effect/p pairs in the curator receipt are
authorized. Raw model packets remain unchanged; this overlay acts on copies.
"""
from __future__ import annotations

import copy
import hashlib
import json
import math
from pathlib import Path

DECISION_PATH = Path(__file__).resolve().parents[1] / 'data/curator_p_value_adjudications.json'
DECISION = json.loads(DECISION_PATH.read_text())
DECISION_SHA256 = hashlib.sha256(DECISION_PATH.read_bytes()).hexdigest()
VERSION = DECISION['version']
RECEIPT_FIELD = 'p_value_human_adjudication'


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                    separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def _number(value):
    if isinstance(value, bool):
        return None
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) else None


def _identity(study, context):
    context = context or {}
    return (str(context.get('pmid') or context.get('PMID') or study.get('pmid') or study.get('PMID') or ''),
            context.get('direct_exposure') or context.get('Direct Exposure') or context.get('exposure') or
            study.get('direct_exposure') or study.get('Direct Exposure') or study.get('exposure'),
            context.get('direct_disease') or context.get('Direct Disease') or context.get('cancer') or
            study.get('direct_disease') or study.get('Direct Disease') or study.get('cancer'))


def _pair(study, context=None, *, allow_missing_p=False):
    pmid, exposure, disease = _identity(study, context)
    if (pmid != DECISION['pmid'] or disease != DECISION['disease'] or
            str(study.get('effect_type') or study.get('Effect Type') or '').upper() != 'RR'):
        return None
    effect = _number(study.get('effect_size', study.get('Effect Size')))
    p = _number(study.get('p_value', study.get('P Value')))
    for pair in DECISION['pairs']:
        if (exposure == pair['exposure'] and effect == pair['effect_size'] and
                (p == pair['p_value'] or (allow_missing_p and p is None))):
            return pair
    return None


def adjudicated_contrast_p(study, context=None):
    """Validate an attached authority receipt, never infer an exception from PMID."""
    receipt = study.get(RECEIPT_FIELD)
    if not isinstance(receipt, dict) or receipt.get('decision_sha256') != DECISION_SHA256:
        return None
    identity = receipt.get('identity') or {}
    # Actual row/parent identity, when present, must agree with the receipt.
    actual = _identity(study, context)
    expected = (identity.get('pmid'), identity.get('exposure'), identity.get('disease'))
    if any(value and value != target for value, target in zip(actual, expected)):
        return None
    pair = _pair(study, {'pmid': expected[0], 'exposure': expected[1], 'cancer': expected[2]})
    if not pair or receipt.get('pair_id') != pair['pair_id']:
        return None
    if receipt.get('source_effect_excerpt') != DECISION['original_effect_excerpt']:
        return None
    original = (study.get('evidence') or {}).get('effect_size') or {}
    actual_excerpt = original.get('excerpt') or (study.get('extraction_supporting_text') or {}).get('effect_size')
    if actual_excerpt != DECISION['original_effect_excerpt']:
        return None
    if _number(study.get('total_n', study.get('Sample Size'))) != DECISION['total_n']:
        return None
    if any(study.get(flag) is True for flag in ('needs_inversion', 'inversion_applied', 'effect_inverted')):
        return None
    return pair


def apply_extraction(extraction, context):
    """Attach a narrowly matched semantic override while retaining quoted evidence."""
    pair = _pair(extraction, context, allow_missing_p=True)
    if not pair:
        return False
    if adjudicated_contrast_p(extraction, context):
        return True
    evidence = extraction.get('evidence') or {}
    source = (evidence.get('effect_size') or {}).get('excerpt')
    if source != DECISION['original_effect_excerpt']:
        return False
    if _number(extraction.get('total_n')) != DECISION['total_n']:
        return False
    if extraction.get('needs_inversion') is True or extraction.get('inversion_applied') is True:
        return False
    extraction[RECEIPT_FIELD] = {
        'version': VERSION, 'decision_sha256': DECISION_SHA256,
        'decision_authority': 'human_user_adjudication',
        'decision_path': 'data/curator_p_value_adjudications.json',
        'pair_id': pair['pair_id'],
        'identity': {'pmid': DECISION['pmid'], 'exposure': pair['exposure'], 'disease': DECISION['disease']},
        'source_effect_excerpt': source, 'source_p_label': pair['original_p_label'],
        'semantics': DECISION['adjudicated_semantics'],
        'original_fields': {key: copy.deepcopy(extraction.get(key)) for key in (
            'p_value', 'p_value_reported_as', 'p_value_is_exact', 'wald_inputs_same_estimate',
            'p_value_targets_selected_estimate', 'p_value_type')},
        'original_extraction_sha256': digest(extraction),
    }
    extraction.update(p_value=pair['p_value'], p_value_is_exact=True,
                      p_value_targets_selected_estimate=True, wald_inputs_same_estimate=True,
                      p_value_type='highest_vs_lowest_contrast_human_adjudicated',
                      p_value_is_two_sided=True)
    # p_value_reported_as and all source evidence remain verbatim.
    return True


def _selected_source(context_id):
    return next((source for source in DECISION['selected_sources'] if source['context_id'] == context_id), None)


def effective_record(record):
    """Replay on the exact saved record; lift only its adjudicated uncertainty hold."""
    result = copy.deepcopy(record)
    source = _selected_source(record.get('context_id'))
    if not source:
        return result
    if result.get(RECEIPT_FIELD, {}).get('decision_sha256') == DECISION_SHA256:
        return result
    if digest(record) != source['record_sha256']:
        return result  # New evidence or a different restriction needs review.
    extraction = result.get('extraction') or {}
    if not apply_extraction(extraction, result):
        return result
    from scripts.relaxed_poolability import complete
    complete(extraction, direction=False)
    result[RECEIPT_FIELD] = copy.deepcopy(extraction[RECEIPT_FIELD])
    result[RECEIPT_FIELD]['original_record_sha256'] = source['record_sha256']
    if source['release_uncertainty_hold']:
        result[RECEIPT_FIELD]['previous_pooling_hold'] = {key: copy.deepcopy(record.get(key)) for key in (
            'final_status', 'reason', 'missing_key_fields', 'needs_full_text', 'reconciliation_hold_reason',
            'reconciliation_pooling_block', 'reconciliation_receipt', 'nonpoolable_status_resolution')}
        result.update(final_status='INCLUDE_META', full_text_status='INCLUDE_META', missing_key_fields=[],
                      needs_full_text=False, display_only=False, ui_display_only=False,
                      manual_poolable=True, policy_poolable=True, scientific_pooling_eligible=True,
                      reconciliation_pooling_block=False, reconciliation_hold_reason=None,
                      reason='Human study-specific p-value adjudication completes the selected CE contrast uncertainty; original source wording retained.')
        # Preserve the immutable source receipt as historical provenance. _held
        # separately validates this exact effective-record authority.
    return result


def releases_uncertainty_hold(record, extraction):
    source = _selected_source(record.get('context_id'))
    receipt = record.get(RECEIPT_FIELD) or {}
    return bool(source and source['release_uncertainty_hold'] and
                receipt.get('original_record_sha256') == source['record_sha256'] and
                adjudicated_contrast_p(extraction, record) and record.get('final_status') == 'INCLUDE_META')


def apply_saved_row(row):
    """Update an exact existing materialized row without altering hierarchy gates."""
    result = copy.deepcopy(row)
    source = _selected_source(row.get('context_id'))
    if not source:
        return result
    if any(row.get(flag) is True for flag in ('requires_key_review', 'manual_review_pending',
            'full_text_pooling_block', 'exposure_classification_ambiguous', 'astra_follow_up_required')):
        return result
    if source['release_uncertainty_hold']:
        known_reason = 'Retained source is not eligible for pooling.'
        if any(row.get(field) not in (None, '', known_reason) for field in
               ('manual_pooling_reason', 'pooling_exclusion_reason', 'display_only_reason')):
            return result
    extraction = result.get('combined_source_extraction') or {}
    from scripts.relaxed_poolability import complete
    if digest(extraction) != source['extraction_sha256']:
        expected = copy.deepcopy(source['extraction_before'])
        if not apply_extraction(expected, result):
            return result
        complete(expected, direction=False)
        if extraction != expected:
            return result
    if not apply_extraction(extraction, result):
        return result
    complete(extraction, direction=False)
    result['combined_source_extraction'] = extraction
    result[RECEIPT_FIELD] = copy.deepcopy(extraction[RECEIPT_FIELD])
    for field, target in (('effect_size', 'Effect Size'), ('ci_lower', 'Lower CI'),
                          ('ci_upper', 'Upper CI'), ('p_value', 'P Value'), ('standard_error', 'SE')):
        result[target] = extraction.get(field)
    if source['release_uncertainty_hold']:
        result[RECEIPT_FIELD]['previous_pooling_hold'] = (row.get(RECEIPT_FIELD) or {}).get('previous_pooling_hold') or {
            key: copy.deepcopy(row.get(key)) for key in ('final_status', 'display_only_reason', 'pooling_exclusion_reason',
                'reconciliation_receipt', 'nonpoolable_status_resolution')}
        result.update(final_status='INCLUDE_META', display_only=False, scientific_pooling_eligible=True,
                      policy_poolable=True, manual_poolable=True, manual_pooling_eligible=True,
                      pooling_exclusion_reason=None, display_only_reason=None)
        result['Primary Estimate'] = True
        # Election is performed by the existing policy after every row is updated.
        # Disease/exposure-parent restrictions and other study rows are untouched.
        support = result.get('extraction_supporting_text') or {}
        support['confidence_interval'] = ('Computed from the paired RR and exact two-sided p value under the '
            'study-specific human adjudication, using a 95% Wald interval on the log scale. '
            'The published abstract still labels this p value as p for trend.')
        result['extraction_supporting_text'] = support
    return result
