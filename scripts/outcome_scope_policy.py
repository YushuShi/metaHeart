"""MetaHeart's explicit target-outcome restriction; no article keyword filtering."""
from __future__ import annotations

import re
import unicodedata

VERSION = 'metaheart-no-hypertension-outcome-2026-09-08-v1'
EXCLUSION_CODE = 'S2-DISEASE-MISMATCH'
OUTCOME_SCOPE_INSTRUCTIONS = """
Hypertension is explicitly outside this review's outcome scope. Do not include
incident hypertension, high blood pressure, systolic/diastolic blood-pressure
levels or changes, or blood-pressure control as outcomes, and do not substitute
these results for cardiovascular disease or ASCVD incidence. If these are the
only outcomes, exclude the context as S2-DISEASE-MISMATCH. Apply the same scope
rule when reading full text. Hypertension in a study's exposure, baseline
population, comorbidity, adjustment variables, or background is not itself an
exclusion: retain assessment of separately reported incidence of the requested
in-scope cardiovascular endpoint, including stroke or myocardial infarction.
A mixed endpoint cannot substitute for a separately reported target endpoint.
""".strip()

# Only unambiguous declared endpoint labels are recognized. Title, abstract,
# model rationale, population and exposure are deliberately not inspected.
_EXCLUDED_LABELS = frozenset({
    'hypertension', 'arterial hypertension', 'systemic hypertension',
    'systemic arterial hypertension', 'essential hypertension',
    'primary hypertension', 'secondary hypertension', 'systolic hypertension',
    'diastolic hypertension', 'isolated systolic hypertension',
    'isolated diastolic hypertension', 'pulmonary hypertension',
    'pulmonary arterial hypertension', 'gestational hypertension',
    'pregnancy induced hypertension', 'new onset hypertension',
    'high blood pressure', 'elevated blood pressure', 'raised blood pressure',
    'blood pressure', 'systolic blood pressure', 'diastolic blood pressure',
    'blood pressure change', 'blood pressure changes', 'blood pressure control',
    'blood pressure reduction', 'blood pressure lowering',
    'systolic blood pressure change', 'diastolic blood pressure change',
})
_RECORD_FIELDS = ('cancer', 'disease', 'direct_disease', 'Direct Disease',
                  'target_outcome', 'outcome_name', 'endpoint', 'outcome')
_EXTRACTION_FIELDS = ('target_outcome', 'outcome_name', 'endpoint', 'outcome',
                      'cancer', 'disease')


def _label(value):
    if not isinstance(value, str):
        return ''
    text = unicodedata.normalize('NFKC', value).casefold()
    text = re.sub(r'[^a-z0-9]+', ' ', text).strip()
    text = re.sub(r'^(?:incidence of|incident|development of|risk of|newly diagnosed) ', '', text)
    text = re.sub(r' (?:incidence|risk|development)$', '', text)
    return text


def is_excluded_outcome_label(value):
    """Whether a complete declared label names hypertension/BP as the endpoint."""
    return _label(value) in _EXCLUDED_LABELS


def excluded_outcome_for_record(record):
    """Return an explicit excluded target label, never infer it from source prose.

    Apply to each estimate separately. An article that contains several outcomes
    may retain a valid cardiovascular estimate while excluding another estimate.
    Ambiguous or mixed natural-language labels remain for the normal exact-
    endpoint screening rule; this helper does not silently classify that prose.
    """
    if not isinstance(record, dict):
        return None
    for field in _RECORD_FIELDS:
        if is_excluded_outcome_label(record.get(field)):
            return record[field]
    extraction = record.get('extraction')
    if isinstance(extraction, dict):
        for field in _EXTRACTION_FIELDS:
            if is_excluded_outcome_label(extraction.get(field)):
                return extraction[field]
    return None


def scope_exclusion(record):
    """Return a deterministic exclusion receipt, or None; leave input untouched."""
    label = excluded_outcome_for_record(record)
    if label is None:
        return None
    return {
        'code': EXCLUSION_CODE,
        'reason': 'Hypertension and blood-pressure endpoints are outside the requested cardiovascular outcome scope.',
        'excluded_target_label': label,
        'policy_version': VERSION,
    }
