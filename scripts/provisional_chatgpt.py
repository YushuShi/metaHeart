"""Reversible use of the three unresolved review decisions from December 2026.

The selected view already contains both original ChatGPT estimates and omits
the third (excluded) study. Only the precise manual holds on those estimates
can be lifted. No source files are rewritten. A future review with a different
result, receipt, or reason supersedes this projection automatically.
"""
from functools import lru_cache
import json
from pathlib import Path

MANIFEST = Path(__file__).resolve().parents[1] / 'data/provisional_chatgpt.json'


@lru_cache(maxsize=1)
def decisions():
    data = json.loads(MANIFEST.read_text(encoding='utf-8'))
    if data['version'] != 1 or data['status'] != 'provisional':
        return {}
    return data['decisions']


def apply_decision(original):
    """Use the existing numbers, retaining outcome hierarchy and cohort gates."""
    context = original.get('context_id')
    entry = decisions().get(context) if isinstance(context, str) else None
    if not entry or entry['decision'] != 'INCLUDE_META':
        return original
    receipt = original.get('reconciliation_receipt')
    if (not isinstance(receipt, dict) or receipt.get('kind') != 'pending'
            or receipt.get('pending_kind') != 'manual'
            or receipt.get('selected_track') != 'chatgpt'
            or receipt.get('selected_source_sha256') != entry['source_sha256']
            or receipt.get('source_pair_sha256') != entry['pair_sha256']
            or original.get('combined_source') != 'chatgpt'
            or original.get('manual_review_pending') is not True
            or original.get('final_status') != entry['decision']):
        return original
    if any(original.get(key) != value for key, value in entry['estimate'].items()):
        return original
    if any(original.get(key) != entry['original_hold']
           for key in ('display_only_reason', 'pooling_exclusion_reason')):
        return original
    # Other exclusion reasons, manual decisions and scientific gates continue
    # to apply. The archived flags below originated in this one manual hold.
    if any(str(original.get(key)).lower() in {'true','1','1.0','yes'} for key in (
            'operational_hold','clinical_hold','clinical_exclusion','scientific_hold',
            'manual_review_required','requires_key_review','full_text_pooling_block',
            'direction_review_required','ui_display_only')):
        return original
    released = ('manual_poolable', 'manual_pooling_eligible', 'scientific_pooling_eligible',
                'policy_poolable', 'Primary Estimate')
    if not all(original.get(k) is False for k in released) or original.get('display_only') is not True:
        return original
    row = dict(original)
    # Bind the participant list to this exact endpoint. The paper includes
    # other cohorts for diabetes that do not contribute to its CHD estimate.
    if entry.get('cohort_names'):
        row['cohort_names'] = list(entry['cohort_names'])
    row.update(dict.fromkeys(released, True))
    row.update(manual_review_pending=False, display_only=False,
               provisional_chatgpt={'context': context, 'status': 'provisional',
                                    'arm': entry['arm'], 'previous_hold': entry['original_hold']})
    row.pop('display_only_reason')
    row.pop('pooling_exclusion_reason')
    if (not row.get('subexposure_pooling_reason') and
            all(row.get(key) is True for key in ('pool_in_parent_meta_analysis',
                'pool_in_exposure_parent_meta_analysis','pool_in_disease_parent_meta_analysis'))):
        row['subexposure_pooling_selected'] = True
    return row
