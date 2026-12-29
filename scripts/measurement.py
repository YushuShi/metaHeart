"""Classify each estimate by its measured exposure, independent of the menu label.

The persisted `dietary_intake` key covers reported food, drink, supplement and
total intake. A metabolic marker of consumption is a biospecimen result, even
if its parent exposure is a food. This module only interprets supplied evidence.
"""
from __future__ import annotations

import re
import unicodedata
from typing import NamedTuple

ALIASES = ('exposure_measurement_type', 'exposure_measurement',
           'Exposure Measurement Type', 'Exposure Measurement', 'Exposure measurement')
POLICY_ID = 'reported-measurement-2026-12-28'
INTAKE = 'dietary_intake'
SPECIMEN = 'human_biospecimen'


class Measurement(NamedTuple):
    category: str
    detail: str
    basis: str


def _text(value):
    if isinstance(value, dict):
        value = value.get('excerpt') or value.get('text')
    if not isinstance(value, str):
        return ''
    return ' '.join(unicodedata.normalize('NFKC', value).casefold().replace('_', ' ').split())


def _first(mapping, keys):
    for field in keys:
        if _text(mapping.get(field)) not in ('', 'none', 'nan', '-', 'n/a', 'na', 'null'):
            return mapping[field]
    return None


def _dict(obj):
    return obj if isinstance(obj, dict) else {}


def _evidence(record, part):
    for name in ('evidence', 'extraction_evidence', 'supporting_text'):
        text = _text(_dict(record.get(name)).get(part))
        if text:
            return text
    return ''


def original_measurement(record):
    """Discard an old name-based override even when the original was unknown."""
    original = _dict(record.get('exposure_measurement_original_fields'))
    policy = _dict(record.get('exposure_measurement_policy'))
    overridden = record.get('exposure_measurement_overridden')
    if (overridden is True or _text(overridden) == 'true'
            or str(policy.get('id', '')).startswith('dietary-only-exposures-')):
        return _first(original, ALIASES) or record.get('exposure_measurement_type_original')
    return _first(record, ALIASES)


# Only method/contrast excerpts are searched. Full abstracts often discuss
# more than one exposure, biomarker validation or laboratory outcome assessment.
_BIO = re.compile(
    r'\b(?:biospecimen|biomarker|circulating|serum|plasma(?![ -](?:mass|spectrom))|urinary|urine|'
    r'erythrocytes?|red (?:blood )?cells?|whole blood|adipose|toenails?|fingernails?|'
    r'hair samples?|salivary|saliva|blood(?! pressure))\b'
)
_INTAKE = re.compile(
    r'\b(?:food[ -]frequency|ffqs?|dietary (?:intake|recall|assessment|records?|history|questionnaire)|'
    r'(?:food|diet) (?:diar(?:y|ies)|records?|questionnaires?)|24[ -]?(?:h|hour)(?: dietary)? recalls?|'
    r'(?:food|beverage|total|alcohol) (?:intake|consumption)|servings? (?:a|per)|'
    r'cups? (?:a|per)|drinks? (?:a|per)|self[ -]reported (?:intake|consumption|use))\b'
)
_SUPPLEMENT = re.compile(
    r'\b(?:supplement(?:s|ation|al)?|oral(?:ly)?|capsules?|tablets?|pills?)\b'
)
_OTHER = re.compile(
    r'\b(?:intravenous(?:ly)?|iv (?=administration|infusion|ferric|mgso4)|intramuscular(?:ly)?|parenteral(?:ly)?|infus(?:ed|ion)s?|'
    r'inject(?:ed|ion|able)s?|subcutaneous(?:ly)?|transdermal|inhaled|ambient air|'
    r'computed tomography|ct scan|sublingual|environmental levels|occupational exposure)\b'
)
# A radiological or electrical marker does not by itself describe a specimen.
_IMAGING = re.compile(
    r'\b(?:(?<!nuclear )magnetic resonance|mri|t2\*(?!\w)|cac (?:progression|scores?)|'
    r'(?:artery|coronary|aortic) calcium|ecg.hypercalcemia|plaque morphology)'
)
_PERIOPERATIVE = re.compile(
    r'\b(?:(?:pre|post|peri)operativ\w*|surgery|cardiopulmonary bypass|'
    r'coronary artery bypass|operating room|contrast (?:medium|media))\b'
)
_ORAL = re.compile(r'\b(?:oral(?:ly)?|capsules?|tablets?|pills?|swallowed)\b')
# A contrast can explicitly concern dietary intake even when the study
# also performed biomarker measurements. Avoid using adjustment covariates.
_COVARIATES = re.compile(r'\b(?:adjust(?:ed|ing|ment) for|controlling for|covariates? included)\b')
_PROXY = re.compile(
    r'\b(?:assessed|estimated|reflected|measured|defined|proxied) (?:by|using|as|from) '
    r'(?:the )?(?:proportions? of )?(?:24[ -]?(?:h|hour) )?'
    r'(?:urine|urinary|circulating|serum|plasma|erythrocyte|adipose|blood)\b'
)
_INTAKE_LABELS = {
    'diet', 'dietary', 'dietary intake', 'dietary intake only', 'food', 'beverage',
    'supplement', 'supplements', 'total', 'total intake', 'food intake', 'beverage intake',
    'supplement intake', 'supplemental intake', 'dietary supplement', 'questionnaire',
    'self-report', 'recall', 'dietary intake or supplement only', 'dietary intake or supplement',
}
_BIO_LABELS = {'human biospecimen', 'biospecimen', 'human biomarker', 'biomarker',
               'blood', 'plasma', 'urine', 'serum', 'adipose tissue', 'blood sample'}


def _method(text, *, contrast=False, subtype=''):
    """Return a clear method signal or defer when several methods appear."""
    text = _COVARIATES.split(text, 1)[0]
    if not text:
        return None
    specimen = bool(_BIO.search(text))
    ingestion = bool(_INTAKE.search(text))
    supplements = bool(_SUPPLEMENT.search(text))
    if re.search(r'\b(?:biomarker[ -]calibrat|calibrat\w* (?:equation|using))', text):
        # Calibration of a questionnaire is still an estimate of intake.
        return None
    if specimen and re.search(r'\b(?:dietary|diet|intakes?|drinking|consumed water|self[ -]reported|ffq)\b', text):
        # A mixed-method sentence does not identify which result was extracted.
        # A lab value used as the sole proxy is an exception.
        if _PROXY.search(text) or re.search(r'\b(?:urine|urinary)\b.*\b(?:surrogate|estimate|excretion)\b|measured with .*\burine\b', text):
            return SPECIMEN, 'biomarker'
        return None
    if specimen and re.search(
        r'\b(?:calibrat\w*|blood lipid profile|provided blood and urine)\b', text
    ):
        return None
    if contrast and re.search(r'\b(?:dietary|intake|consumption|drinking|servings?)\b', text):
        ingestion = True
    if _OTHER.search(text):
        return ('unclear', 'other_route') if not specimen else None
    if specimen:
        if ingestion or supplements:
            return None
        # A biological response to a supplement need not define the contrast.
        if subtype == 'supplement' and not contrast and re.search(
            r'\b(?:increas\w*|decreas\w*|response|monitor\w*|compliance|adherence|validat\w*)\b', text
        ):
            return None
        return SPECIMEN, 'biomarker'
    if supplements or ingestion:
        if re.search(r'\btotal (?:dietary )?(?:intake|consumption)\b', text):
            return INTAKE, 'total_intake'
        if supplements or subtype == 'supplement':
            return INTAKE, 'supplement'
        return INTAKE, 'dietary_intake'
    return None


def classify(record):
    """Prefer the selected contrast's method, then the original article coding.

    Return a conservative unknown when the evidence does not identify a
    measurement. A displayed parent, title keyword or requested exposure alone
    is never sufficient to classify an estimate.
    """
    source = _dict(record.get('combined_source_extraction'))
    support = _dict(record.get('extraction_supporting_text'))
    subtype = _text(record.get('exposure_subtype')) or _text(source.get('exposure_subtype'))
    raw = _text(original_measurement(record))
    if not raw or raw in ('unclear', 'na'):
        raw = _text(original_measurement(source)) or raw
    contrast = _text(record.get('comparison_type')) or _text(source.get('comparison_type'))
    measurement = (_text(record.get('exposure_measurement_supporting_text'))
                   or _evidence(record, 'exposure_measurement') or _evidence(source, 'exposure_measurement'))
    quote = (_evidence(record, 'comparison') or _evidence(source, 'comparison')
             or _text(support.get('exposure_definition')))
    reference = _text(record.get('Reference')) or _text(record.get('title'))
    method_context = ' '.join((contrast, quote, measurement))
    if (subtype == 'human biomarker' and _IMAGING.search(method_context + ' ' + reference)
            and not _BIO.search(method_context)):
        return Measurement('unclear', 'imaging_or_test', 'non-specimen marker')
    selected_method = _method(contrast, contrast=True, subtype=subtype)
    if selected_method and selected_method[0] == SPECIMEN:
        return Measurement(*selected_method, 'selected contrast')
    if subtype == 'supplement' and not _ORAL.search(method_context):
        if _OTHER.search(method_context + ' ' + reference):
            return Measurement('unclear', 'other_route', 'reported non-intake route')
        if raw not in _INTAKE_LABELS and _PERIOPERATIVE.search(method_context + ' ' + reference):
            # A perioperative trial without a recorded route cannot establish ingestion.
            return Measurement('unclear', 'unspecified_route', 'unspecified route in a procedural study')
    for method, basis, direct in ((contrast, 'selected contrast', True),
                                  (quote, 'reported comparison', True),
                                  (measurement, 'measurement evidence', False)):
        category = selected_method if basis == 'selected contrast' else _method(
            method, contrast=direct, subtype=subtype
        )
        if category:
            # A nonspecific consumption contrast may use a measured biomarker.
            if category[0] == INTAKE and direct and not _INTAKE.search(method) and not _SUPPLEMENT.search(method):
                if ('dietary' not in method and (_BIO.search(measurement) or raw in _BIO_LABELS
                                                or subtype == 'human biomarker')):
                    continue
            if category[0] == INTAKE and subtype == 'supplement' and _OTHER.search(measurement):
                return Measurement('unclear', 'other_route', 'reported non-intake route')
            return Measurement(*category, basis)
    if raw in _BIO_LABELS:
        return Measurement(SPECIMEN, 'biomarker', 'article measurement type')
    if raw in _INTAKE_LABELS:
        detail = 'supplement' if subtype == 'supplement' or 'supplement' in raw else 'dietary_intake'
        if raw in ('food', 'food intake', 'beverage', 'beverage intake', 'total', 'total intake'):
            detail = raw.split()[0] + '_intake'
        return Measurement(INTAKE, detail, 'article measurement type')
    if subtype == 'human biomarker' and raw != 'unclear':
        return Measurement(SPECIMEN, 'biomarker', 'reported exposure subtype')
    if subtype in ('whole food', 'dietary component', 'supplement'):
        detail = {'whole food': 'food_intake', 'dietary component': 'dietary_intake',
                  'supplement': 'supplement'}[subtype]
        return Measurement(INTAKE, detail, 'reported exposure subtype')
    return Measurement('unclear' if raw == 'unclear' else 'NA', 'unclear', 'measurement not established')


def effective_measurement(record):
    """Canonical measurement for filtering a saved or newly extracted row."""
    return classify(record).category


def classified_rows(rows):
    """Normalize the effective type on copies before tabular transformations."""
    return [dict(row, exposure_measurement_type=effective_measurement(row)) for row in rows]
