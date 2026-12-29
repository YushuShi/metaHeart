"""Prepare eligible study estimates for one outcome, exposure and target population.

All transformations operate on copies. Published results remain available for
display. Selection never depends on the magnitude or significance of an effect.
"""
from collections import defaultdict
from functools import lru_cache
from statistics import NormalDist
import math
import re

from cohort_identity import estimate_rank, population_key
from cohort_pooling import record_key
from effect_measure import convert_ratio_to_rr, normalize_effect_type, uses_rare_event_approximation

Z95 = NormalDist().inv_cdf(.975)
BOUNDS = ('Effect Size', 'Lower CI', 'Upper CI')
RISK_FIELDS = ('reported_baseline_incidence', 'baseline_incidence', 'baseline_risk',
               'control_risk', 'Baseline Incidence', 'Baseline Risk', 'Baseline Risk Basis',
               'baseline_risk_basis', 'reported_baseline_risk',
               'baseline_incidence_percent', 'baseline_risk_percent')


def text(value):
    raw = str(value).strip()
    return '' if raw.casefold() in ('', '-', 'nan', 'none', 'na', 'n/a', '<na>', 'null', 'unknown') else raw


def first(row, *fields):
    return next((row[f] for f in fields if text(row.get(f))), None)


def sex_of(row):
    label = re.sub(r'[_\s-]+', ' ', text(first(row, 'Gender', 'gender', 'Sex', 'sex')).casefold())
    male = re.search(r'\b(?:male|males|men|man|boys?|m)\b', label)
    female = re.search(r'\b(?:female|females|women|woman|girls?|f)\b', label)
    if male and female or label in ('all', 'overall', 'general', 'combined', 'mixed', 'both',
                                      'all sexes', 'both sexes', 'both genders', 'combined sexes',
                                      'mixed sex', 'mixed sexes', 'combined sex', 'general population'):
        return 'mixed'
    return 'male' if male else 'female' if female else 'NA'


def _label(value):
    value = text(value).casefold().replace('_', ' ')
    value = re.sub(r'\b(?:male|female|men|women|males|females|sex[- ]specific|only)\b', '', value)
    value = re.sub(r'\b(?:vs\.?|versus|compared (?:to|with))\s+', ' vs ', value)
    return re.sub(r'\s+', ' ', value.strip(' ,:.-()'))


def _comparison(row):
    # Do not mix different child exposures, outcomes, adjustment models or units.
    from cohort_identity import estimate_field, estimate_labels

    def label(*aliases):
        return _label(estimate_field(row, *aliases))

    paired = text(row.get('r3_matched_contrast'))
    if re.fullmatch(r'[0-9a-f]{64}', paired):
        return ('reviewed pair', paired, label('Direct Exposure'), label('Direct Disease'),
                normalize_effect_type(row.get('Effect Type')), label('exposure_measurement_type'))
    details = {k: _label(v) for k, v in estimate_labels(row).items()}
    models = tuple(sorted({details[k] for k in ('model', 'adjustment_model') if details[k]}))
    covariates = estimate_field(row, 'adjusted_for', 'Adjusted For', 'covariates', 'adjustment_variables')
    if isinstance(covariates, (dict, tuple, list)):
        covariates = tuple(sorted(_label(v) for v in covariates))
    else:
        covariates = _label(covariates)
    return (
        label('Direct Exposure', 'direct_exposure'), label('Direct Disease', 'direct_disease'),
        normalize_effect_type(row.get('Effect Type')),
        label('exposure_measurement_type'),
        details['contrast'], details['exposed'], details['reference'],
        label('unit', 'exposure_unit'), label('scale'),
        models, details['adjustment'], covariates,
        label('follow_up', 'followup_years', 'time_point'),
        label('Subgroup', 'subgroup', 'subgroup_name'), label('Stratum', 'stratum'),
        estimate_rank(row)[2:4],
    )


def _risk(row):
    # The site's previous lifetime reference is not an article baseline.
    fields = list(RISK_FIELDS[:5]) + ['reported_baseline_risk','baseline_incidence_percent','baseline_risk_percent']
    if not first(row, 'Baseline Risk Basis', 'baseline_risk_basis'):
        fields.append('Baseline Risk')
    else:
        # Legacy cached fields such as 'reported_male' and 'reported_overall'
        # are population lifetime rates, not the article's unexposed risks.
        basis = text(first(row,'Baseline Risk Basis','baseline_risk_basis')).replace('_',' ')
        if re.search(r'\b(?:article|study|control|unexposed)\b',basis,re.I):
            fields.append('Baseline Risk')
        else:
            fields = ['reported_baseline_incidence','reported_baseline_risk','control_risk','baseline_incidence']
    for field in fields:
        value = text(row.get(field))
        if not value:
            continue
        try:
            risk = float(value.rstrip('%')) / (100 if field.endswith('_percent') or value.endswith('%') else 1)
        except ValueError:
            continue
        if 0 < risk < 1:
            return risk
    return None


@lru_cache(maxsize=512)
def _interval_risks(disease, age, years):
    from incidence_settings import normalize_settings, resolve_incidence
    return tuple(resolve_incidence(disease, normalize_settings(dict(sex=sex, age=age, years=years)))['p0']
                 for sex in ('male','female'))


def _risks(pair, disease, baseline):
    values = tuple(_risk(r) for r in pair)
    if all(values):
        return values, 'reported sex-specific baseline risks'
    if baseline and baseline.get('source') == 'csv' and baseline.get('age') and baseline.get('years'):
        values = _interval_risks(disease, baseline['age'], baseline['years'])
        if all(values):
            return values, 'sex-specific risks for the selected age and interval'
    return (None, None), 'arithmetic mean, sex-specific risks unavailable'


def _sum_if_complete(pair, field):
    try:
        vals = [float(str(r.get(field)).replace(',', '')) for r in pair]
    except (ValueError, TypeError):
        return None
    if all(x.is_integer() and x >= (0 if field=='Cases' else 1) for x in vals):
        return int(sum(vals))
    return None


def _combine(male, female, disease, baseline):
    """Standardize risks to equal population shares, using disjoint strata.

    Relative weights are baseline cases per stratum (0.5 * p0). Propagate
    independent log-ratio uncertainty by the delta method with fixed weights.
    With no separate risks, average on the shared reported ratio scale first.
    """
    pair = male, female
    risks, basis = _risks(pair, disease, baseline)
    weights = [x / sum(risks) for x in risks] if all(risks) else [.5, .5]
    kind = normalize_effect_type(male['Effect Type'])
    scale = 'RR' if all(risks) else kind
    values = []
    for row, risk in zip(pair, risks):
        triple = tuple(float(row[field]) for field in BOUNDS)
        if risk and kind != 'RR':
            triple = tuple(convert_ratio_to_rr(v, kind, risk,
                           rare_event_approximation=uses_rare_event_approximation(disease)) for v in triple)
        values.append(triple)
    point = sum(w * v[0] for w,v in zip(weights, values))
    log_se = math.sqrt(sum((w * value / point * (math.log(hi)-math.log(lo))/(2*Z95))**2
                           for w,(value,lo,hi) in zip(weights, values)))
    low, high = (point * math.exp(sign * Z95 * log_se) for sign in (-1, 1))
    keys = [record_key(row) for row in pair]
    combined = dict(male)
    provenance = dict(method=basis, sex_order=['male', 'female'], population_shares=[.5, .5],
                      risks=list(risks), weights=weights, input_measure=kind, measure=scale,
                      effect=point, ci_lower=low, ci_upper=high, sources=keys,
                      ci_method='95% CI by delta method for independent sex strata',
                      input_values=values)
    combined.update({'Gender':'mixed', 'Effect Type':scale, 'Effect Size':point,
                     'Lower CI':low, 'Upper CI':high, 'SE':log_se, 'P Value':None,
                     'Sample Size':_sum_if_complete(pair, 'Sample Size'), 'Cases':_sum_if_complete(pair, 'Cases'),
                     'Estimated Cases':_sum_if_complete(pair, 'Estimated Cases'),
                     'Study':re.sub(r'\s*\((men|male|males)\)\s*$', '', str(male.get('Study') or male.get('PMID')),flags=re.I)+' (both sexes)',
                     'Effect ID':'derived-both:'+'+'.join(keys), '_sex_priority':1,
                     '_sex_source_keys':keys, '_sex_combination':provenance,
                     '_sex_source_numbers':[r.get('_source_record_number') for r in pair]})
    return combined


def prepare_population(rows, disease, baseline):
    """Return analysis candidates plus a per-source selection audit."""
    target = (baseline or {}).get('sex', 'both')
    eligible, omitted, pairs = [], {}, []
    supported = {'RR','OR','HR','IRR'}
    if baseline and not baseline.get('p0'):
        supported = {'RR','HR','OR'} if uses_rare_event_approximation(disease) else {'RR'}

    def usable(row):
        return normalize_effect_type(row.get('Effect Type')) in supported

    groups = defaultdict(list)
    for raw in rows:
        row = {k:v for k,v in raw.items() if not k.startswith('_sex_')}
        sex = sex_of(row)
        if target in ('male','female'):
            if sex not in (target, 'mixed', 'NA'):
                omitted[record_key(row)] = 'Opposite-sex estimate excluded from this analysis.'
                continue
            # Two disjoint single-sex cohorts may be reported in one article.
            # Only the cohort contributing the requested stratum can overlap.
            by_sex = row.get('r3_sex_cohorts')
            if sex == target and isinstance(by_sex, dict) and by_sex.get(target):
                row['cohort_names'] = by_sex[target]
                row.pop('cohort_provenance', None)
            row['_sex_priority'] = (target, 'mixed', 'NA').index(sex)
            eligible.append(row)
        else:
            row['_sex_priority'] = {'mixed':0,'male':2,'female':2,'NA':3}[sex]
            groups[population_key(row)].append(row)
    for group in groups.values():
        sexes = {sex_of(row) for row in group}
        if (any(sex_of(row)=='mixed' and usable(row) for row in group)
                or not {'male','female'} <= sexes):
            eligible.extend(group)
            continue
        matches = defaultdict(dict)
        for row in sorted(group,key=estimate_rank):
            sex = sex_of(row)
            if sex in ('male','female'):
                matches[_comparison(row)].setdefault(sex,row)
        alternatives = []
        for strata in matches.values():
            if len(strata)==2:
                # Reported stratum risks can make an OR/HR pair usable even
                # when there is no overall reference for this disease.
                combined = _combine(strata['male'],strata['female'],disease,baseline)
                if usable(combined):
                    alternatives.append(combined)
        if alternatives:
            best = min(alternatives, key=estimate_rank)
            eligible.append(best)
            pairs.append(best['_sex_combination'])
            for row in group:
                if record_key(row) not in best['_sex_source_keys']:
                    omitted[record_key(row)] = 'Another matched pair of sex-specific estimates was selected.'
        else:
            for row in group:
                if sex_of(row) in ('NA','mixed'):
                    eligible.append(row)
                else:
                    omitted[record_key(row)] = 'No comparable pair of male and female estimates for Both.'
    if baseline and not baseline.get('p0'):
        keep = []
        for row in eligible:
            if usable(row):
                keep.append(row)
            else:
                for key in row.get('_sex_source_keys',[record_key(row)]):
                    omitted[key] = 'The measure needs a matching baseline for conversion to relative risk.'
        eligible = keep
    return eligible, dict(target=target, omitted=omitted, combined=pairs)


def attach_population(audit, population):
    """Make selection exclusions visible without deleting source rows."""
    # A legacy key may describe more than one candidate. Never mark a
    # retained record as excluded because another row used the same key.
    winners = set(audit.get('evaluated_record_keys', ())) - set(audit.get('excluded_record_keys', ()))
    reasons = {key: note for key, note in population['omitted'].items() if key not in winners}
    audit['population_selection'] = population
    for field in ('excluded_record_keys','evaluated_record_keys'):
        audit[field] = list(dict.fromkeys([*audit.get(field, []), *reasons]))
    audit.setdefault('exclusion_reasons_by_key', {}).update(reasons)
    for pair in population['combined']:
        pair['retained'] = not any(k in audit['excluded_record_keys'] for k in pair['sources'])
    return audit
