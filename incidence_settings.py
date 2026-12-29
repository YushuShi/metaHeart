"""Reference cumulative incidence for the selected sex and finite age window.

Use the supplied IHME 2023 rate-based percentages without annualizing or
extrapolating. Hemorrhagic stroke is the explicitly requested sum of ICH and
SAH cumulative incidences.
"""
import csv
import hashlib
import math
from decimal import Decimal
from functools import lru_cache
from pathlib import Path

from effect_measure import load_disease_registry, resolve_disease, uses_rare_event_approximation

SOURCE_PATH = Path(__file__).with_name('metaHeart_IHME_2023_rate_based_cumulative_incidence.csv')
ADDITIONAL_SOURCE_PATH = Path(__file__).with_name('metaHeart_additional_11_diseases_age_window_incidence.csv')
DEFAULTS = {'baseline_source': 'csv', 'age': 60, 'years': 10, 'sex': 'both',
            'manual_risk_percent': None, 'keep_latest_cohort': True, 'include_preprints': False}
ADDITIONAL_MATCHES = {
    'Atherosclerotic cardiovascular disease': 'Atherosclerotic cardiovascular disease (ASCVD)',
    'Myocardial infarction': 'Myocardial infarction',
    'Non-ST elevation myocardial infarction': 'Non-ST elevation myocardial infarction (NSTEMI)',
    'ST-elevation myocardial infarction': 'ST-elevation myocardial infarction (STEMI)',
    'Hemorrhagic stroke': 'Hemorrhagic stroke',
    'Heart failure': 'Heart failure',
    'Heart failure with reduced ejection fraction': 'Heart failure with reduced ejection fraction (HFrEF)',
    'Heart failure with preserved ejection fraction': 'Heart failure with preserved ejection fraction (HFpEF)',
    'Atrial fibrillation': 'Atrial fibrillation',
    'Aortic stenosis': 'Aortic stenosis',
    'Venous thromboembolism': 'Venous thromboembolism (VTE)',
}
MATCHES = {
    'Cardiovascular disease': 'Cardiovascular diseases',
    'Coronary heart disease': 'Ischemic heart disease',
    'Stroke': 'Stroke',
    'Ischemic stroke': 'Ischemic stroke',
    'Peripheral artery disease': 'Lower extremity peripheral arterial disease',
    **ADDITIONAL_MATCHES,
}
HEMORRHAGIC_COMPONENTS = ('Intracerebral hemorrhage', 'Subarachnoid hemorrhage')
SEX_COLUMNS = {
    'both': 'Overall cumulative incidence (%)',
    'male': 'Male cumulative incidence (%)',
    'female': 'Female cumulative incidence (%)',
}
SOURCE_METADATA = ('source_key', 'source_population', 'source_period', 'source_age_bands',
                   'source_measure', 'calculation_method', 'notes')
REFERENCE_METADATA = ('source_citation', 'source_url')
SOURCE_REFERENCES = {
    'Sud2023CANHEART': {
        'source_citation': 'Sud et al. European Heart Journal – Quality of Care and Clinical Outcomes (2023).',
        'source_url': 'https://doi.org/10.1093/ehjqcco/qcac044',
    },
    'Smolina2012AMIEngland': {
        'source_citation': 'Smolina et al. European Journal of Public Health (2012).',
        'source_url': 'https://doi.org/10.1093/eurpub/ckr196',
    },
    'Reynolds2017CVRN': {
        'source_citation': 'Reynolds et al. The American Journal of Medicine (2017).',
        'source_url': 'https://doi.org/10.1016/j.amjmed.2016.09.014',
    },
    'Goyal2010KaiserHF': {
        'source_citation': 'Goyal et al. Circulation: Heart Failure (2010).',
        'source_url': 'https://doi.org/10.1161/CIRCHEARTFAILURE.110.938175',
    },
    'Lee2020MedicareHF': {
        'source_citation': 'Lee et al. Clinical Epidemiology (2020).',
        'source_url': 'https://doi.org/10.2147/CLEP.S253612',
    },
    'Alonso2009ARICAF': {
        'source_citation': 'Alonso et al. American Heart Journal (2009).',
        'source_url': 'https://doi.org/10.1016/j.ahj.2009.05.010',
    },
    'Yan2017CANHEARTAS': {
        'source_citation': 'Yan et al. Journal of the American College of Cardiology (2017).',
        'source_url': 'https://doi.org/10.1016/j.jacc.2017.01.025',
    },
    'Heit2017VTE': {
        'source_citation': 'Heit et al. Thrombosis and Haemostasis (2017).',
        'source_url': 'https://doi.org/10.1160/TH16-07-0509',
    },
    'GBD2023': {
        'source_citation': 'GBD 2023 Disease and Injury and Risk Factor Collaborators; IHME GBD Results Tool.',
        'source_url': 'https://vizhub.healthdata.org/gbd-results/',
    },
}


def _risk_percent(raw, path, line):
    text = raw.strip()
    risk = None if text.upper() in {'', 'NA', 'N/A'} else float(text)
    if risk is not None and (not math.isfinite(risk) or not 0 <= risk < 100):
        raise ValueError(f'Invalid incidence percentage in {path.name} at line {line}.')
    return risk


def _read_records(path, *, additional=False):
    records = []
    seen = set()
    age_columns = (('start_age', 'observation_years', 'end_age') if additional else
                   ('Start age', 'Observation period (years)', 'End age'))
    with path.open(encoding='utf-8-sig', newline='') as handle:
        for line, row in enumerate(csv.DictReader(handle), start=2):
            age, years, end = (int(row[field]) for field in age_columns)
            disease = row['disease' if additional else 'Disease'].strip()
            key = disease, age, years
            if (not disease or key in seen or age not in range(30, 81, 5)
                    or years not in range(5, 31, 5) or age + years != end or end > 90):
                raise ValueError(f'Invalid or duplicate incidence interval in {path.name} at line {line}.')
            seen.add(key)
            risks = {}
            for sex, column in SEX_COLUMNS.items():
                prefix = 'overall' if sex == 'both' else sex
                if additional:
                    column = f'{prefix}_cumulative_incidence_percent'
                risk = _risk_percent(row[column], path, line)
                if additional:
                    available = row[f'{prefix}_available'].strip().lower()
                    if available not in {'yes', 'no'} or (available == 'yes') != (risk is not None):
                        raise ValueError(f'Inconsistent incidence availability in {path.name} at line {line}.')
                risks[sex] = risk
            record = {'source_disease': disease, 'age': age, 'years': years,
                      'end_age': end, 'risks': risks, 'source_row': line,
                      'source_id': 'additional' if additional else 'primary'}
            if additional:
                record.update({field: row[field].strip() for field in SOURCE_METADATA})
                reference = SOURCE_REFERENCES.get(record['source_key'])
                if reference is None:
                    raise ValueError(f'Unknown incidence source key in {path.name} at line {line}.')
                record.update(reference)
            else:
                record.update({
                    'source_key': 'GBD2023',
                    'source_measure': 'IHME 2023 rate-based cumulative incidence (supplied table)',
                    'calculation_method': (
                        'Supplied rate-based cumulative incidence; used without annualization '
                        'or extrapolation.'
                    ),
                    'notes': (
                        'Exact value from the supplied IHME 2023 rate-based '
                        'cumulative-incidence table.'
                    ),
                    **SOURCE_REFERENCES['GBD2023'],
                })
            records.append(record)
    return records


def _hemorrhagic_record(row, primary_index):
    components = [primary_index.get((name, row['age'], row['years']))
                  for name in HEMORRHAGIC_COMPONENTS]
    risks = {}
    for sex in SEX_COLUMNS:
        values = [component['risks'][sex] if component else None for component in components]
        # Decimal addition preserves the precision of the supplied percentages.
        risks[sex] = (float(sum(Decimal(str(value)) for value in values))
                      if all(value is not None for value in values) else None)
        if risks[sex] is not None and not 0 <= risks[sex] < 100:
            raise ValueError('The summed hemorrhagic-stroke cumulative incidence must be below 100%.')
    record = {
        'source_disease': 'Hemorrhagic stroke', 'age': row['age'], 'years': row['years'],
        'end_age': row['end_age'], 'risks': risks, 'source_id': 'primary',
        'source_rows': [component['source_row'] for component in components if component],
        'components': [
            {'source_disease': name, 'source_row': component['source_row'] if component else None,
             'risks': component['risks'] if component else dict.fromkeys(SEX_COLUMNS)}
            for name, component in zip(HEMORRHAGIC_COMPONENTS, components)
        ],
        'calculation_method': 'Sum of intracerebral hemorrhage and subarachnoid hemorrhage cumulative incidence for the same sex and age window.',
        'notes': 'Hemorrhagic stroke = intracerebral hemorrhage + subarachnoid hemorrhage over the selected interval.',
        'source_key': 'GBD2023',
        'source_measure': 'IHME 2023 rate-based cumulative incidence; intracerebral hemorrhage + subarachnoid hemorrhage',
        **SOURCE_REFERENCES['GBD2023'],
    }
    return record


@lru_cache(maxsize=1)
def incidence_catalog():
    records = _read_records(SOURCE_PATH)
    primary_index = {(r['source_disease'], r['age'], r['years']): r for r in records}
    if not set(HEMORRHAGIC_COMPONENTS).issubset({r['source_disease'] for r in records}):
        raise ValueError('The primary IHME incidence table is missing a hemorrhagic-stroke component.')
    additional = _read_records(ADDITIONAL_SOURCE_PATH, additional=True)
    records += [_hemorrhagic_record(row, primary_index)
                if row['source_disease'] == 'Hemorrhagic stroke' else row for row in additional]
    source_diseases = sorted({r['source_disease'] for r in records})
    if not set(MATCHES.values()).issubset(source_diseases):
        raise ValueError('The incidence tables are missing a configured matching endpoint.')
    sources = [
        {'id': source_id, 'filename': path.name, 'label': label, 'download_url': url,
         'sha256': hashlib.sha256(path.read_bytes()).hexdigest()}
        for source_id, path, label, url in [
            ('primary', SOURCE_PATH, 'MetaHeart IHME 2023 rate-based cumulative incidence table',
             '/api/incidence-source'),
            ('additional', ADDITIONAL_SOURCE_PATH, 'MetaHeart additional 11 diseases age-window incidence table',
             '/api/incidence-source?source=additional'),
        ]
    ]
    sources[0].update(SOURCE_REFERENCES['GBD2023'])
    return {
        'repository': 'metaHeart', 'defaults': DEFAULTS,
        'source': sources[0], 'sources': sources,
        'ages': sorted({r['age'] for r in records}),
        'years': sorted({r['years'] for r in records}),
        'intervals': sorted({(r['age'], r['years']) for r in records}),
        'sexes': [{'id': 'both', 'label': 'Overall (both sexes)'},
                  {'id': 'male', 'label': 'Male'}, {'id': 'female', 'label': 'Female'}],
        'diseases': [{'label': r['canonical_name'],
                      'source_disease': MATCHES.get(r['canonical_name']),
                      'rare_event_approximation': uses_rare_event_approximation(r['canonical_name'])}
                     for r in load_disease_registry()],
        'source_diseases': source_diseases, 'records': records,
    }


def normalize_settings(values):
    if not isinstance(values, dict):
        raise ValueError('analysis_settings must be an object.')
    settings = {**DEFAULTS, **{k: v for k, v in values.items() if k in DEFAULTS}}
    latest = settings['keep_latest_cohort']
    if isinstance(latest, str) and latest.lower() in {'true', 'false', 'yes', 'no', '1', '0'}:
        latest = latest.lower() in {'true', 'yes', '1'}
    if not isinstance(latest, bool):
        raise ValueError('keep_latest_cohort must be true or false.')
    # Legacy links may still send false. Repeated participants cannot be
    # treated as independent contributions to a pooled estimate.
    settings['keep_latest_cohort'] = True
    from preprint_ui import request_bool
    settings['include_preprints'] = request_bool(settings.get('include_preprints', False))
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
        'rare_event_approximation': uses_rare_event_approximation(canonical),
        'age': settings['age'], 'years': settings['years'], 'sex': settings['sex'],
        'end_age': settings['age'] + settings['years'],
        'reason': 'No cumulative incidence is available for the selected disease, sex, starting age and observation period in the supplied tables.',
    }
    if settings['baseline_source'] == 'manual':
        percent = settings['manual_risk_percent']
        baseline.update(available=True, p0=percent / 100, risk_percent=percent,
                        source_disease=None, reason='User-specified cumulative incidence for the selected interval.')
        return baseline
    catalog = incidence_catalog()
    for row in catalog['records']:
        if (row['source_disease'], row['age'], row['years']) == (
                baseline['source_disease'], settings['age'], settings['years']):
            baseline['source_details'] = next(source for source in catalog['sources']
                                              if source['id'] == row['source_id'])
            baseline.update({field: row[field] for field in
                             (*SOURCE_METADATA, *REFERENCE_METADATA, 'source_row', 'source_rows')
                             if field in row})
            if 'components' in row:
                baseline['components'] = [
                    {'source_disease': component['source_disease'],
                     'source_row': component['source_row'],
                     'risk_percent': component['risks'][settings['sex']]}
                    for component in row['components']
                ]
            percent = row['risks'][settings['sex']]
            if percent is not None:
                baseline.update(available=True, p0=percent / 100, risk_percent=percent,
                                reason=(row['calculation_method'] if 'components' in row else
                                        'Exact sex, starting age and observation period from the supplied table.'))
            break
    return baseline
