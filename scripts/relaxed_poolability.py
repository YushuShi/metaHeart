"""Offline, auditable quantitative completion under the 2026-12-28 protocol.

No source excerpts are invented and no eligibility/JBI decisions are changed.
The saved raw extraction remains the source; these are effective assumptions.
"""
from __future__ import annotations
import copy
import math
import re
from statistics import NormalDist
from scripts.p_value_guard import retract_trend_ci, trend_evidence
from scripts.pmid14717057_adjudication import adjudicated_contrast_p

VERSION = 'relaxed-poolability-2026-12-28-v3'
Z95 = NormalDist().inv_cdf(.975)
POLICY_INSTRUCTIONS = '''
QUANTITATIVE POOLABILITY POLICY (2026-12-28, takes precedence over older field requirements)
Both total sample size and case counts are optional. Never invent counts or
substitute enrollment N for the relevant model. Return null if unavailable.
Choose the highest versus lowest eligible exposure categories first, then the
most fully adjusted model for that contrast. Never rank by effect magnitude.
Classify the actual measurement for that estimate. Food, beverage, supplement
and total intake are intake measurements. A concentration measured in a
human specimen is a biospecimen measurement even for a dietary nutrient.
Exposure unit and scale, adjustment model, subgroup/stratum and direct exposure
measurement may be null/NA. Missing optional fields never alone require R3.
For RR/OR/HR/IRR, prefer the reported CI. If absent, only an exact two-sided
Wald p value for the chosen coefficient can supply the CI. Return true for
p_value_is_two_sided_wald only when the article establishes both the Wald
method and two-sided testing. Use null if unknown. Identify the source in
the p-value evidence. Preserve inequalities. Bounds, trend, interaction,
global or one-sided tests cannot supply the interval.
Assume an unstated CI level is 95%. When only CI bounds are available code uses
the geometric midpoint on the ratio scale. For a CI reported on the log-ratio
scale, return exponentiated bounds (and exponentiated midpoint if no estimate).
Leave absent direction null; code assumes higher versus lower or yes versus no
and marks it imputed in the UI. Preserve explicit direction, including inversion.
aRR/ARR, aOR/AOR and aHR/AHR are adjusted RR, OR and HR. Prefer the adjusted
estimate over the raw estimate only for the same outcome, exposure, comparison,
time and stratum; do not mix numerical fields from different estimates.
R3 runs only when quantitative fields are still inadequate after these
assumptions or the existing JBI quality rule requires full-text review.
All relevance, study design, endpoint and JBI rules remain in force.
'''


def number(value):
    if isinstance(value, bool): return None
    try: v=float(str(value).replace(',','').strip())
    except (TypeError, ValueError): return None
    return v if math.isfinite(v) else None


def canonical_ratio(value):
    label=re.sub(r'[^A-Z]+',' ',str(value or '').upper()).strip()
    if label in {'AOR','ARR','AHR','AIRR'}: return label[1:]
    label=re.sub(r'\b(?:ADJUSTED|MULTIVARIABLE|MULTIVARIATE|FULLY|CRUDE|UNADJUSTED)\b','',label).strip()
    return {'RR':'RR','RISK RATIO':'RR','RELATIVE RISK':'RR','OR':'OR','ODDS RATIO':'OR','HR':'HR','HAZARD RATIO':'HR','IRR':'IRR','INCIDENCE RATE RATIO':'IRR','RATE RATIO':'IRR','RRR':'RR'}.get(label)


def is_adjusted(record):
    label=str(record.get('reported_effect_type') or record.get('effect_type') or '')
    model=str(record.get('adjusted_model') or record.get('adjustment_model') or '')
    return bool(record.get('effect_is_adjusted') or re.fullmatch(r'a(?:OR|RR|HR|IRR)',label,re.I) or re.search(r'\badjusted\b', label,re.I) or (model.strip().lower() not in {'','na','n/a','none','unadjusted','crude'}))


def prefer_adjusted(records):
    """Choose adjusted only within identical available non-model identities."""
    if len(records)<2: return records
    fields=('effect_type','pmid','cancer','endpoint','outcome','reported_outcome','exposure','comparison_type','comparison_direction','comparison_group','reference_group','unit','scale','timing','follow_up','gender','smoking_status','stratum','subgroup','exposure_subtype','exposure_measurement_type','exposure_quantification','total_n')
    buckets={}
    for i,r in enumerate(records):
        key=tuple(str((r.get('exposure_measurement_type_original') if k=='exposure_measurement_type' and r.get('exposure_measurement_overridden') is True else r.get(k)) or '').strip().casefold() for k in fields)
        buckets.setdefault(key,[]).append(i)
    selected=[]
    for indices in buckets.values():
        adjusted=[i for i in indices if is_adjusted(records[i])]
        chosen=adjusted[0] if adjusted else indices[0]
        for i in indices:
            r=records[i]
            if adjusted and not is_adjusted(r):
                r['superseded_by_adjusted']=True
                r['adjusted_preference_reason']='Adjusted estimate is available for the same recorded exposure/outcome/contrast/time/stratum.'
            else:
                selected.append((i,r))
    return [r for _,r in sorted(selected)]


_EXACT_P = re.compile(
    r"(?:(?:p(?:[- ]?value)?\s*)?[:=]?\s*)"
    r"((?:\d+(?:\.\d*)?|\.\d+)(?:e[+-]?\d+)?)", re.I)
_NON_WALD = re.compile(
    r"[<>≤≥≈~]|\b(?:trend|interaction|heterogeneity|homogeneity|global|omnibus|"
    r"non[- ]?linearity|curvature|likelihood[- ]?ratio|log[- ]?rank|joint|ANOVA|"
    r"chi[- ]?squared?|LRT|score test|Wald omnibus|non[- ]?Wald|one[- ]?(?:sided|tailed)|"
    r"less than|greater than|at (?:most|least)|approximately|about|not exceeding|"
    r"(?:did|does) not exceed|not significant|adjusted p[- ]?value|overall test)\b", re.I)


def _literal_p(value):
    if value is None or isinstance(value, bool):
        return None
    m = _EXACT_P.fullmatch(str(value).strip().replace('−', '-'))
    if not m:
        return None
    p = float(m[1])
    return p if 0 < p < 1 else None


def exact_two_sided_wald_p(extraction):
    """Require affirmative same-coefficient and two-sided Wald provenance."""
    e = extraction
    if not isinstance(e, dict):
        return False
    p = _literal_p(e.get('p_value'))
    if p is None or e.get('p_value_imputed') or e.get('p_value_is_exact') is False:
        return False
    target = [e.get(key) for key in ('wald_inputs_same_estimate', 'p_value_targets_selected_estimate')]
    if not any(x is True for x in target) or any(x is False for x in target):
        return False
    if str(e.get('p_value_relation') or '').strip().casefold() not in {'', '=', 'eq', 'equal', 'exact'}:
        return False
    evidence = (e.get('evidence') or {}).get('p_value') or {}
    quote = evidence.get('excerpt') if isinstance(evidence, dict) else evidence
    reported = e.get('p_value_reported_as')
    text = ' '.join(str(v or '') for v in (
        e.get('p_value_method'), e.get('p_value_test'), e.get('p_value_type'),
        e.get('p_value_kind'), e.get('p_value_sidedness'), reported, quote,
    )).replace('_', ' ').replace('–', '-').replace('‑', '-')
    if _NON_WALD.search(text) or trend_evidence(e):
        return False
    if reported not in (None, ''):
        literal = _literal_p(reported)
        if literal is not None and literal != p:
            return False
    flag = e.get('p_value_is_two_sided_wald')
    if flag is False or e.get('p_value_is_two_sided') is False or e.get('p_value_is_wald') is False:
        return False
    wald = e.get('p_value_is_wald') is True or re.search(r'\bwald\b', text, re.I)
    two = e.get('p_value_is_two_sided') is True or re.search(r'\b(?:two|2)[- ]?(?:sided|tailed)\b', text, re.I)
    return flag is True or bool(wald and two)


def _wald_interval_patch(effect, p):
    """Invert a two-sided Wald test on the log ratio, using the lower tail."""
    if effect is None or effect <= 0 or math.isclose(effect, 1, rel_tol=0, abs_tol=1e-15):
        return None
    if p is None or not 0 < p / 2 < .5:
        return None
    z = -NormalDist().inv_cdf(p / 2)
    if not math.isfinite(z) or z <= 0:
        return None
    center = math.log(effect)
    se = abs(center) / z
    try:
        lower, upper = math.exp(center - Z95 * se), math.exp(center + Z95 * se)
    except OverflowError:
        return None
    if not (math.isfinite(upper) and 0 < lower < upper):
        return None
    return dict(ci_lower=lower, ci_upper=upper, ci_confidence_level=95.,
                standard_error=se, ci_imputed=True,
                ci_method='95% Wald CI from effect and two-sided p value on the log scale',
                ci_source_p_value=p, ci_source_p_value_role='exact_two_sided_target_effect')


def wald_ci_from_extraction(extraction):
    """Return only a 95% CI patch. Never replace a supplied or partial interval."""
    e = extraction
    if not isinstance(e, dict) or not canonical_ratio(e.get('effect_type')):
        return None
    if e.get('ci_lower') not in (None, '') or e.get('ci_upper') not in (None, ''):
        return None
    if not exact_two_sided_wald_p(e):
        return None
    return _wald_interval_patch(number(e.get('effect_size')), _literal_p(e.get('p_value')))


def complete(extraction, *, direction=True):
    if not isinstance(extraction,dict): return extraction
    e=extraction
    # Validate saved uncertainty before frozen/inverted or valid-CI shortcuts.
    retract_trend_ci(e)
    e['poolability_policy_version']=VERSION
    raw=e.get('effect_type'); typ=canonical_ratio(raw)
    if typ:
        e.setdefault('reported_effect_type',raw)
        if is_adjusted(e): e['effect_is_adjusted']=True
        e['effect_type']=typ
    else:
        return e  # No standardized, beta or continuous effect is relabelled a ratio.
    # Replaying a fully inverted bundle must retain its exact numerical identity.
    frozen=e.get('inversion_applied') is True
    lo,hi=number(e.get('ci_lower')),number(e.get('ci_upper'))
    scale=str(e.get('ci_scale') or e.get('confidence_interval_scale') or '').lower()
    if not frozen and lo is not None and hi is not None and lo<hi and scale in {'log','ln','log_ratio','log scale','log-ratio'}:
        try: newlo,newhi=math.exp(lo),math.exp(hi)
        except OverflowError: newlo=newhi=None
        if newlo and newhi and math.isfinite(newhi):
            e['ci_original_log_bounds']=[lo,hi]
            e['ci_lower'],e['ci_upper']=lo,hi=newlo,newhi
            e['ci_scale']='ratio'
            e['ci_scale_conversion']='Exponentiated reported log-ratio CI bounds'
    valid_ci=lo is not None and hi is not None and 0<lo<hi
    level=number(e.get('ci_confidence_level'))
    if level is None:
        ci_evidence=((e.get('evidence') or {}).get('confidence_interval') or {})
        stated=re.search(r'(?<![\d.])(\d{2}(?:\.\d+)?)\s*%\s*(?:CI|confidence|confidence interval)',str(ci_evidence.get('excerpt') or ''),re.I)
        if stated:
            level=number(stated.group(1));e['ci_confidence_level']=level
            e['ci_confidence_level_source']='Explicit confidence interval evidence'

    if valid_ci and level is None:
        level=95.;e['ci_confidence_level']=95.;e['ci_level_assumed']=True
    if level is not None and 0<level<1: level*=100.;e['ci_confidence_level']=level
    effect=number(e.get('effect_size'))
    if not frozen and effect is not None and str(e.get('effect_scale') or '').lower() in {'log','ln','log_ratio','log scale','log-ratio'}:
        try: ratio=math.exp(effect)
        except OverflowError: ratio=None
        if ratio and math.isfinite(ratio):
            e['effect_original_log_value']=effect;e['effect_size']=effect=ratio
            e['effect_scale']='ratio';e['effect_scale_conversion']='Exponentiated explicitly log-scale effect'

    if not frozen and effect is None and valid_ci:
        effect=math.exp((math.log(lo)+math.log(hi))/2)
        e['effect_size']=effect;e['effect_size_imputed']=True
        e['effect_size_imputation_method']='exp((ln(CI lower) + ln(CI upper))/2), assuming log symmetry'
    if not frozen and valid_ci and level is not None and 0<level<100 and level!=95 and effect is not None and lo<=effect<=hi:
        z=NormalDist().inv_cdf((1+level/100)/2)
        se=(math.log(hi)-math.log(lo))/(2*z)
        try: newlo,newhi=math.exp(math.log(effect)-Z95*se),math.exp(math.log(effect)+Z95*se)
        except OverflowError: newlo=newhi=None
        if newlo and newhi and math.isfinite(newhi):
            e['ci_original_reported_bounds']=[lo,hi];e['ci_original_confidence_level']=level
            e['ci_lower'],e['ci_upper']=lo,hi=newlo,newhi
            e['ci_confidence_level']=level=95.
            e['ci_level_conversion']='Two-sided Wald conversion of reported confidence level to 95% on log scale'
    coherent=e.get('wald_inputs_same_estimate') is not False and e.get('ci_targets_selected_estimate') is not False
    if not frozen and not valid_ci and e.get('ci_lower') is None and e.get('ci_upper') is None:
        # Preserve the existing signed, estimate-specific human adjudication.
        # It does not relax the ordinary exact-Wald check for any other source.
        if adjudicated_contrast_p(e):
            patch = _wald_interval_patch(effect, _literal_p(e.get('p_value')))
        else:
            patch = wald_ci_from_extraction(e)
        if patch:
            e.update(patch)
            lo, hi, level, valid_ci = patch['ci_lower'], patch['ci_upper'], 95., True
    if valid_ci and level and 0<level<100 and effect is not None and lo<=effect<=hi and coherent:
        z=NormalDist().inv_cdf((1+level/100)/2)
        se=(math.log(hi)-math.log(lo))/(2*z)
        if not frozen and e.get('p_value') is None:
            p=math.erfc(abs(math.log(effect))/se/math.sqrt(2))
            # A positive machine number is required by the existing identity contract.
            e['p_value']=max(p,5e-324)
            e['p_value_method']='two-sided Wald test from effect and 95% CI on the log scale' if level==95 else f'two-sided Wald test from effect and {level:g}% CI on the log scale'
            e['p_value_relation']=None;e['p_source_ci_role']='approximately_log_symmetric_95_percent_target_effect' if level==95 else f'{level:g}_percent_target_effect'
            e['p_value_imputed']=True;e['standard_error']=se
    if direction and not frozen and not e.get('direction_imputed'):
        comparison=str(e.get('comparison_type') or '').replace('_', ' ')
        d=str(e.get('comparison_direction') or '')
        explicit=d in {'higher_vs_lower','lower_vs_higher','per_unit_increase','yes_vs_no'} or bool(comparison and not re.search(r'^(?:unclear|unknown|unspecified|not (?:reported|stated|specified)|NA)$|(?:direction|referen[ct]e|comparator) (?:unclear|unknown|unspecified|not (?:reported|stated|specified))|(?:vs\.?|versus) (?:an? )?(?:unknown|unspecified|unstated)',comparison,re.I) and re.search(r'\b(?:versus|vs\.?|per|increase|decrease|increment|compared|relative)\b',comparison,re.I))
        if not explicit:
            binary=bool(re.search(r'\b(?:yes|no|binary|ever|never|users?|nonusers?|positive|negative|exposed|unexposed)\b',comparison,re.I))
            e.setdefault('direction_original_comparison',e.get('comparison_type'))
            e.setdefault('direction_original_value',e.get('comparison_direction'))
            e.update(comparison_type='Yes versus no' if binary else 'High versus low',comparison_direction='higher_vs_lower',needs_inversion=False,direction_imputed=True,direction_imputation_reason='Protocol default yes versus no' if binary else 'Protocol default high versus low')
        else:
            e['direction_imputed']=False
            if d not in {'higher_vs_lower','lower_vs_higher','per_unit_increase'}:
                if e.get('needs_inversion') is True: e['comparison_direction']='lower_vs_higher'
                elif re.search(r'\bper\b|increment|increase',comparison,re.I): e['comparison_direction']='per_unit_increase'
                elif re.search(r'\b(?:low|lowest|lower|no|never|nonusers?)\b.*\b(?:versus|vs|compared)\b.*\b(?:high|highest|higher|yes|users?)\b',comparison,re.I): e['comparison_direction']='lower_vs_higher'
                else: e['comparison_direction']='higher_vs_lower'
        if e.get('comparison_direction') in {'higher_vs_lower','lower_vs_higher'}:
            reverse=e['comparison_direction']=='lower_vs_higher'
            for k,v in [('comparison_group','lower' if reverse else 'higher'),('reference_group','higher' if reverse else 'lower')]:
                if not e.get(k): e[k]=v;e['comparison_labels_imputed']=True
        e.setdefault('needs_inversion',False)
    return e
