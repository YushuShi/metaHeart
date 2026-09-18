"""Finite-interval reference risks from the supplied age/sex incidence table.

These are cumulative probabilities, not person-time incidence rates. Only exact
endpoint matches (including established aliases) are used; no interpolation,
subtype summation, parent fallback, or lifetime-risk substitution is performed.
"""
import csv
import hashlib
import math
from functools import lru_cache
from pathlib import Path

from effect_measure import load_disease_registry, resolve_disease

SOURCE_PATH = Path(__file__).with_name('metaHeart_age_sex_cumulative_incidence_updated.csv')
DEFAULTS = {'baseline_source': 'csv', 'age': 60, 'years': 10, 'sex': 'both',
            'manual_risk_percent': None}
MATCHES = {
    'Cardiovascular disease': 'Cardiovascular diseases',
    'Coronary heart disease': 'Ischemic heart disease',
    'Stroke': 'Stroke',
    'Ischemic stroke': 'Ischemic stroke',
    'Peripheral artery disease': 'Lower extremity peripheral arterial disease',
}
SEX_COLUMNS = {
    'both': 'Overall cumulative incidence (%)',
    'male': 'Male cumulative incidence (%)',
    'female': 'Female cumulative incidence (%)',
}


@lru_cache(maxsize=1)
def incidence_catalog():
    records = []
    seen = set()
    with SOURCE_PATH.open(encoding='utf-8-sig', newline='') as handle:
        for line, row in enumerate(csv.DictReader(handle), start=2):
            age, years, end = (int(row[field]) for field in
                               ('Start age', 'Observation period (years)', 'End age'))
            disease = row['Disease'].strip()
            key = disease, age, years
            if key in seen or years <= 0 or age + years != end:
                raise ValueError(f'Invalid or duplicate incidence interval at line {line}.')
            seen.add(key)
            risks = {}
            for sex, column in SEX_COLUMNS.items():
                raw = row[column].strip()
                risk = float(raw) if raw else None
                if risk is not None and (not math.isfinite(risk) or not 0 <= risk < 100):
                    raise ValueError(f'Invalid incidence percentage at line {line}.')
                risks[sex] = risk
            records.append({'source_disease': disease, 'age': age, 'years': years,
                            'end_age': end, 'risks': risks, 'source_row': line})
    source_diseases = sorted({r['source_disease'] for r in records})
    if not set(MATCHES.values()).issubset(source_diseases):
        raise ValueError('The incidence table is missing a configured matching endpoint.')
    return {
        'repository': 'metaHeart', 'defaults': DEFAULTS,
        'source': {'filename': SOURCE_PATH.name,
                   'label': 'MetaHeart age- and sex-specific cumulative incidence table',
                   'download_url': '/api/incidence-source',
                   'sha256': hashlib.sha256(SOURCE_PATH.read_bytes()).hexdigest()},
        'ages': sorted({r['age'] for r in records}),
        'years': sorted({r['years'] for r in records}),
        'intervals': sorted({(r['age'], r['years']) for r in records}),
        'sexes': [{'id': 'both', 'label': 'Overall (both sexes)'},
                  {'id': 'male', 'label': 'Male'}, {'id': 'female', 'label': 'Female'}],
        'diseases': [{'label': r['canonical_name'],
                      'source_disease': MATCHES.get(r['canonical_name'])}
                     for r in load_disease_registry()],
        'source_diseases': source_diseases, 'records': records,
    }


def normalize_settings(values):
    if not isinstance(values, dict):
        raise ValueError('analysis_settings must be an object.')
    settings = {**DEFAULTS, **{k: v for k, v in values.items() if k in DEFAULTS}}
    for field, choices in [('baseline_source', ('csv', 'manual')),
                           ('sex', tuple(SEX_COLUMNS))]:
        if settings[field] not in choices:
            raise ValueError(f'Invalid {field}.')
    catalog = incidence_catalog()
    for field, choices in [('age', catalog['ages']), ('years', catalog['years'])]:
        raw = settings[field]
        try:
            value = float(raw)
        except (ValueError, TypeError):
            value = float('nan')
        if isinstance(raw, bool) or not math.isfinite(value) or value not in choices:
            raise ValueError(f'{field} must use an available five-year setting.')
        settings[field] = int(value)
    if (settings['age'], settings['years']) not in catalog['intervals']:
        raise ValueError('The observation interval must be in the table and end by age 90.')
    if settings['baseline_source'] == 'manual':
        raw = settings['manual_risk_percent']
        try:
            value = float(raw)
        except (ValueError, TypeError):
            value = float('nan')
        if isinstance(raw, bool) or not math.isfinite(value) or not 0 < value < 100:
            raise ValueError('Manual cumulative incidence must be greater than 0% and less than 100%.')
        settings['manual_risk_percent'] = value
    else:
        settings['manual_risk_percent'] = None
    return settings


def resolve_incidence(disease, settings):
    canonical = resolve_disease(disease)['canonical_name']
    baseline = {
        'available': False, 'p0': None, 'risk_percent': None,
        'measure': 'cumulative_incidence', 'disease': canonical,
        'source_disease': MATCHES.get(canonical), 'source': settings['baseline_source'],
        'age': settings['age'], 'years': settings['years'], 'sex': settings['sex'],
        'end_age': settings['age'] + settings['years'],
        'reason': 'No matching cumulative-incidence definition is available for this disease in the supplied table.',
    }
    if settings['baseline_source'] == 'manual':
        percent = settings['manual_risk_percent']
        baseline.update(available=True, p0=percent / 100, risk_percent=percent,
                        source_disease=None, reason='User-specified cumulative incidence for the selected interval.')
        return baseline
    catalog = incidence_catalog()
    baseline['source_details'] = catalog['source']
    for row in catalog['records']:
        if (row['source_disease'], row['age'], row['years']) == (
                baseline['source_disease'], settings['age'], settings['years']):
            percent = row['risks'][settings['sex']]
            if percent is not None:
                baseline.update(available=True, p0=percent / 100, risk_percent=percent,
                                source_row=row['source_row'],
                                reason='Exact sex, starting age and observation period from the supplied table.')
            break
    return baseline
