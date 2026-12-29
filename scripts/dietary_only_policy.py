"""Apply article-level measurement coding. Legacy name lists are for audit only."""
from __future__ import annotations
from copy import deepcopy
from functools import lru_cache
import json
from pathlib import Path
from scripts.measurement import ALIASES, POLICY_ID, classify
import re
import unicodedata

ROOT = Path(__file__).resolve().parents[1]
AUDIT_FIELDS = (
    'exposure_measurement_type_original', 'exposure_measurement_original_fields',
    'exposure_measurement_overridden', 'exposure_measurement_policy',
    'exposure_measurement_detail',
)
LABELS = {'dietary_intake': 'Dietary intake or supplement',
          'human_biospecimen': 'Human biospecimen', 'unclear': 'Unclear', 'NA': 'NA'}


def key(value):
    text = unicodedata.normalize('NFKC', str(value or '')).casefold()
    return re.sub(r'[^a-z0-9]+', '_', text).strip('_')


@lru_cache(maxsize=16)
def _config(path, mtime_ns):
    return json.loads(Path(path).read_text())


def config(repo_root=None):
    path = Path(repo_root or ROOT) / 'data/dietary_only_exposures.json'
    return _config(str(path), path.stat().st_mtime_ns)


def is_dietary_only_exposure(exposure, repo_root=None):
    """Compatibility lookup for archived classifications. Never a selection gate."""
    return key(exposure) in {key(name) for name in config(repo_root)['exposures']}


def exposure_for(record):
    return (record.get('hierarchy_requested_exposure') or record.get('Displayed Exposure')
            or record.get('displayed_exposure') or record.get('exposure')
            or record.get('Exposure') or record.get('Direct Exposure')
            or record.get('direct_exposure'))


def apply_row(record, exposure=None, repo_root=None, *, inplace=False):
    """Resolve a single estimate, independent of direct/parent exposure names."""
    if not isinstance(record, dict):
        return deepcopy(record) if not inplace else record
    row = record if inplace else deepcopy(record)
    if not any(k in row for k in (*ALIASES, 'exposure_measurement_original_fields',
                                  'exposure_subtype', 'exposure_measurement_supporting_text',
                                  'comparison_type', 'evidence', 'extraction_evidence',
                                  'extraction_supporting_text', 'combined_source_extraction')):
        return row
    policy = row.get('exposure_measurement_policy')
    if (isinstance(policy, dict) and policy.get('id') == POLICY_ID
            and policy.get('category') == row.get('exposure_measurement_type')):
        return row
    decision = classify(row)
    if not isinstance(row.get('exposure_measurement_original_fields'), dict):
        row['exposure_measurement_original_fields'] = {
            k: deepcopy(row[k]) for k in ALIASES if k in row
        }
    original = row['exposure_measurement_original_fields']
    if 'exposure_measurement_type_original' not in row or not isinstance(
        row['exposure_measurement_type_original'], str
    ):
        row['exposure_measurement_type_original'] = next(
            (original[k] for k in ALIASES if isinstance(original.get(k), str)), None
        )
    row['exposure_measurement_type'] = decision.category
    row['exposure_measurement_detail'] = decision.detail
    for alias in ALIASES[1:]:
        if alias in row:
            row[alias] = LABELS[decision.category] if alias[0].isupper() else decision.category
    # False disables the historical forced-diet label and its browser lock.
    row['exposure_measurement_overridden'] = False
    row['exposure_measurement_policy'] = {
        'id': POLICY_ID, 'version': 1, 'source': decision.basis,
        'category': decision.category, 'label': LABELS[decision.category],
        'reason': 'Based on the ' + decision.basis + '.' if decision.category != 'NA'
                  else 'The measurement method was unavailable.',
    }
    return row


def apply_record(record, exposure=None, repo_root=None, *, inplace=False):
    """Apply to one effective screening record and its extraction/extra estimates.

    Raw model response, request, history, and audit fields are never traversed.
    """
    if not isinstance(record, dict):
        return deepcopy(record) if not inplace else record
    result = record if inplace else deepcopy(record)
    target = exposure if exposure is not None else exposure_for(result)
    apply_row(result, target, repo_root, inplace=True)
    extraction = result.get('extraction')
    if isinstance(extraction, dict):
        result['extraction'] = apply_record(extraction, target, repo_root, inplace=True)
    for field in ('additional_records', 'additional_extractions', 'additional_dietary_records'):
        if isinstance(result.get(field), list):
            result[field] = [apply_record(child, target, repo_root, inplace=True) for child in result[field]]
    return result


def prompt_note(exposure=None, repo_root=None):
    return (
        'Classify each estimate by the actual exposure measurement in the article. '
        'Use dietary_intake (Dietary intake or supplement) for food, beverage, supplement '
        'or total intake. Use human_biospecimen for measured blood, urine, tissue or '
        'other human biomarker values, including proxies for food intake. '
        'When a study reports both, keep each estimate paired to its own contrast, '
        'method and uncertainty. A validation sample, adjustment covariate or lab '
        'outcome alone does not define exposure. Do not infer the measurement from '
        'the exposure name or parent category. Keep other routes and ambiguous measures '
        'unclear. Quote the method in evidence.exposure_measurement.'
    )


# Descriptive aliases for adapters in the individual repositories.
apply_dietary_only_policy = apply_record
is_dietary_only = is_dietary_only_exposure
PROMPT = prompt_note()
