"""Auditable ChatGPT screening with a dormant DeepSeek validation track.

This module deliberately contains no PubMed discovery or cache mutation code.
It consumes the immutable ``candidates.json`` packet, writes model-specific
screening packets, and creates a ChatGPT-canonical final packet. DeepSeek V4 is
retained as a validation contract, but is inactive until Cornell enables those
models. Keeping the model runner here prevents provider-specific patches from
leaking through the rest of the application.
"""

from __future__ import annotations

from scripts.p_value_guard import attach_context, retract_trend_ci, trend_evidence

import fcntl
import json
import math
import hashlib
import os
import re
import shutil
import threading
import time
from collections import Counter
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from itertools import combinations
from pathlib import Path
from statistics import NormalDist
from typing import Any, Callable, Iterable
from urllib.parse import urlparse

from dotenv import load_dotenv
from openai import OpenAI
from effect_measure import normalize_effect_type
from scripts.relaxed_poolability import complete as complete_quantitative, prefer_adjusted, POLICY_INSTRUCTIONS, VERSION as QUANTITATIVE_POLICY_VERSION
from scripts import pdf_only_source_policy
from scripts.incidence_endpoint import PROMPT_RULE as INCIDENCE_ENDPOINT_PROMPT
from scripts.outcome_scope_policy import OUTCOME_SCOPE_INSTRUCTIONS


from automation import monthly_profile


CHATGPT_FIRST_MODEL = monthly_profile.MODELS["r1"] if monthly_profile.enabled() else "gpt-5.6-luna"
CHATGPT_SECOND_MODEL = monthly_profile.MODELS["sol"] if monthly_profile.enabled() else "gpt-5.6-sol"
CHATGPT_FULL_TEXT_MODEL = monthly_profile.MODELS["luna"] if monthly_profile.enabled() else "gpt-5.6-luna"
CLAUDE_SECOND_MODEL = monthly_profile.MODELS["opus"] if monthly_profile.enabled() else "claude-opus-5"
GEMINI_FULL_TEXT_MODEL = monthly_profile.MODELS["gemini"] if monthly_profile.enabled() else "gemini-3.7-flash"
DEEPSEEK_FIRST_MODEL = "deepseek-v4-flash"
DEEPSEEK_SECOND_MODEL = "deepseek-v4-pro"
DEEPSEEK_FULL_TEXT_MODEL = "deepseek-v4-flash"

SCREENING_PROGRESS_LAYOUT = "digest_shards_v1"
SCREENING_RESULT_SHARD_SCHEMA_VERSION = 1
SCREENING_LEGACY_MIGRATION_CHUNK_SIZE = 1000
MAX_CONSECUTIVE_RECOVERABLE_UNIT_FAILURES = 3
DEFAULT_FIRST_SCREEN_CONCURRENCY = 2
MAX_FIRST_SCREEN_CONCURRENCY = 8
DEFAULT_SECOND_SCREEN_CONCURRENCY = 2
MAX_SECOND_SCREEN_CONCURRENCY = 8
DEFAULT_FULL_TEXT_CONCURRENCY = 2
MAX_FULL_TEXT_CONCURRENCY = 2
SECOND_SCREEN_CONTEXTS_PER_CALL = 8
FULL_TEXT_CONTEXTS_PER_CALL = 4
FULL_TEXT_MAX_PROMPT_CHARACTERS = 240_000

TRACK_NAMES = ("chatgpt", "deepseek")
SUPPORTED_RUNTIME_NAMES = (*TRACK_NAMES, "claude_gemini")
DEFAULT_ACTIVE_TRACK_NAMES = ("chatgpt",)
DEEPSEEK_VALIDATION_STATUS = "pending_gateway_enablement"
DEEPSEEK_VALIDATION_REASON = (
    "DeepSeek V4 validation is pending because Cornell has not enabled "
    "deepseek-v4-flash and deepseek-v4-pro on the gateway."
)
KEY_EVIDENCE_FIELDS = (
    "effect_size",
    "effect_type",
    "ci_lower",
    "ci_upper",
)
EXTRACTION_FIELDS = (
    "effect_size",
    "effect_type",
    "ci_lower",
    "ci_upper",
    "p_value",
    "ci_confidence_level",
    "total_n",
    "cases",
    "comparison_type",
    "design",
    "timing",
    "continent",
    "country",
    "location",
    "ethnicity",
    "population",
    "gender",
    "exposure_subtype",
    "exposure_measurement_type",
    "exposure_classification_ambiguous",
    "wald_inputs_same_estimate",
    "needs_inversion",
)
EVIDENCE_FIELDS = (
    "sample_size",
    "cases",
    "effect_size",
    "confidence_interval",
    "p_value",
    "comparison",
    "design",
    "timing",
    "continent",
    "ethnicity",
    "location",
    "gender",
    "exposure_measurement",
)
EXCLUSION_CODES = frozenset(
    {
        "S2-REVIEW",
        "S2-NONPRIMARY",
        "S2-ANIMAL",
        "S2-EXPOSURE-MISMATCH",
        "S2-COMPOUND",
        "S2-DISEASE-MISMATCH",
        "S2-WRONG-OUTCOME",
        "S2-POSTDIAGNOSIS",
        "S2-MENDELIAN-RANDOMIZATION",
        "S2-GENOTYPE-INTERACTION",
        "S2-GENETIC-FOCUS",
        "S2-DIAGNOSTIC-MECHANISTIC",
        "S2-NO-TARGET-ESTIMATE",
        "S2-DUPLICATE",
    }
)
JBI_TOTALS = {"cohort": 11, "case_control": 10, "cross_sectional": 8, "rct": 13}
FIRST_SCREEN_PROTOCOL_VERSION = 12
SCREENING_PROTOCOL_VERSION = 15
WALD_RATIO_EFFECT_TYPES = frozenset({"OR", "RR", "IRR", "HR"})
WALD_95_Z = NormalDist().inv_cdf(0.975)
WALD_CONFIDENCE_INTERVAL_METHOD = (
    "95% Wald CI from effect and two-sided p value on the log scale"
)
WALD_P_VALUE_METHOD = "two-sided Wald test from effect and 95% CI on the log scale"
FULL_TEXT_MANUAL_ADJUDICATIONS_FILENAME = "full_text_manual_adjudications.json"

PDF_ONLY_R3_POLICY = "exclude-pdf-only-r3-2026-09-06"
PDF_ONLY_R3_CODE = "R3-PDF-ONLY"
PDF_ONLY_R3_REASON = (
    "Excluded by the source-format policy: the exact-identity official article "
    "explicitly declares PDF-only full text; R3 requires article text in XML or HTML, "
    "regardless of publication age."
)


def is_pdf_only_r3_source(source: dict[str, Any]) -> bool:
    """PDF availability alone never proves that readable text is unavailable."""
    try:
        pdf_only_source_policy.validate(source.get("pdf_only_proof"))
    except ValueError:
        return False
    return source.get("source_format") in {"pmc_pdf", "pmc_pdf_only_stub"}


def is_pdf_source(source: dict[str, Any]) -> bool:
    return source.get("source_format") in {"pmc_pdf", "pmc_pdf_only_stub"} or source.get("source_route") in {"pdf", "pdf_only_stub"}


def _validate_pdf_only_source_identity(source, base):
    try:
        return pdf_only_source_policy.validate(source.get("pdf_only_proof"),
            pmcid=str(base.get("pmcid") or ""), pmid=str(base.get("pmid") or ""),
            title=str(base.get("title") or ""))
    except ValueError as exc:
        raise ScreeningValidationError(str(exc)) from exc


def pdf_only_r3_exclusion(base: dict[str, Any], source: dict[str, Any]) -> dict[str, Any]:
    if not is_pdf_only_r3_source(source):
        raise ScreeningValidationError("PDF-only R3 exclusion requires an audited official PDF receipt")
    _validate_pdf_only_source_identity(source, base)
    extraction = base.get("extraction") or {}
    return {
        **base,
        "final_status": "EXCLUDE", "full_text_status": "EXCLUDE",
        "exclusion_code": PDF_ONLY_R3_CODE, "reason": PDF_ONLY_R3_REASON,
        "extraction": extraction, "jbi": base.get("jbi"),
        "missing_key_fields": missing_key_fields(extraction),
        "invalid_key_fields": invalid_key_fields(extraction),
        "pmc_source_status": source["status"],
        "pmc_source_sha256": source["sha256"],
        "third_round_status": "SKIPPED_PDF_ONLY", "third_round_model": None,
        "full_text_characters_reviewed": 0,
        "source_format_exclusion_policy": PDF_ONLY_R3_POLICY,
        "source_format_exclusion_manifest_sha256": stable_json_digest(source),
        "model_calls": 0,
    }


def _validate_pdf_only_r3_exclusion(item, base, source=None):
    if (
        item.get("source_format_exclusion_policy") != PDF_ONLY_R3_POLICY
        or item.get("final_status") != "EXCLUDE"
        or item.get("full_text_status") != "EXCLUDE"
        or item.get("exclusion_code") != PDF_ONLY_R3_CODE
        or item.get("reason") != PDF_ONLY_R3_REASON
        or item.get("third_round_status") != "SKIPPED_PDF_ONLY"
        or item.get("third_round_model") is not None
        or item.get("full_text_characters_reviewed") != 0
        or item.get("model_calls") != 0
        or item.get("extraction") != (base.get("extraction") or {})
        or item.get("jbi") != base.get("jbi")
        or not re.fullmatch(r"[0-9a-f]{64}", str(item.get("pmc_source_sha256") or ""))
        or not re.fullmatch(r"[0-9a-f]{64}", str(item.get("source_format_exclusion_manifest_sha256") or ""))
    ):
        raise ScreeningValidationError("Invalid terminal PDF-only R3 policy exclusion")
    if source is not None and (
        not is_pdf_only_r3_source(source)
        or item.get("source_format_exclusion_manifest_sha256") != stable_json_digest(source)
        or item.get("pmc_source_status") != source.get("status")
        or item.get("pmc_source_sha256") != source.get("sha256")
    ):
        raise ScreeningValidationError("PDF-only R3 exclusion has inconsistent official-source lineage")
    if source is not None:
        _validate_pdf_only_source_identity(source, base)



FIRST_SYSTEM = (
    "You are the sensitive first screening layer for a systematic review of "
    "exposures and incident cardiovascular disease. Return only the "
    "requested JSON."
)
FIRST_INSTRUCTIONS = """
Judge every context using ONLY the supplied article title, abstract, and MeSH
terms. PASS when the requested exposure and incidence of the named cardiovascular
disease endpoint are plausibly connected. A null result or missing quantitative detail is
not a reason to fail. When uncertain, PASS to the detailed screen.

FAIL only for a clear lexical false match, incidental exposure, wrong disease,
or treatment/survival/prognosis/recurrence/mechanism without incident-disease
risk. Potential Mendelian-randomization and genotype-interaction reports must
PASS here so the detailed screen can assign their explicit protocol code.

Return one result per context_id. Each reason must be one short, plain-language sentence.
"""

SECOND_SYSTEM = (
    "You are the detailed abstract screening, extraction, and JBI layer for an "
    "incident cardiovascular-disease systematic review. Return only the requested JSON."
)
SECOND_INSTRUCTIONS = """
Re-read ONLY the supplied title, abstract, and MeSH terms. Include original human
studies of the requested exposure and incidence of the exact cardiovascular
disease endpoint named in the context. Cardiovascular disease and ASCVD are
distinct composite endpoints and must not be substituted for one another or for
a component disease. Coronary heart disease, myocardial infarction, NSTEMI,
STEMI, stroke, ischemic stroke, hemorrhagic stroke, heart failure, HFrEF, HFpEF,
atrial fibrillation, peripheral artery disease, aortic stenosis, and venous
thromboembolism likewise require endpoint-specific results. Do not label a
narrow endpoint as its parent; the audited post-screen hierarchy performs that
evidence-inventory roll-up. Return exactly one result for every supplied
context_id, copying each context_id verbatim. Never combine or omit a context,
even when it is clearly excluded or every quantitative field is unavailable.
For INCLUDE, extraction and jbi must both be complete non-null objects; for
EXCLUDE, extraction and jbi must both be null. Apply exactly one of these codes
to every exclusion:

S2-REVIEW: systematic, scoping, narrative, umbrella, or meta-analysis review.
S2-NONPRIMARY: editorial, commentary, guideline, protocol, non-comparative case
report/series, correction without original results, or retracted publication.
S2-ANIMAL: exclusively animal, cell-line, organoid, xenograft, or preclinical.
S2-EXPOSURE-MISMATCH: requested exposure is absent, incidental, another concept,
or a medical treatment instead of the requested exposure.
S2-COMPOUND: target is inseparable from an index, mixture, multi-nutrient
intervention, or combined exposure with no target-specific estimate.
S2-DISEASE-MISMATCH: the named cardiovascular-disease incidence endpoint is
absent, replaced by another cardiovascular endpoint, or inseparable in a composite.
S2-WRONG-OUTCOME: only survival, mortality, recurrence, progression, treatment
response, prognosis, prevalence, or another non-incidence endpoint.
S2-POSTDIAGNOSIS: exposure is measured/administered only after diagnosis/treatment.
S2-MENDELIAN-RANDOMIZATION: Mendelian randomization or genetic-instrument analysis.
S2-GENOTYPE-INTERACTION: genotype-stratified exposure effect or gene/SNP-exposure
interaction rather than a population-wide exposure effect.
S2-GENETIC-FOCUS: other gene, mutation, SNP, expression, or genetic focus without
a population-wide exposure estimate.
S2-DIAGNOSTIC-MECHANISTIC: diagnostic, tumor-tissue, molecular mechanism, imaging,
or biomarker discrimination without evidence about developing the named disease.
S2-NO-TARGET-ESTIMATE: target incidence result cannot be separated.
S2-DUPLICATE: supplied metadata establishes a duplicate/overlapping analysis.

Do not exclude because an effect, CI, p value, sample size, or case count is
missing. For included contexts, extract only explicit evidence. Classify
exposure_subtype as whole_food, dietary_component, human_biomarker, supplement,
or mixed_or_unclear; in particular, do not treat tomato food intake, dietary
lycopene, circulating lycopene, and lycopene supplements as interchangeable.
Provide a field-specific verbatim excerpt (short, never an invented paraphrase), source
(abstract), PubMed URL, and location for every non-null value. Use null when
absent. Report country, study location, population, ethnicity, and the gender
of the relevant analytic population only when explicitly stated. Record gender
as exactly male, female, mixed, or NA; use mixed when both male and female
participants contribute to the extracted estimate, and use NA when the abstract
does not establish gender. Use NA when ethnicity or location cannot be found.
Missing gender or ethnicity alone never triggers full-text escalation. Set
exposure_classification_ambiguous true whenever the abstract does not establish
the requested exposure class/form unambiguously. Set wald_inputs_same_estimate
true when the available effect, p value and CI refer to the same target estimate;
an unreported adjustment model or stratum alone does not make them incompatible.
Report ci_confidence_level only when stated.

Total sample size and cases are optional. Report the count for this specific
analysis when available and return null when not established. Never infer
analysis sample size from a different model, cohort or exposure group.
Exposure unit/scale, adjustment model, subgroup/stratum, and direct exposure
measurement are optional and may be NA. These missing descriptors and an
unclear exposure classification must not prevent eligibility or pooling.
Extract either the CI or p value when available; both need not be reported.
Do not invent a comparison direction: when it is unstated/unclear, return null
comparison_type and false needs_inversion. Code will impute higher versus lower
or yes versus no and mark this assumption. Preserve explicitly reversed
comparisons with needs_inversion true.

Appraise JBI with cohort q1-q11, case_control q1-q10, cross_sectional q1-q8, or
rct q1-q13. Use Yes, No, Unclear, or NA; unreported methods are Unclear. Supply
q1-q13 and mark questions beyond the selected checklist NA.

Full-text escalation is determined in code after deterministic Wald completion.
It occurs only for an included PMCID context when the JBI grade remains Fair,
or a required quantitative field remains missing/invalid. Missing total N, cases, direction,
exposure classification/measurement, units, adjustment or stratum alone do not
trigger full text. Each reason must be one short, plain-language sentence.
"""

FULL_TEXT_SYSTEM = (
    "You are a full-text evidence extractor and JBI appraiser for an incident "
    "cardiovascular-disease systematic review. Return only the requested JSON."
)
FULL_TEXT_INSTRUCTIONS = """
Use ONLY the supplied PMC full text. Re-evaluate each context, recover missing
sample size/case/effect/CI/p-value information, and reperform JBI. Preserve the
second-round gender, ethnicity, and location values; if second-round Sol
recorded NA, keep NA rather than inferring any of these fields in this round.
Exclude only when the
full text establishes one of the detailed-screen S2 codes. Mendelian
randomization and genotype-interaction papers use their explicit exclusion codes.

For every value recovered or revised here, provide a short field-specific
original-article excerpt, source full_text, the matching PMC URL, and a
section/table/paragraph location. Return null for unchanged abstract values;
the code merges them from the prior extraction. Prefer the highest versus
lowest eligible exposure categories and then the most fully adjusted model
for that contrast. Never choose by magnitude or invent values. Supply q1-q13, with
non-applicable questions marked NA. Each reason must be one short, plain-language sentence. The code
will assess a ratio effect and its reported CI or an exact, two-sided Wald
p value for that same coefficient. Moderate or Good JBI is required for
default pooling. Total N, cases, exposure unit/scale, adjustment model,
subgroup/stratum and direct exposure measurement may be NA. An unclear direction
is left null for deterministic default-direction imputation with a UI marker.
Neither exposure classification nor missing optional descriptors blocks pooling.
"""


from scripts.dietary_only_policy import PROMPT as DIETARY_ONLY_PROMPT
FIRST_INSTRUCTIONS += "\n" + INCIDENCE_ENDPOINT_PROMPT + "\n"
SECOND_INSTRUCTIONS += POLICY_INSTRUCTIONS + "\n" + DIETARY_ONLY_PROMPT + "\n" + OUTCOME_SCOPE_INSTRUCTIONS
FULL_TEXT_INSTRUCTIONS += POLICY_INSTRUCTIONS + "\n" + DIETARY_ONLY_PROMPT + "\n" + OUTCOME_SCOPE_INSTRUCTIONS
SECOND_INSTRUCTIONS += "\n" + INCIDENCE_ENDPOINT_PROMPT + "\n"
FULL_TEXT_INSTRUCTIONS += "\n" + INCIDENCE_ENDPOINT_PROMPT + "\n"

class ScreeningValidationError(ValueError):
    """A model response violated the screening packet contract."""


class ScreeningGatewayError(RuntimeError):
    """A transient model-gateway failure exhausted its immediate retries."""


class ScreeningResponseError(RuntimeError):
    """A model response could not be parsed after its repair attempts."""


class UnresolvedScreeningProblems(RuntimeError):
    """Recoverable work-unit problems remained after the deferred revisit."""


class DeferredScreeningPassComplete(UnresolvedScreeningProblems):
    """Untouched R2 work was attempted; failed contexts are held for later."""

    def __init__(self, report: dict[str, Any]):
        self.report = report
        super().__init__("R2 main pass finished with explicitly deferred contexts")


class _ScreeningCallCancelled(RuntimeError):
    """A not-yet-started subcall was cancelled after its stage stopped."""


class _AdaptiveFirstScreenValidationError(ScreeningValidationError):
    """An R1 model response stayed invalid after its correction attempt."""


class _ScreeningCallGate:
    """Atomically admit model subcalls until the coordinator closes the gate."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._stopped = False

    def admit(self) -> None:
        """Admit one subcall or cooperatively cancel it before it is launched."""
        with self._lock:
            if self._stopped:
                raise _ScreeningCallCancelled(
                    "screening stage stopped before this model subcall started"
                )

    def stop(self) -> None:
        """Prevent every subsequent subcall admission."""
        with self._lock:
            self._stopped = True


RECOVERABLE_SCREENING_PROBLEMS = (
    ScreeningGatewayError,
    ScreeningResponseError,
    ScreeningValidationError,
)


def _wald_p_value_input(value: Any) -> float | None:
    """Return an exact invertible two-sided p value; reject inequalities."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        p_value = float(value)
    else:
        text = str(value).strip().lower().replace("−", "-")
        if re.search(r"[<>≤≥]", text):
            return None
        match = re.search(r"(?:\d+(?:\.\d*)?|\.\d+)(?:e[+-]?\d+)?", text)
        if not match:
            return None
        p_value = float(match.group(0))
    return p_value if math.isfinite(p_value) and 0 < p_value <= 1 else None


def wald_ratio_ci_from_effect_p(
    effect_size: Any,
    p_value: Any,
    effect_type: Any,
) -> tuple[float, float] | None:
    """Derive a 95% Wald CI for a ratio effect from a two-sided p value."""
    if str(effect_type or "").strip().upper() not in WALD_RATIO_EFFECT_TYPES:
        return None
    try:
        effect = float(effect_size)
    except (TypeError, ValueError):
        return None
    p_numeric = _wald_p_value_input(p_value)
    if (
        p_numeric is None
        or not math.isfinite(effect)
        or effect <= 0
        or math.isclose(effect, 1.0, rel_tol=0.0, abs_tol=1e-15)
    ):
        return None
    # Work in the lower tail to avoid cancellation for very small exact p values.
    lower_probability = p_numeric / 2.0
    if lower_probability <= 0:
        return None
    z_score = -NormalDist().inv_cdf(lower_probability)
    if not math.isfinite(z_score) or z_score <= 0:
        return None
    log_effect = math.log(effect)
    standard_error = abs(log_effect) / z_score
    if not math.isfinite(standard_error) or standard_error <= 0:
        return None
    margin = WALD_95_Z * standard_error
    try:
        interval = math.exp(log_effect - margin), math.exp(log_effect + margin)
    except OverflowError:
        return None
    return interval if all(math.isfinite(value) and value > 0 for value in interval) else None


def wald_p_value_from_ratio_ci(
    effect_size: Any,
    ci_lower: Any,
    ci_upper: Any,
    effect_type: Any,
) -> float | None:
    """Derive a two-sided Wald p value from a coherent ratio estimate and CI."""
    if str(effect_type or "").strip().upper() not in WALD_RATIO_EFFECT_TYPES:
        return None
    try:
        effect = float(effect_size)
        lower = float(ci_lower)
        upper = float(ci_upper)
    except (TypeError, ValueError):
        return None
    if not all(math.isfinite(value) and value > 0 for value in (effect, lower, upper)):
        return None
    if not lower < upper or not lower <= effect <= upper:
        return None
    standard_error = (math.log(upper) - math.log(lower)) / (2.0 * WALD_95_Z)
    if not math.isfinite(standard_error) or standard_error <= 0:
        return None
    z_score = abs(math.log(effect)) / standard_error
    return math.erfc(z_score / math.sqrt(2.0))


_P_VALUE_NUMBER_PATTERN = r"(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?"
_P_VALUE_LABEL_PATTERN = r"\bp(?:\s*[- ]?\s*value)?\b"
_P_VALUE_BOUND_PATTERN = (
    r"(?:[<>]=?|"
    r"(?:less|greater|lower|higher|smaller|larger)\s+than|"
    r"at\s+(?:most|least)|no\s+(?:more|less)\s+than|"
    r"no\s+(?:greater|higher|smaller|lower)\s+than|"
    r"(?:did|does|do|was|is)?\s*not\s+(?:exceed|exceeding|below)|"
    r"up\s+to|at\s+or\s+(?:below|above)|below|above|under|over|"
    r"approximately|approx\.?|about|around|[~≈≃∼])"
)


def _p_value_report_is_bounded(value: Any) -> bool:
    """Return whether the p report itself is bounded, ignoring unrelated prose."""
    text = (
        one_line(value)
        .replace("≤", "<=")
        .replace("≥", ">=")
        .replace("﹤", "<")
        .replace("﹥", ">")
    )
    if not text:
        return False
    # A model may put only ``<0.05`` or ``less than 0.05`` in the p field.
    if re.fullmatch(
        rf"\s*{_P_VALUE_BOUND_PATTERN}\s*{_P_VALUE_NUMBER_PATTERN}\s*[.;]?\s*",
        text,
        flags=re.IGNORECASE,
    ):
        return True
    # In an excerpt, require the bound to belong to a p-labelled clause.  The
    # no-digit bridge prevents an exact ``P=.03`` from inheriting an unrelated
    # later phrase such as ``participants over 50 years``.
    return bool(
        re.search(
            rf"{_P_VALUE_LABEL_PATTERN}(?:\s*\([^)]{{0,50}}\))?"
            rf"[^\d.;:]{{0,80}}?{_P_VALUE_BOUND_PATTERN}\s*"
            rf"{_P_VALUE_NUMBER_PATTERN}",
            text,
            flags=re.IGNORECASE,
        )
    )


def _p_value_report_is_special_test(value: Any) -> bool:
    """Identify p values for tests that cannot parameterize a ratio Wald CI."""
    text = one_line(value).casefold()
    return bool(
        re.search(
            r"\b(?:linear|non[- ]?linear|dose[- ]response)?\s*trend\b|"
            r"\bnon[- ]?linearity\b|\bcurvature\b|"
            r"\binteraction\b|\bheterogeneity\b|\bhomogeneity\b|"
            r"\b(?:global|overall|joint|omnibus)[- ]+(?:test|p(?:[- ]?value)?)\b|"
            r"\b(?:likelihood[- ]?ratio|log[- ]?rank|score)[- ]*(?:test)?\b|"
            r"\b(?:anova|analysis\s+of\s+variance|chi[- ]?squared?|lrt)\b|"
            r"\b(?:fisher(?:'s)?\s+exact|kruskal[- ]wallis|mann[- ]whitney|"
            r"wilcoxon|cochran(?:'s)?\s+q)[- ]*(?:test)?\b|"
            r"\b(?:goodness[- ]of[- ]fit|proportional[- ]hazards|schoenfeld)\b|"
            r"\bone[- ]sided\b|\bone[- ]tailed\b",
            text,
        )
    )


def _p_value_report_is_qualitative(value: Any) -> bool:
    """Identify threshold/word-only significance claims, not numeric reports."""
    return bool(
        re.search(
            r"\b(?:not\s+statistically\s+significant|not\s+significant|"
            r"non[- ]?significant|nonsignificant|significance\s+(?:level|threshold)|"
            r"alpha\s+(?:level|threshold))\b|"
            rf"{_P_VALUE_LABEL_PATTERN}(?:\s*\([^)]{{0,50}}\))?"
            r"[^.;]{0,80}\b(?:unavailable|not\s+(?:reported|available|provided|"
            r"given|stated|estimable)|unknown|unclear|could\s+not\s+be\s+estimated)\b",
            one_line(value),
            flags=re.IGNORECASE,
        )
    )


def _p_value_supports_exact_two_sided_target(extraction: dict[str, Any]) -> bool:
    """Reject bounds and tests that do not identify the target coefficient."""
    excerpt = one_line(
        (((extraction.get("evidence") or {}).get("p_value") or {}).get("excerpt"))
    ).casefold()
    reported = one_line(extraction.get("p_value_reported_as")).casefold()
    combined = f"{reported} {excerpt}"
    if not extraction.get("p_value_is_exact"):
        return False
    if (
        _p_value_report_is_bounded(reported)
        or _p_value_report_is_bounded(excerpt)
        or _p_value_report_is_special_test(combined)
        or _p_value_report_is_qualitative(combined)
    ):
        return False
    return True


def _ci_supports_two_sided_wald(extraction: dict[str, Any]) -> bool:
    """Require an explicitly 95% non-specialized CI for reverse Wald completion."""
    if extraction.get("ci_confidence_level") != 95.0:
        return False
    # Do not overwrite a nonempty report that was deliberately normalized to
    # null (for example, ``not statistically significant at 0.05``).  A truly
    # absent or explicit missing-value marker may still be derived from a CI.
    reported = one_line(extraction.get("p_value_reported_as"))
    if reported and reported.casefold() not in {
        "na", "n/a", "nr", "not reported", "not available", "unknown",
        "unclear", "none", "null",
    }:
        return False
    excerpt = one_line(
        (((extraction.get("evidence") or {}).get("confidence_interval") or {}).get("excerpt"))
    ).casefold()
    if re.search(
        r"\b(?:profile[- ]likelihood|bootstrap(?:ped)?|credible|bayesian|exact)\b",
        excerpt,
    ):
        return False
    return extraction.get("wald_inputs_same_estimate") is True


def _legacy_add_wald_derivations(extraction: dict[str, Any] | None) -> tuple[bool, bool]:
    """Fill a wholly missing CI and/or p value, retaining method provenance."""
    if not isinstance(extraction, dict):
        return False, False
    retract_trend_ci(extraction)
    ci_added = False
    p_is_exact = _p_value_supports_exact_two_sided_target(extraction)
    same_estimate = extraction.get("wald_inputs_same_estimate") is True
    if (
        extraction.get("ci_lower") is None
        and extraction.get("ci_upper") is None
        and not trend_evidence(extraction)
        and p_is_exact
        and same_estimate
    ):
        interval = wald_ratio_ci_from_effect_p(
            extraction.get("effect_size"),
            extraction.get("p_value"),
            extraction.get("effect_type"),
        )
        if interval is not None:
            extraction["ci_lower"], extraction["ci_upper"] = interval
            extraction["ci_method"] = WALD_CONFIDENCE_INTERVAL_METHOD
            extraction["ci_source_p_value"] = extraction.get("p_value")
            extraction["ci_confidence_level"] = 95.0
            extraction.setdefault("wald_derivations", []).append(
                {
                    "formula_version": 1,
                    "output": "ci_lower,ci_upper",
                    "effect_size": extraction.get("effect_size"),
                    "effect_type": extraction.get("effect_type"),
                    "two_sided_p_value": extraction.get("p_value"),
                    "same_estimate": True,
                }
            )
            ci_added = True
    p_added = False
    if (
        extraction.get("p_value") is None
        and _ci_supports_two_sided_wald(extraction)
    ):
        p_value = wald_p_value_from_ratio_ci(
            extraction.get("effect_size"),
            extraction.get("ci_lower"),
            extraction.get("ci_upper"),
            extraction.get("effect_type"),
        )
        if p_value is not None:
            extraction["p_value"] = p_value
            extraction["p_value_method"] = WALD_P_VALUE_METHOD
            extraction.setdefault("wald_derivations", []).append(
                {
                    "formula_version": 1,
                    "output": "p_value",
                    "effect_size": extraction.get("effect_size"),
                    "effect_type": extraction.get("effect_type"),
                    "ci_lower": extraction.get("ci_lower"),
                    "ci_upper": extraction.get("ci_upper"),
                    "ci_confidence_level": 95.0,
                    "same_estimate": True,
                }
            )
            p_added = True
    return ci_added, p_added


def add_wald_derivations(extraction: dict[str, Any] | None) -> tuple[bool, bool]:
    """Apply the user's deterministic policy before quantitative gates."""
    if not isinstance(extraction, dict):
        return False, False
    missing_ci = extraction.get("ci_lower") is None and extraction.get("ci_upper") is None
    missing_p = extraction.get("p_value") is None
    complete_quantitative(extraction, direction=False)
    for output, added in (("ci_lower,ci_upper", missing_ci and extraction.get("ci_lower") is not None), ("p_value", missing_p and extraction.get("p_value") is not None)):
        if added:
            extraction.setdefault("wald_derivations", []).append({"formula_version": 2, "policy_version": QUANTITATIVE_POLICY_VERSION,
                "output": output, "effect_size": extraction.get("effect_size"), "effect_type": extraction.get("effect_type"),
                "ci_lower": extraction.get("ci_lower"), "ci_upper": extraction.get("ci_upper"),
                "ci_confidence_level": extraction.get("ci_confidence_level"), "two_sided_p_value": extraction.get("p_value"),
                "same_estimate": True})
    if extraction.get("direction_imputed"):
        extraction["effect_direction_imputed"] = True
        extraction["effect_direction_imputation_reason"] = extraction.get("direction_imputation_reason")
    return (missing_ci and extraction.get("ci_lower") is not None and extraction.get("ci_upper") is not None,
            missing_p and extraction.get("p_value") is not None)


@dataclass(frozen=True)
class TrackRuntime:
    name: str
    client: Any
    first_model: str
    second_model: str
    full_text_model: str
    api_style: str

    def model_for(self, stage: str) -> str:
        return {
            "first": self.first_model,
            "second": self.second_model,
            "full_text": self.full_text_model,
        }[stage]


def configure_runtime(
    name: str,
    repo_root: Path,
    client_factory: Callable[..., Any] = OpenAI,
) -> TrackRuntime:
    """Create an isolated track client on the shared Cornell LiteLLM gateway."""
    if name not in SUPPORTED_RUNTIME_NAMES:
        raise ValueError(f"Unknown screening track: {name}")
    load_dotenv(repo_root / "mykey.env", override=True)
    key = os.getenv("CORNELL_API_KEY") or os.getenv("Cornell_API_Key")
    base_url = os.getenv("CORNELL_API_BASE_URL") or os.getenv("API_Base_URI")
    if not key:
        raise RuntimeError(
            "CORNELL_API_KEY (or Cornell_API_Key in mykey.env) is not configured"
        )
    if not base_url:
        raise RuntimeError(
            "CORNELL_API_BASE_URL (or API_Base_URI in mykey.env) is not configured"
        )
    raw_timeout = os.getenv("LLM_REQUEST_TIMEOUT_SECONDS", "600").strip()
    try:
        request_timeout = float(raw_timeout)
    except ValueError as exc:
        raise RuntimeError(
            "LLM_REQUEST_TIMEOUT_SECONDS must be a positive finite number"
        ) from exc
    if not math.isfinite(request_timeout) or request_timeout <= 0:
        raise RuntimeError(
            "LLM_REQUEST_TIMEOUT_SECONDS must be a positive finite number"
        )
    # Application-level durable usage checkpoints, adaptive splitting, and the
    # stage circuit breaker own retry behavior.  Disable hidden SDK retries so
    # a single logical attempt cannot fan out into unaccounted requests.
    client = client_factory(
        api_key=key,
        base_url=base_url,
        timeout=request_timeout,
        max_retries=0,
    )

    if name == "chatgpt":
        return TrackRuntime(
            name="chatgpt",
            client=client,
            first_model=CHATGPT_FIRST_MODEL,
            second_model=CHATGPT_SECOND_MODEL,
            full_text_model=CHATGPT_FULL_TEXT_MODEL,
            api_style="responses",
        )
    if name == "claude_gemini":
        return TrackRuntime(
            name=name,
            client=client,
            first_model=CHATGPT_FIRST_MODEL,
            second_model=os.getenv("CLAUDE_SECOND_SCREEN_MODEL", CLAUDE_SECOND_MODEL),
            full_text_model=os.getenv("GEMINI_FULL_TEXT_MODEL", GEMINI_FULL_TEXT_MODEL),
            api_style="chat_completions",
        )
    if name == "deepseek":
        return TrackRuntime(
            name="deepseek",
            client=client,
            first_model=os.getenv("DEEPSEEK_FIRST_SCREEN_MODEL", DEEPSEEK_FIRST_MODEL),
            second_model=os.getenv("DEEPSEEK_SECOND_SCREEN_MODEL", DEEPSEEK_SECOND_MODEL),
            full_text_model=os.getenv("DEEPSEEK_FULL_TEXT_MODEL", DEEPSEEK_FULL_TEXT_MODEL),
            api_style="chat_completions",
        )
    raise AssertionError("validated screening track was not configured")


def utc_now() -> str:
    return datetime.now().astimezone().isoformat()


def load_json(path: Path, default: Any) -> Any:
    try:
        with path.open(encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, json.JSONDecodeError):
        return default


def save_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    with temporary.open("w", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=False, indent=2)
    temporary.replace(path)


def validation_status_packet(
    candidates: dict[str, Any],
    active_tracks: Iterable[str] = DEFAULT_ACTIVE_TRACK_NAMES,
    *,
    completed: bool = False,
) -> dict[str, Any]:
    """Describe the primary/validation state without fabricating model results."""
    tracks = tuple(dict.fromkeys(str(name) for name in active_tracks))
    unknown = sorted(set(tracks) - set(TRACK_NAMES))
    if unknown or "chatgpt" not in tracks:
        raise ValueError(
            "Active screening tracks must include chatgpt and contain only known tracks"
        )
    deepseek_active = "deepseek" in tracks
    status = "completed" if deepseek_active and completed else (
        "active" if deepseek_active else DEEPSEEK_VALIDATION_STATUS
    )
    return {
        "schema_version": 1,
        "created_at": utc_now(),
        "publication_date_start": candidates.get("publication_date_start"),
        "publication_date_end": candidates.get("publication_date_end"),
        "screening_mode": "dual" if deepseek_active else "chatgpt_only",
        "canonical_track": "chatgpt",
        "active_tracks": list(tracks),
        "validation": {
            "track": "deepseek",
            "role": "validation_only",
            "status": status,
            "reason": "" if deepseek_active else DEEPSEEK_VALIDATION_REASON,
            "results_available": bool(deepseek_active and completed),
            "required_models": {
                "first": DEEPSEEK_FIRST_MODEL,
                "second": DEEPSEEK_SECOND_MODEL,
                "full_text": DEEPSEEK_FULL_TEXT_MODEL,
            },
        },
    }


def write_validation_status(
    output_dir: Path,
    candidates: dict[str, Any],
    active_tracks: Iterable[str] = DEFAULT_ACTIVE_TRACK_NAMES,
    *,
    completed: bool = False,
) -> dict[str, Any]:
    packet = validation_status_packet(
        candidates, active_tracks, completed=completed
    )
    save_json(output_dir / "validation_status.json", packet)
    return packet


def screening_input_digest(stage: str, model: str, payload: Any) -> str:
    """Bind resumable packets to their exact source data and screening contract."""
    contracts = {
        "first": (FIRST_SYSTEM, FIRST_INSTRUCTIONS),
        "second": (SECOND_SYSTEM, SECOND_INSTRUCTIONS),
        "full_text": (FULL_TEXT_SYSTEM, FULL_TEXT_INSTRUCTIONS),
    }
    system, instructions = contracts[stage]
    canonical = {
        "protocol_version": FIRST_SCREEN_PROTOCOL_VERSION if stage == "first" else SCREENING_PROTOCOL_VERSION,
        "stage": stage,
        "model": model,
        **monthly_profile.effort_record(model),
        "system": system,
        "instructions": instructions,
        "response_schema": response_schema(stage),
        "payload": payload,
    }
    encoder = json.JSONEncoder(
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    digest = hashlib.sha256()
    for chunk in encoder.iterencode(canonical):
        digest.update(chunk.encode("utf-8"))
    return digest.hexdigest()


def first_input_digest(candidates: dict[str, Any], model: str) -> str:
    """Return the canonical first-screen digest for an immutable candidate packet."""
    return screening_input_digest(
        "first",
        model,
        {"candidates": candidates},
    )


def first_context_input_digests(
    candidates: dict[str, Any],
    model: str,
) -> dict[str, str]:
    """Bind each first-round result to its complete semantic context input.

    Transport batching is deliberately excluded: a context may be safely carried
    between candidate generations only when its article record, exact context,
    validation metadata, model, prompt contract, and response schema are unchanged.
    Sibling candidate contexts are excluded so an added/removed Vitamin K3 context
    cannot invalidate an otherwise identical atomic context for the same PMID.
    """
    expected = expected_contexts(candidates)
    articles = _article_lookup(candidates)
    digests: dict[str, str] = {}
    for cid, base in expected.items():
        article = articles.get(base["pmid"], {})
        article_input = {
            key: value
            for key, value in article.items()
            if key != "candidate_contexts"
        }
        validation_context = {
            key: value
            for key, value in base.items()
            if not key.startswith("_")
        }
        digests[cid] = screening_input_digest(
            "first",
            model,
            {
                "article": article_input,
                "context": validation_context,
            },
        )
    return digests


def second_input_digest(
    candidates: dict[str, Any],
    first_packet: dict[str, Any],
    model: str,
) -> str:
    """Bind a second screen to the exact candidate and first-screen packets."""
    return screening_input_digest(
        "second",
        model,
        {
            "candidates": candidates,
            "first_model": first_packet.get("model"),
            "first_input_digest": first_packet.get("input_digest"),
            "first_results": first_packet.get("results", []),
        },
    )


def full_text_source_manifest(
    sources: dict[str, dict[str, Any]],
    relevant_pmcids: Iterable[str],
) -> dict[str, dict[str, Any]]:
    """Create a durable, content-bound manifest without retaining PMC article text."""
    manifest: dict[str, dict[str, Any]] = {}
    for pmcid in sorted({str(value or "") for value in relevant_pmcids}):
        source = sources.get(pmcid) or {
            "status": "no_pmcid" if not pmcid else "unavailable",
            "text": "",
            "error": "",
        }
        text = str(source.get("text") or "")
        manifest[pmcid] = {
            "status": str(source.get("status") or "unavailable"),
            "characters": len(text),
            "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
            "error": one_line(source.get("error") or "")[:500],
            "prevalidated": bool(source.get("prevalidated")),
            "source_format": one_line(source.get("source_format") or ""),
            "source_route": one_line(source.get("source_route") or ""),
            "raw_sha256": one_line(source.get("raw_sha256") or ""),
            "validation_digest": one_line(
                source.get("validation_digest") or ""
            ),
            "receipt_ledger_sha256": one_line(
                source.get("receipt_ledger_sha256") or ""
            ),
        }
        # Preserve the exact shape of all historical source manifests.
        if source.get("pdf_only_proof") is not None:
            manifest[pmcid]["pdf_only_proof"] = source["pdf_only_proof"]
    return manifest


def stable_json_digest(payload: Any) -> str:
    """Hash a durable JSON object using the packet canonicalization contract."""
    encoder = json.JSONEncoder(
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    digest = hashlib.sha256()
    for chunk in encoder.iterencode(payload):
        digest.update(chunk.encode("utf-8"))
    return digest.hexdigest()


def full_text_input_digest(
    second_packet: dict[str, Any],
    model: str,
    source_manifest: dict[str, dict[str, Any]],
    manual_adjudications: dict[str, dict[str, Any]] | None = None,
) -> str:
    """Bind a full-text screen to its second screen and hashed PMC inputs."""
    payload: dict[str, Any] = {
        "second_model": second_packet.get("model"),
        "second_input_digest": second_packet.get("input_digest"),
        "second_results": second_packet.get("results", []),
        "source_manifest": source_manifest,
    }
    manual_digest = manual_full_text_adjudications_digest(manual_adjudications)
    if manual_digest is not None:
        payload["manual_full_text_adjudications_digest"] = manual_digest
    return screening_input_digest(
        "full_text",
        model,
        payload,
    )


def manual_full_text_adjudications_digest(
    adjudications: dict[str, dict[str, Any]] | None,
) -> str | None:
    """Return a stable digest for the operational manual-adjudication content."""
    if not adjudications:
        return None
    records = [
        {
            "context_id": context_id,
            "full_text_status": adjudications[context_id].get("full_text_status"),
            "exclusion_code": adjudications[context_id].get("exclusion_code"),
            "reason": adjudications[context_id].get("reason"),
            "recorded_at": adjudications[context_id].get("recorded_at"),
        }
        for context_id in sorted(adjudications)
    ]
    encoded = json.dumps(
        records,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def empty_usage(model: str) -> dict[str, Any]:
    return {
        "model": model,
        **monthly_profile.effort_record(model),
        "calls": 0,
        "input_tokens": 0,
        "cached_input_tokens": 0,
        "output_tokens": 0,
        "reasoning_tokens": 0,
        "by_exposure": {},
    }


_USAGE_LOCK = threading.Lock()


def _usage_value(value: Any, name: str, default: Any = None) -> Any:
    if isinstance(value, dict):
        return value.get(name, default)
    return getattr(value, name, default)


def _allocated_tokens(total: int, weights: dict[str, int]) -> dict[str, int]:
    """Allocate integer tokens by context count while preserving the exact total."""
    positive = {
        str(name): int(weight)
        for name, weight in weights.items()
        if str(name) and int(weight) > 0
    }
    denominator = sum(positive.values())
    if total <= 0 or denominator <= 0:
        return {name: 0 for name in positive}
    allocated = {
        name: total * weight // denominator for name, weight in positive.items()
    }
    remainder = total - sum(allocated.values())
    order = sorted(
        positive,
        key=lambda name: (-(total * positive[name] % denominator), name.casefold()),
    )
    for name in order[:remainder]:
        allocated[name] += 1
    return allocated


def _add_usage(
    usage: dict[str, Any],
    response: Any,
    exposure_weights: dict[str, int] | None = None,
) -> None:
    raw = getattr(response, "usage", None)
    input_tokens = int(
        _usage_value(raw, "input_tokens")
        or _usage_value(raw, "prompt_tokens")
        or 0
    )
    output_tokens = int(
        _usage_value(raw, "output_tokens")
        or _usage_value(raw, "completion_tokens")
        or 0
    )
    input_details = (
        _usage_value(raw, "input_tokens_details")
        or _usage_value(raw, "prompt_tokens_details")
    )
    cached_input = int(
        _usage_value(input_details, "cached_tokens")
        or _usage_value(raw, "cache_read_input_tokens")
        or _usage_value(raw, "prompt_cache_hit_tokens")
        or 0
    )
    cached_input = min(max(0, cached_input), max(0, input_tokens))
    output_details = (
        _usage_value(raw, "output_tokens_details")
        or _usage_value(raw, "completion_tokens_details")
    )
    reasoning = int(_usage_value(output_details, "reasoning_tokens", 0) or 0)
    weights = exposure_weights or {}
    cached_allocated = _allocated_tokens(cached_input, weights)
    uncached_allocated = _allocated_tokens(input_tokens - cached_input, weights)
    output_allocated = _allocated_tokens(output_tokens, weights)
    reasoning_allocated = _allocated_tokens(reasoning, weights)
    with _USAGE_LOCK:
        usage["calls"] = int(usage.get("calls") or 0) + 1
        usage["input_tokens"] = int(usage.get("input_tokens") or 0) + input_tokens
        usage["cached_input_tokens"] = (
            int(usage.get("cached_input_tokens") or 0) + cached_input
        )
        usage["output_tokens"] = int(usage.get("output_tokens") or 0) + output_tokens
        usage["reasoning_tokens"] = int(usage.get("reasoning_tokens") or 0) + reasoning
        by_exposure = usage.setdefault("by_exposure", {})
        for exposure in sorted(weights, key=str.casefold):
            entry = by_exposure.setdefault(
                exposure,
                {
                    "calls": 0,
                    "input_tokens": 0,
                    "cached_input_tokens": 0,
                    "output_tokens": 0,
                    "reasoning_tokens": 0,
                },
            )
            entry["calls"] = int(entry.get("calls") or 0) + 1
            entry["input_tokens"] = int(entry.get("input_tokens") or 0) + (
                cached_allocated.get(exposure, 0)
                + uncached_allocated.get(exposure, 0)
            )
            entry["cached_input_tokens"] = int(
                entry.get("cached_input_tokens") or 0
            ) + cached_allocated.get(exposure, 0)
            entry["output_tokens"] = int(entry.get("output_tokens") or 0) + (
                output_allocated.get(exposure, 0)
            )
            entry["reasoning_tokens"] = int(
                entry.get("reasoning_tokens") or 0
            ) + reasoning_allocated.get(exposure, 0)


def _usage_snapshot(usage: dict[str, Any]) -> dict[str, Any]:
    """Copy shared usage under its lock with deterministic exposure ordering."""
    with _USAGE_LOCK:
        return {
            **usage,
            "by_exposure": {
                exposure: dict(usage.get("by_exposure", {})[exposure])
                for exposure in sorted(
                    usage.get("by_exposure", {}),
                    key=str.casefold,
                )
            },
        }


def json_from_text(value: str) -> dict[str, Any]:
    text = str(value or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
        text = re.sub(r"\s*```$", "", text)
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        start, end = text.find("{"), text.rfind("}")
        if start < 0 or end <= start:
            raise
        payload = json.loads(text[start : end + 1])
    if not isinstance(payload, dict):
        raise ScreeningValidationError("Model response must be a JSON object")
    return payload


def _nullable(*types: str) -> dict[str, Any]:
    return {"type": list(types) + ["null"]}


def _evidence_schema() -> dict[str, Any]:
    entry = {
        "type": ["object", "null"],
        "properties": {
            "excerpt": {"type": "string"},
            "source": {"type": "string", "enum": ["abstract", "full_text"]},
            "url": {"type": "string"},
            "location": {"type": "string"},
        },
        "required": ["excerpt", "source", "url", "location"],
        "additionalProperties": False,
    }
    return {
        "type": "object",
        "properties": {field: entry for field in EVIDENCE_FIELDS},
        "required": list(EVIDENCE_FIELDS),
        "additionalProperties": False,
    }


def _extraction_schema() -> dict[str, Any]:
    properties = {
        "effect_size": _nullable("number"),
        "effect_type": _nullable("string"),
        "ci_lower": _nullable("number"),
        "ci_upper": _nullable("number"),
        "ci_scale": _nullable("string"),
        "effect_scale": _nullable("string"),
        "p_value": _nullable("number", "string"),
        "ci_confidence_level": _nullable("number"),
        "total_n": _nullable("number"),
        "cases": _nullable("number"),
        "comparison_type": _nullable("string"),
        "design": _nullable("string"),
        "timing": _nullable("string"),
        "continent": _nullable("string"),
        "country": _nullable("string"),
        "location": _nullable("string"),
        "ethnicity": _nullable("string"),
        "population": _nullable("string"),
        "gender": {
            "type": ["string", "null"],
            "enum": ["male", "female", "mixed", "NA", None],
        },
        "exposure_subtype": {
            "type": "string",
            "enum": [
                "whole_food",
                "dietary_component",
                "human_biomarker",
                "supplement",
                "mixed_or_unclear",
            ],
        },
        "exposure_measurement_type": {
            "type": ["string", "null"],
            "enum": ["dietary_intake", "human_biospecimen", "unclear", "NA", None],
        },
        "exposure_classification_ambiguous": {"type": "boolean"},
        "wald_inputs_same_estimate": {"type": "boolean"},
        "p_value_is_two_sided_wald": _nullable("boolean"),
        "needs_inversion": {"type": "boolean"},
        "evidence": _evidence_schema(),
    }
    return {
        "type": ["object", "null"],
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }


def _jbi_schema() -> dict[str, Any]:
    answers = {f"q{index}": {"type": "string", "enum": ["Yes", "No", "Unclear", "NA"]} for index in range(1, 14)}
    return {
        "type": ["object", "null"],
        "properties": {
            "checklist_type": {
                "type": "string",
                "enum": list(JBI_TOTALS),
            },
            "answers": {
                "type": "object",
                "properties": answers,
                "required": list(answers),
                "additionalProperties": False,
            },
        },
        "required": ["checklist_type", "answers"],
        "additionalProperties": False,
    }


def response_schema(stage: str) -> dict[str, Any]:
    if stage == "first":
        item_properties = {
            "context_id": {"type": "string"},
            "decision": {"type": "string", "enum": ["PASS", "FAIL"]},
            "reason": {"type": "string"},
        }
    elif stage == "second":
        item_properties = {
            "context_id": {"type": "string"},
            "eligibility": {"type": "string", "enum": ["INCLUDE", "EXCLUDE"]},
            "exclusion_code": {"type": ["string", "null"]},
            "reason": {"type": "string"},
            "extraction": _extraction_schema(),
            "jbi": _jbi_schema(),
        }
    elif stage == "full_text":
        item_properties = {
            "context_id": {"type": "string"},
            "status": {"type": "string", "enum": ["INCLUDE", "EXCLUDE"]},
            "exclusion_code": {"type": ["string", "null"]},
            "reason": {"type": "string"},
            "extraction": _extraction_schema(),
            "jbi": _jbi_schema(),
        }
    else:
        raise ValueError(stage)
    schema = {
        "type": "object",
        "properties": {
            "results": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": item_properties,
                    "required": list(item_properties),
                    "additionalProperties": False,
                },
            }
        },
        "required": ["results"],
        "additionalProperties": False,
    }
    return {
        "type": "json_schema",
        "name": f"monthly_{stage}_screen",
        "strict": True,
        "schema": schema,
    }


def _json_output_contract_prompt(
    prompt: str,
    schema: dict[str, Any],
) -> str:
    return (
        prompt
        + "\n\nOUTPUT CONTRACT:\nReturn exactly one JSON object matching this JSON Schema. "
        "Include every required property, use null for unavailable values, and do not add prose.\n"
        + json.dumps(schema["schema"], ensure_ascii=False, separators=(",", ":"))
    )


def call_json(
    runtime: TrackRuntime,
    stage: str,
    system: str,
    prompt: str,
    usage: dict[str, Any],
    *,
    exposure_weights: dict[str, int] | None = None,
    on_usage: Callable[[], None] | None = None,
    max_attempts: int = 3,
) -> dict[str, Any]:
    """Call Responses for ChatGPT and an isolated compatible client for DeepSeek."""
    model = runtime.model_for(stage)
    schema = response_schema(stage)
    contracted_prompt = _json_output_contract_prompt(prompt, schema)
    last_error: Exception | None = None
    if max_attempts < 1:
        raise ValueError("max_attempts must be positive")
    for attempt in range(max_attempts):
        try:
            if runtime.api_style == "responses":
                response = runtime.client.responses.create(
                    model=model,
                    **monthly_profile.request_options(model, responses=True),
                    instructions=system,
                    input=contracted_prompt,
                    text={"format": schema},
                    store=False,
                )
                content = response.output_text
            elif runtime.api_style == "chat_completions":
                response = runtime.client.chat.completions.create(
                    model=model,
                    **monthly_profile.request_options(model),
                    messages=[
                        {"role": "system", "content": system},
                        {"role": "user", "content": contracted_prompt},
                    ],
                    response_format={"type": "json_object"},
                    max_tokens=8192 if stage == "first" else 32768,
                )
                content = response.choices[0].message.content
            else:
                raise RuntimeError(f"Unsupported API style: {runtime.api_style}")
            reported = monthly_profile.reported_effort(response)
            if monthly_profile.requested_effort(model):
                with _USAGE_LOCK:
                    counts = usage.setdefault("reasoning_effort_reported_counts", {})
                    key = reported if reported is not None else "unreported"
                    counts[key] = counts.get(key, 0) + 1
            _add_usage(usage, response, exposure_weights)
            if on_usage is not None:
                try:
                    on_usage()
                except OSError as exc:  # never repeat a billed call for a local I/O error
                    print(f"WARNING: usage checkpoint could not be written: {exc}", flush=True)
            monthly_profile.verify_reported(model, getattr(response, "model", None), reported)
            return json_from_text(content)
        except monthly_profile.ResponsePolicyMismatch:
            raise
        except Exception as exc:  # pragma: no cover - retry timing is integration-only
            last_error = exc
            if _is_transient_gateway_error(exc):
                raise ScreeningGatewayError(
                    f"{runtime.name} {stage} gateway call failed: {exc}"
                ) from exc
            if attempt < max_attempts - 1:
                time.sleep(2**attempt)
    message = f"{runtime.name} {stage} call failed after retries: {last_error}"
    if _is_transient_gateway_error(last_error):
        raise ScreeningGatewayError(message) from last_error
    if isinstance(last_error, (json.JSONDecodeError, ScreeningValidationError)):
        raise ScreeningResponseError(message) from last_error
    raise RuntimeError(message) from last_error


def _is_transient_gateway_error(error: Exception | None) -> bool:
    """Distinguish retryable transport/gateway failures from bad model output."""
    if error is None:
        return False
    if isinstance(error, (ConnectionError, TimeoutError)):
        return True
    module = type(error).__module__.casefold()
    name = type(error).__name__.casefold()
    message = str(error).casefold()
    if module.startswith(("httpx", "httpcore")):
        return True
    if any(
        token in name
        for token in (
            "apiconnection",
            "apitimeout",
            "ratelimit",
            "internalserver",
            "serviceunavailable",
        )
    ):
        return True
    status_code = getattr(error, "status_code", None)
    if status_code == 429 or isinstance(status_code, int) and status_code >= 500:
        return True
    return any(
        token in message
        for token in (
            "connection error",
            "connection reset",
            "connection refused",
            "timed out",
            "timeout",
            "rate limit",
            "too many requests",
            "bad gateway",
            "service unavailable",
            "gateway timeout",
            "temporarily unavailable",
        )
    )


def context_id(pmid: str, exposure: str, cancer: str) -> str:
    return f"{pmid}|{exposure}|{cancer}"


def one_line(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def one_sentence(value: Any) -> str:
    result = one_line(value)
    if not result:
        raise ScreeningValidationError("A non-empty one-sentence reason is required")
    # ``St. John's wort`` is one exposure name, not a sentence boundary. Keep
    # the exception deliberately narrow so genuinely separate sentences still
    # fail the strict one-sentence contract.
    sentence_scan = re.sub(
        r"\bSt\.(?=\s+John(?:['’]s)?\b)",
        "St",
        result,
        flags=re.IGNORECASE,
    )
    # Protect a small set of ordinary abbreviations, genus initials, and
    # multi-initial abbreviations before looking for any terminal mark followed
    # by more prose.
    sentence_scan = re.sub(
        r"\b(?:e\.g|i\.e|et\s+al|vs|Dr|Mr|Mrs|Ms|Prof|Fig|No)\.",
        lambda match: match.group(0).replace(".", ""),
        sentence_scan,
        flags=re.IGNORECASE,
    )
    sentence_scan = re.sub(
        r"\b[A-Z]\.(?=\s+[a-z][A-Za-z-]*\b)",
        lambda match: match.group(0).replace(".", ""),
        sentence_scan,
    )
    sentence_scan = re.sub(
        r"\b(?:[A-Z]\.){2,}",
        lambda match: match.group(0).replace(".", ""),
        sentence_scan,
    )
    if re.search(
        r"[.!?](?:[\"')\]]*)\s+\S",
        sentence_scan,
    ):
        raise ScreeningValidationError(f"Reason contains multiple sentences: {result!r}")
    if result[-1] not in ".!?":
        result += "."
    return result


def protocol_exclusion(article: dict[str, Any]) -> tuple[str, str] | None:
    text = " ".join(
        [
            str(article.get("title") or ""),
            str(article.get("abstract") or ""),
            " ".join(str(value) for value in article.get("mesh", [])),
        ]
    ).casefold()
    text = text.translate(str.maketrans({"–": "-", "—": "-", "−": "-", "×": "x"}))
    if re.search(
        r"\bmendelian randomi[sz]ation\b|"
        r"\b(?:two[- ]sample|bidirectional|multivariable)\s+mr\b|"
        r"\bmr\s+(?:analysis|study|design|approach)\b|"
        r"\bgenetically\s+(?:predicted|proxied|instrumented)\b|"
        r"\bgenetic(?:ally derived)?\s+instrument(?:al variable)?s?\b|"
        r"\b(?:genetic variants?|snps?)\b.{0,80}\binstrumental variables?\b|"
        r"\binstrumental[- ]variable(?:s| analysis)?\b.{0,80}\b(?:genetic variants?|snps?)\b",
        text,
    ):
        return (
            "S2-MENDELIAN-RANDOMIZATION",
            "The report uses Mendelian randomization or genetic instruments, which this protocol excludes.",
        )
    if re.search(
        r"\b(?:gene|genotype|snp|polymorphism|rs\d+)\s*[-x ]\s*"
        r"(?:diet|nutrient|exposure|environment)\s+interaction\b|"
        r"\b(?:diet|nutrient|exposure|environment)\s*[-x ]\s*"
        r"(?:gene|genotype|snp|polymorphism|rs\d+)\s+interaction\b|"
        r"\bgenotype[- ]stratified\b|"
        r"\bstratif(?:ied|ication)\b.{0,100}\b(?:gene|genotype|snp|polymorphism|rs\d+)\b|"
        r"\beffect\s+modification\s+by\s+(?:gene|genotype|snp|polymorphism|rs\d+)\b|"
        r"\b(?:association|effect)\b.{0,60}\b(?:differed|varied|modified)\b.{0,40}\b(?:gene|genotype|snp|polymorphism|rs\d+)\b|"
        r"\b(?:gene|genotype|snp|polymorphism|rs\d+)\b.{0,40}\bmodif(?:y|ies|ied|ication)\b.{0,60}\bassociation\b|"
        r"\b(?:gene|genotype|snp|polymorphism)\s+by\s+(?:diet|nutrient|exposure|environment)\s+interaction\b|"
        r"\binteraction\b.{0,100}\b(?:gene|genotype|snp|polymorphism|rs\d+)\b|"
        r"\bg\s*[*x]\s*e\b",
        text,
    ):
        return (
            "S2-GENOTYPE-INTERACTION",
            "The report centers on a genotype-stratified or gene-exposure interaction, which this protocol excludes.",
        )
    return None


_protocol_exclusion = protocol_exclusion


def expected_contexts(candidates: dict[str, Any]) -> dict[str, dict[str, Any]]:
    expected: dict[str, dict[str, Any]] = {}
    for article in candidates.get("articles", []):
        pmid = str(article.get("pmid") or "")
        protocol_exclusion_value = protocol_exclusion(article)
        abstract_text = " ".join(
            [str(article.get("title") or ""), str(article.get("abstract") or "")]
        )
        for context in article.get("candidate_contexts", []):
            cid = context_id(pmid, context["exposure"], context["cancer"])
            expected[cid] = {
                "context_id": cid,
                "pmid": pmid,
                "pmcid": article.get("pmcid") or "",
                "published_date": article.get("published_date") or "Unknown",
                "title": article.get("title") or "",
                "authors": article.get("authors") or [],
                "journal": article.get("journal") or "",
                "pubmed_url": article.get("pubmed_url")
                or (f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/" if pmid else ""),
                "exposure": context["exposure"],
                "cancer": context["cancer"],
                "outcome": "Incidence",
                "protocol_exclusion": protocol_exclusion_value,
                # Reuse one immutable string object for every context belonging
                # to this PMID instead of copying a potentially large abstract.
                "_abstract_text": abstract_text,
            }
    return expected


def _exact_results(payload: dict[str, Any], expected: Iterable[str]) -> dict[str, dict[str, Any]]:
    expected_ids = set(expected)
    results = payload.get("results")
    if not isinstance(results, list):
        raise ScreeningValidationError("results must be an array")
    returned: dict[str, dict[str, Any]] = {}
    for raw in results:
        if not isinstance(raw, dict):
            raise ScreeningValidationError("Every result must be an object")
        cid = str(raw.get("context_id") or "")
        if cid not in expected_ids:
            raise ScreeningValidationError(f"Unexpected context_id: {cid!r}")
        if cid in returned:
            raise ScreeningValidationError(f"Duplicate context_id: {cid}")
        returned[cid] = raw
    if set(returned) != expected_ids:
        missing = sorted(expected_ids - set(returned))
        raise ScreeningValidationError(f"Model omitted contexts: {missing}")
    return returned


def _strict_jbi(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ScreeningValidationError("Included records require a JBI object")
    checklist = str(raw.get("checklist_type") or "").lower()
    if checklist not in JBI_TOTALS:
        raise ScreeningValidationError(f"Invalid JBI checklist_type: {checklist!r}")
    supplied = raw.get("answers")
    if not isinstance(supplied, dict):
        raise ScreeningValidationError("JBI answers must be an object")
    answers: dict[str, str] = {}
    allowed = {"Yes", "No", "Unclear", "NA"}
    for index in range(1, 14):
        key = f"q{index}"
        answer = supplied.get(key)
        if answer not in allowed:
            raise ScreeningValidationError(f"Missing or invalid JBI answer {key}: {answer!r}")
        if index > JBI_TOTALS[checklist] and answer != "NA":
            raise ScreeningValidationError(
                f"JBI {key} is beyond the {checklist} checklist and must be NA"
            )
        answers[key] = answer
    total = JBI_TOTALS[checklist]
    applicable = [answers[f"q{index}"] for index in range(1, total + 1)]
    # NA/Unclear/No receive no credit. Removing NA from the denominator allowed
    # a response with one Yes and ten NA answers to be mislabeled Good and skip
    # the required Fair full-text escalation.
    score = round(100 * sum(answer == "Yes" for answer in applicable) / total, 1)
    grade = "Good" if score > 80 else "Moderate" if score >= 51 else "Fair"
    return {
        "checklist_type": checklist,
        "answers": answers,
        "score_percent": score,
        "grade": grade,
    }


def _number_or_none(value: Any, field: str) -> int | float | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise ScreeningValidationError(f"Boolean is not a valid {field} value")
    cleaned = str(value).strip().replace(",", "").replace("−", "-")
    if field == "p_value" and cleaned.casefold() in {
        "ns",
        "not significant",
        "not statistically significant",
        "non-significant",
        "nonsignificant",
    }:
        return None
    if cleaned.casefold() in {
        "na",
        "n/a",
        "nr",
        "not reported",
        "not available",
        "unknown",
        "unclear",
        "none",
        "null",
    }:
        return None
    if field == "p_value":
        # Sol commonly preserves the article's reporting wrapper instead of
        # returning a bare number (for example ``P < 0.01``, ``P(trend) <=
        # 0.05``, or ``P less than 0.05``).  A p-value field with one
        # unambiguous numeric token is safe to retain; its exact/bound status
        # is recorded separately from the original string below.  An
        # unparseable qualitative report is missing evidence, not a malformed
        # screening row, so it becomes null and follows the ordinary R3 gate.
        normalized = (
            cleaned.replace("≤", "<=")
            .replace("≥", ">=")
            .replace("﹤", "<")
            .replace("﹥", ">")
        )
        direct = re.sub(r"^[<>]=?\s*", "", normalized)
        try:
            number = float(direct)
        except ValueError:
            token_matches = list(re.finditer(
                rf"(?<![A-Za-z0-9.]){_P_VALUE_NUMBER_PATTERN}"
                r"(?![A-Za-z0-9.])",
                normalized,
            ))
            if len(token_matches) != 1 or "%" in normalized:
                return None
            # Do not reinterpret an arbitrary one-number sentence (for
            # example ``not statistically significant at 0.05``) as an exact
            # p value.  Wrapped strings must be recognizably p-labelled or be
            # a direct inequality stored in the p-value field.
            if not (
                re.search(_P_VALUE_LABEL_PATTERN, normalized, re.IGNORECASE)
                or re.fullmatch(
                    rf"\s*{_P_VALUE_BOUND_PATTERN}\s*"
                    rf"{_P_VALUE_NUMBER_PATTERN}\s*[.;]?\s*",
                    normalized,
                    flags=re.IGNORECASE,
                )
            ):
                return None
            if _p_value_report_is_qualitative(normalized) and not re.search(
                rf"{_P_VALUE_LABEL_PATTERN}(?:\s*\([^)]{{0,50}}\))?"
                rf"\s*(?:=|:)\s*{_P_VALUE_NUMBER_PATTERN}",
                normalized,
                flags=re.IGNORECASE,
            ):
                return None
            try:
                number = float(token_matches[0].group(0))
            except ValueError:  # pragma: no cover - guarded by the token regex
                return None
        if not math.isfinite(number) or not 0 < number <= 1:
            # The schema intentionally permits strings so Sol can preserve
            # inequality/qualifier syntax.  A malformed string is therefore
            # treated as an unavailable report; an invalid numeric JSON value
            # remains a fail-closed contract violation.
            if isinstance(value, str):
                return None
            if not math.isfinite(number):
                raise ScreeningValidationError(f"{field} must be finite")
            raise ScreeningValidationError(
                "p_value must be greater than zero and at most one"
            )
        return int(number) if number.is_integer() else number
    try:
        number = float(cleaned)
    except ValueError as exc:
        raise ScreeningValidationError(f"{field} must be numeric or null, not {value!r}") from exc
    if not math.isfinite(number):
        raise ScreeningValidationError(f"{field} must be finite")
    if field in {"total_n", "cases"}:
        minimum = 0 if field == "cases" else 1
        if number < minimum or not number.is_integer():
            qualifier = "non-negative" if field == "cases" else "positive"
            raise ScreeningValidationError(f"{field} must be a {qualifier} whole number")
        return int(number)
    if field in {"effect_size", "ci_lower", "ci_upper"} and number <= 0:
        # A ratio and its confidence limits cannot be non-positive.  Treat a
        # model's zero placeholder as missing so the context can be retained
        # for audit/full-text follow-up instead of failing the whole screen.
        return None
    elif number <= 0:
        raise ScreeningValidationError(f"{field} must be greater than zero")
    return int(number) if number.is_integer() else number


def _normalise_evidence(
    raw: Any,
    *,
    required_source: str | None = None,
    source_text: str | None = None,
    source_identifier: str | None = None,
) -> dict[str, dict[str, str] | None]:
    if not isinstance(raw, dict):
        raise ScreeningValidationError("Extraction evidence must be an object")
    evidence: dict[str, dict[str, str] | None] = {}
    for field in EVIDENCE_FIELDS:
        value = raw.get(field)
        if value is None:
            evidence[field] = None
            continue
        if not isinstance(value, dict):
            raise ScreeningValidationError(f"Evidence for {field} must be an object or null")
        entry = {key: one_line(value.get(key)) for key in ("excerpt", "source", "url", "location")}
        if not all(entry[key] for key in ("source", "url", "location")):
            raise ScreeningValidationError(f"Evidence for {field} is missing source/url/location")
        if entry["source"] not in {"abstract", "full_text"}:
            raise ScreeningValidationError(f"Invalid evidence source for {field}: {entry['source']}")
        if required_source and entry["source"] != required_source:
            raise ScreeningValidationError(
                f"Evidence for {field} must cite {required_source}, not {entry['source']}"
            )
        if not entry["url"].startswith("https://"):
            raise ScreeningValidationError(f"Evidence URL for {field} must be HTTPS")
        parsed = urlparse(entry["url"])
        # PMC migrated its official article URLs from this exact NCBI route.
        # Canonicalize only the same source article, retaining strict host and
        # identity checks for every other URL. Raw model responses remain in
        # the response journal for audit.
        legacy_pmc = re.fullmatch(r"/pmc/articles/(PMC[0-9]+)/?", parsed.path, flags=re.IGNORECASE)
        if (
            entry["source"] == "full_text"
            and parsed.netloc in {"www.ncbi.nlm.nih.gov", "ncbi.nlm.nih.gov"}
            and legacy_pmc
            and source_identifier
            and legacy_pmc.group(1).casefold() == source_identifier.casefold()
            and not parsed.query
        ):
            entry["url"] = f"https://pmc.ncbi.nlm.nih.gov/articles/{source_identifier.upper()}/"
            if parsed.fragment:
                entry["url"] += "#" + parsed.fragment
            parsed = urlparse(entry["url"])
        required_host = (
            "pubmed.ncbi.nlm.nih.gov"
            if entry["source"] == "abstract"
            else "pmc.ncbi.nlm.nih.gov"
        )
        if parsed.hostname != required_host:
            raise ScreeningValidationError(
                f"Evidence URL for {field} must use {required_host}"
            )
        path_segments = {
            segment.casefold() for segment in parsed.path.split("/") if segment
        }
        if source_identifier and source_identifier.casefold() not in path_segments:
            raise ScreeningValidationError(
                f"Evidence URL for {field} does not identify {source_identifier}"
            )
        if (
            source_text is not None
            and entry["excerpt"]
            and one_line(entry["excerpt"]).casefold()
            not in one_line(source_text).casefold()
        ):
            # Extracted values drive the analysis.  Excerpts are an audit aid;
            # when a supplied quotation cannot be verified, preserve the
            # source metadata but leave the excerpt blank.
            entry["excerpt"] = ""
        evidence[field] = entry
    return evidence


NUMERIC_TOKEN_PATTERN = re.compile(
    r"(?:(?<![A-Za-z0-9.\-])[-+]|(?<![A-Za-z0-9.]))(?:"
    r"\d{1,3}(?:[, \u00a0\u2009\u202f]\d{3})+|"
    r"\d+(?:\.\d*)?|\.\d+"
    r")(?:[eE][-+]?\d+)?"
)


def _numeric_value(token: str) -> float:
    compact = re.sub(r"[, \u00a0\u2009\u202f]", "", token)
    return float(compact)


def _numbers_in_text(value: Any) -> list[float]:
    numbers = []
    text = str(value or "")
    normalized = re.sub(r"(?<=\d)[·∙](?=\d)", ".", text)
    normalized = re.sub(r"(?<=\d)\.\s+(?=\d{1,2}\b)", ".", normalized)
    for match in NUMERIC_TOKEN_PATTERN.finditer(normalized):
        try:
            number = _numeric_value(match.group(0))
        except ValueError:
            continue
        if match.group(0).startswith("-"):
            previous = normalized[: match.start()].rstrip()
            if previous and (previous[-1].isdigit() or previous[-1] == "."):
                number = abs(number)
        numbers.append(number)
    return numbers


WORD_NUMBER_ONES = {
    "zero": 0,
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
    "eleven": 11,
    "twelve": 12,
    "thirteen": 13,
    "fourteen": 14,
    "fifteen": 15,
    "sixteen": 16,
    "seventeen": 17,
    "eighteen": 18,
    "nineteen": 19,
}
WORD_NUMBER_TENS = {
    "twenty": 20,
    "thirty": 30,
    "forty": 40,
    "fifty": 50,
    "sixty": 60,
    "seventy": 70,
    "eighty": 80,
    "ninety": 90,
}
WORD_NUMBER_PATTERN = re.compile(
    r"\b(?:"
    + "|".join((*WORD_NUMBER_ONES, *WORD_NUMBER_TENS))
    + r")(?:[- ](?:"
    + "|".join(key for key in WORD_NUMBER_ONES if WORD_NUMBER_ONES[key] < 10)
    + r"))?\b",
    flags=re.IGNORECASE,
)


def _word_numbers_in_text(value: Any) -> list[float]:
    numbers = []
    for match in WORD_NUMBER_PATTERN.finditer(str(value or "")):
        parts = re.split(r"[- ]", match.group(0).casefold())
        number = WORD_NUMBER_ONES.get(parts[0], WORD_NUMBER_TENS.get(parts[0], 0))
        if len(parts) == 2:
            number += WORD_NUMBER_ONES[parts[1]]
        numbers.append(float(number))
    return numbers


def _sample_numbers_in_text(value: Any) -> list[float]:
    return _numbers_in_text(value) + _word_numbers_in_text(value)


def _source_windows(source_text: str) -> list[str]:
    """Return one- and two-sentence verbatim windows from supplied article text."""
    text = str(source_text or "")
    if not text:
        return []
    spans = []
    start = 0
    for boundary in re.finditer(r"[.!?](?:\s+|$)|\n+", text):
        end = boundary.end()
        if one_line(text[start:end]):
            spans.append((start, end))
        start = end
    if one_line(text[start:]):
        spans.append((start, len(text)))
    windows = [one_line(text[start:end]) for start, end in spans]
    windows.extend(
        one_line(text[spans[index][0] : spans[index + 1][1]])
        for index in range(len(spans) - 1)
    )
    return windows


def _field_relevance_score(field: str, excerpt: str) -> int:
    text = excerpt.casefold()
    cue_patterns = {
        "effect_size": (
            r"\bodds ratio\b|\bor\b",
            r"\brisk ratio\b|\brelative risk\b|\brr\b",
            r"\bhazard ratio\b|\bhr\b",
            r"\brisk\b|\bassociation\b",
        ),
        "ci_lower": (r"confidence interval|\bci\b", r"95\s*%"),
        "ci_upper": (r"confidence interval|\bci\b", r"95\s*%"),
        "total_n": (
            r"\bparticipants?\b|\bsubjects?\b|\bpatients?\b|\bmen\b|\bwomen\b",
            r"\bcases?\b|\bcontrols?\b|\bcohort\b|\bsample\b",
            r"\bincluded\b|\benrolled\b|\brecruited\b|\bfollowed\b",
        ),
        "cases": (r"\bcases?\b|\bcancers?\b|\bevents?\b", r"diagnosed|developed|incident"),
        "p_value": (r"\bp(?:\s*value)?\b|p\s*\(?trend\)?",),
    }
    return sum(
        4 if index == 0 else 2
        for index, pattern in enumerate(cue_patterns.get(field, ()))
        if re.search(pattern, text, flags=re.IGNORECASE)
    )


def _reported_sample_components(excerpt: str, total_n: float) -> tuple[float, ...]:
    """Find reported group counts that exactly sum to an extracted total sample."""
    if not float(total_n).is_integer() or total_n <= 0:
        return ()
    labels = re.findall(
        r"\b(?:cases?|controls?|participants?|subjects?|patients?|men|women|groups?|arms?)\b",
        excerpt,
        flags=re.IGNORECASE,
    )
    if len(labels) < 2:
        return ()
    integers = [
        number
        for number in _sample_numbers_in_text(excerpt)
        if number > 0 and float(number).is_integer() and number < total_n
    ]
    half = total_n / 2
    if any(math.isclose(number, half, rel_tol=0, abs_tol=1e-9) for number in integers):
        if re.search(r"\bpairs?\b|\bequal number\b", excerpt, flags=re.IGNORECASE):
            return (half, half)
    ratio = re.search(
        r"\b(\d+)\s*:\s*(\d+)\s+matched\s+case-control\b",
        excerpt,
        flags=re.IGNORECASE,
    )
    if ratio:
        case_units, control_units = map(int, ratio.groups())
        denominator = case_units + control_units
        cases = total_n * case_units / denominator
        controls = total_n * control_units / denominator
        if (
            cases in integers
            and cases.is_integer()
            and controls.is_integer()
        ):
            return (cases, controls)
    for count in (2, 3):
        for values in combinations(integers, count):
            if math.isclose(sum(values), total_n, rel_tol=0, abs_tol=1e-9):
                return tuple(values)
    return ()


def _reported_case_components(excerpt: str, cases: float) -> tuple[float, ...]:
    """Find arm-specific event counts that exactly sum to extracted cases."""
    if not float(cases).is_integer() or cases <= 0:
        return ()
    if not re.search(
        r"\bcases?\b|\bcancers?\b|\bevents?\b|\binciden(?:t|ce)\b",
        excerpt,
        flags=re.IGNORECASE,
    ):
        return ()
    integers = [
        number
        for number in _sample_numbers_in_text(excerpt)
        if number > 0 and float(number).is_integer() and number < cases
    ]
    for count in (2, 3):
        for values in combinations(integers, count):
            if math.isclose(sum(values), cases, rel_tol=0, abs_tol=1e-9):
                return tuple(values)
    return ()


def _source_excerpt_for_numeric_field(
    field: str,
    value: Any,
    source_text: str,
    extraction: dict[str, Any] | None = None,
) -> tuple[str, tuple[float, ...]]:
    """Find the most relevant source window for a numeric extraction."""
    target = float(value)
    extraction = extraction or {}
    companions = {
        "effect_size": (extraction.get("ci_lower"), extraction.get("ci_upper")),
        "ci_lower": (extraction.get("effect_size"), extraction.get("ci_upper")),
        "ci_upper": (extraction.get("effect_size"), extraction.get("ci_lower")),
        "total_n": (extraction.get("cases"),),
    }.get(field, ())
    direct = []
    derived = []
    percent_derived = []
    for excerpt in _source_windows(source_text):
        numbers = (
            _sample_numbers_in_text(excerpt)
            if field in {"total_n", "cases"}
            else _numbers_in_text(excerpt)
        )
        score = _field_relevance_score(field, excerpt)
        score += 2 * sum(
            companion is not None
            and any(
                math.isclose(float(companion), number, rel_tol=1e-9, abs_tol=1e-12)
                for number in numbers
            )
            for companion in companions
        )
        if any(
            math.isclose(target, number, rel_tol=1e-9, abs_tol=1e-12)
            for number in numbers
        ):
            direct.append((score, -len(excerpt), excerpt, ()))
        elif field in {"total_n", "cases"}:
            components = (
                _reported_sample_components(excerpt, target)
                if field == "total_n"
                else _reported_case_components(excerpt, target)
            )
            if components:
                if extraction.get("cases") in components:
                    score += 4
                derived.append((score, -len(excerpt), excerpt, components))
        elif field == "effect_size":
            for percent_match in re.finditer(r"(\d+(?:\.\d+)?)\s*%", excerpt):
                percent = float(percent_match.group(1))
                directions = list(
                    re.finditer(
                        r"\b(?:higher|lower|increas\w*|decreas\w*|reduc\w*|more likely|less likely)\b",
                        excerpt,
                        flags=re.IGNORECASE,
                    )
                )
                if not directions:
                    continue
                direction = min(
                    directions,
                    key=lambda match: abs(match.start() - percent_match.start()),
                ).group(0).casefold()
                increase = (
                    direction == "higher"
                    or direction == "more likely"
                    or direction.startswith("increas")
                )
                implied = 1 + percent / 100 if increase else 1 - percent / 100
                if math.isclose(target, implied, rel_tol=1e-9, abs_tol=1e-12):
                    percent_derived.append((score, -len(excerpt), excerpt, ()))
    candidates = direct or percent_derived or derived
    if not candidates:
        return "", ()
    _score, _negative_length, excerpt, components = max(candidates)
    return excerpt, components


def _percentage_statement_to_ratio(
    value: Any,
    raw_effect_type: Any,
    source_text: str | None,
) -> Any:
    """Convert a raw percentage change to its ratio when the article supports it.

    Models sometimes return ``91`` for a reported 91% risk increase and
    sometimes return the already-derived ``1.91``.  Only convert the former,
    and use the stated direction in the source sentence so decreases become
    ratios below one.
    """
    if value is None:
        return None
    label = one_line(raw_effect_type)
    if not ("%" in label or re.search(r"\b(?:percent|pct)\b", label, re.IGNORECASE)):
        return value
    target = float(value)
    for excerpt in _source_windows(source_text or ""):
        directions = list(
            re.finditer(
                r"\b(?:higher|lower|increas\w*|decreas\w*|reduc\w*|more likely|less likely)\b",
                excerpt,
                flags=re.IGNORECASE,
            )
        )
        if not directions:
            continue
        for percent_match in re.finditer(r"(\d+(?:\.\d+)?)\s*%", excerpt):
            percent = float(percent_match.group(1))
            if not math.isclose(target, percent, rel_tol=1e-9, abs_tol=1e-12):
                continue
            direction = min(
                directions,
                key=lambda match: abs(match.start() - percent_match.start()),
            ).group(0).casefold()
            increase = (
                direction == "higher"
                or direction == "more likely"
                or direction.startswith("increas")
            )
            return 1 + percent / 100 if increase else 1 - percent / 100
    return value


def _format_numeric_component(value: float) -> str:
    return str(int(value)) if float(value).is_integer() else f"{value:g}"


def _require_numeric_support(
    field: str,
    value: Any,
    evidence: dict[str, Any] | None,
    *,
    source_text: str | None = None,
    extraction: dict[str, Any] | None = None,
) -> None:
    if value is None:
        return
    if source_text and field in {"effect_size", "ci_lower", "ci_upper", "total_n", "cases"}:
        repaired_excerpt, components = _source_excerpt_for_numeric_field(
            field,
            value,
            source_text,
            extraction,
        )
        if repaired_excerpt and evidence is not None:
            evidence["excerpt"] = repaired_excerpt
            if components:
                equation = " + ".join(_format_numeric_component(item) for item in components)
                annotation = (f"{field} derived from reported group counts "
                              f"{equation} = {_format_numeric_component(float(value))}")
                location = one_line(evidence.get("location"))
                if annotation not in location.split("; "):
                    evidence["location"] = one_line(f"{location}; {annotation}")
            return
    excerpt_numbers = _numbers_in_text((evidence or {}).get("excerpt"))
    if any(math.isclose(float(value), number, rel_tol=1e-9, abs_tol=1e-12) for number in excerpt_numbers):
        return
    repaired_excerpt, _components = _source_excerpt_for_numeric_field(
        field,
        value,
        source_text or "",
        extraction,
    )
    if repaired_excerpt and evidence is not None:
        evidence["excerpt"] = repaired_excerpt
        return
    if evidence is not None:
        evidence["excerpt"] = ""
    # The extracted value is the analysis input; an excerpt is optional audit
    # assistance and must not block an otherwise usable record.
    return


def _is_absolute_mean_difference(raw: Any) -> bool:
    if not isinstance(raw, dict):
        return False
    effect_type = one_line(raw.get("effect_type")).casefold()
    return bool(re.search(r"\b(?:absolute\s+)?mean\s+difference\b", effect_type))


def infer_ethnicity(extraction: dict[str, Any]) -> tuple[str, str, str]:
    """Return only explicit field-specific ethnicity evidence, never imputation."""
    value = one_line(extraction.get("ethnicity"))
    evidence = (extraction.get("evidence") or {}).get("ethnicity") or {}
    support = one_line(evidence.get("excerpt"))
    if (
        not value
        or value.casefold() in {"na", "n/a", "unknown", "not reported", "none"}
        or not support
        or value.casefold() not in support.casefold()
    ):
        return (
            "NA",
            "NA: Sol found no explicit field-specific ethnicity statement",
            "NA",
        )
    return value, "Explicit Sol field-specific ethnicity evidence", support


def _normalise_gender(value: Any) -> str:
    """Canonicalise an explicitly reported analytic-population gender."""
    text = one_line(value).casefold()
    if text in {"male", "males", "man", "men"}:
        return "male"
    if text in {"female", "females", "woman", "women"}:
        return "female"
    if text in {
        "mixed",
        "both",
        "both sexes",
        "both genders",
        "male and female",
        "female and male",
        "men and women",
        "women and men",
    }:
        return "mixed"
    if text in {
        "",
        "na",
        "n/a",
        "nr",
        "unknown",
        "unclear",
        "not reported",
        "not available",
        "none",
        "null",
    }:
        return "NA"
    raise ScreeningValidationError(
        f"gender must be male, female, mixed, or NA, not {value!r}"
    )


def _gender_has_explicit_support(gender: str, excerpt: Any) -> bool:
    """Require demographic text without demanding the canonical word verbatim."""
    text = one_line(excerpt).casefold()
    if not text or gender == "NA":
        return False
    male = bool(re.search(r"\b(?:male|males|man|men|boy|boys)\b", text))
    female = bool(re.search(r"\b(?:female|females|woman|women|girl|girls)\b", text))
    if gender == "male":
        return male and not female
    if gender == "female":
        return female and not male
    return bool(
        (male and female)
        or re.search(r"\b(?:both sexes|both genders|mixed[- ]sex)\b", text)
    )


def _normalise_extraction(
    raw: Any,
    *,
    required_source: str | None = None,
    source_text: str | None = None,
    source_identifier: str | None = None,
    durable_replay: bool = False,
) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ScreeningValidationError("Included records require an extraction object")
    extraction: dict[str, Any] = {}
    numeric = {
        "effect_size", "ci_lower", "ci_upper", "p_value",
        "ci_confidence_level", "total_n", "cases",
    }
    raw_p_value = raw.get("p_value_reported_as") or raw.get("p_value")
    for field in EXTRACTION_FIELDS:
        if field not in raw:
            # Older durable packets predate gender extraction. New structured
            # responses require the field, while replay treats it as unknown.
            if field == "total_n":
                extraction[field] = None
                continue
            if field == "gender":
                extraction[field] = "NA"
                continue
            raise ScreeningValidationError(f"Extraction is missing required field: {field}")
        if field in numeric:
            scale_field = "ci_scale" if field in {"ci_lower", "ci_upper"} else "effect_scale" if field == "effect_size" else None
            log_value = scale_field and str(raw.get(scale_field) or "").lower() in {"log", "ln", "log_ratio", "log scale", "log-ratio"}
            if log_value and raw.get(field) is not None:
                try:
                    signed = float(raw[field])
                    extraction[field] = signed if math.isfinite(signed) else None
                except (TypeError, ValueError):
                    raise ScreeningValidationError(f"Invalid explicitly log-scale {field}")
            else:
                extraction[field] = _number_or_none(raw.get(field), field)
        elif field in {
            "needs_inversion",
            "exposure_classification_ambiguous",
            "wald_inputs_same_estimate",
        }:
            if not isinstance(raw.get(field), bool):
                raise ScreeningValidationError(f"{field} must be boolean")
            extraction[field] = raw[field]
        else:
            text = one_line(raw.get(field))
            missing_values = {
                "",
                "na",
                "n/a",
                "nr",
                "not reported",
                "not available",
                "unknown",
                "none",
                "null",
            }
            if field == "comparison_type":
                missing_values.update(
                    {
                        "unclear",
                        "not stated",
                        "not clear",
                        "cannot determine",
                        "indeterminate",
                    }
                )
            extraction[field] = (
                "NA"
                if (
                    field in {"ethnicity", "location", "gender"}
                    and required_source != "full_text"
                    and text.casefold() in missing_values
                )
                else None if text.casefold() in missing_values else text
            )
    for policy_field in ("ci_scale", "effect_scale", "ci_confidence_level", "adjustment_model", "effect_is_adjusted"):
        if policy_field in raw:
            extraction[policy_field] = raw[policy_field]
    extraction["evidence"] = raw.get("evidence") or {}
    extraction["p_value_reported_as"] = raw_p_value
    for field in ("p_value_is_two_sided_wald", "p_value_is_two_sided", "p_value_is_wald"):
        if field in raw:
            if raw[field] is not None and not isinstance(raw[field], bool):
                raise ScreeningValidationError(f"{field} must be boolean or null")
            extraction[field] = raw[field]
    for field in ("p_value_method", "p_value_test", "p_value_type", "p_value_relation", "p_value_kind"):
        if raw.get(field) is not None:
            extraction[field] = raw[field]
    if raw.get("p_value_imputed") is True:
        extraction["p_value_imputed"] = True
    for flag in ("p_value_is_exact", "p_value_targets_selected_estimate", "ci_targets_selected_estimate", "wald_inputs_same_estimate"):
        if flag in raw:
            extraction[flag] = raw[flag]
    early_p_text = str(raw_p_value or "") + " " + str(((raw.get("evidence") or {}).get("p_value") or {}).get("excerpt") or "")
    if _p_value_report_is_bounded(early_p_text) or _p_value_report_is_special_test(early_p_text) or _p_value_report_is_qualitative(early_p_text):
        extraction["p_value_is_exact"] = False
    if durable_replay:
        # Replay reconstructs p_value from normalized p_value_reported_as.
        # Those generated string fields are not new source excerpts. Preserve
        # the original source context exactly while revalidating the scientific
        # fields below, including the trend-test CI guard.
        if isinstance(raw.get("p_value_context"), dict):
            extraction["p_value_context"] = dict(raw["p_value_context"])
    else:
        attach_context(extraction, raw)
    complete_quantitative(extraction, direction=False)
    extraction["gender"] = _normalise_gender(extraction.get("gender"))
    raw_effect_type = extraction.get("effect_type")
    if raw_effect_type is not None:
        extraction["effect_type"] = normalize_effect_type(raw_effect_type)
        if extraction["effect_type"] is None:
            raise ScreeningValidationError(
                f"Unsupported effect_type for pooling: {raw_effect_type!r}"
            )
        extraction["effect_size"] = _percentage_statement_to_ratio(
            extraction.get("effect_size"),
            raw_effect_type,
            source_text,
        )
    effect = extraction.get("effect_size")
    lower = extraction.get("ci_lower")
    upper = extraction.get("ci_upper")
    if lower is not None and upper is not None and lower > upper:
        raise ScreeningValidationError("ci_lower cannot exceed ci_upper")
    if effect is not None and lower is not None and effect < lower:
        raise ScreeningValidationError("effect_size cannot be below ci_lower")
    if effect is not None and upper is not None and effect > upper:
        raise ScreeningValidationError("effect_size cannot exceed ci_upper")
    if (
        extraction.get("cases") is not None
        and extraction.get("total_n") is not None
        and extraction["cases"] > extraction["total_n"]
    ):
        raise ScreeningValidationError("cases cannot exceed total_n")
    measurement = extraction.get("exposure_measurement_type")
    if measurement is None:
        extraction["exposure_measurement_type"] = "NA"
    elif measurement not in {"dietary_intake", "human_biospecimen", "unclear", "NA"}:
        raise ScreeningValidationError(f"Invalid exposure_measurement_type: {measurement!r}")
    if extraction.get("exposure_subtype") not in {
        "whole_food",
        "dietary_component",
        "human_biomarker",
        "supplement",
        "mixed_or_unclear",
    }:
        raise ScreeningValidationError(
            f"Invalid exposure_subtype: {extraction.get('exposure_subtype')!r}"
        )
    evidence = _normalise_evidence(
        raw.get("evidence"),
        required_source=required_source,
        source_text=source_text,
        source_identifier=source_identifier,
    )
    extraction["evidence"] = evidence
    # Demographics are a second-round Sol-only extraction. A country, nationality,
    # population label, or model guess cannot substitute for an explicit
    # field-specific abstract statement. Unsupported values become NA.
    if required_source != "full_text":
        for field in ("ethnicity", "location"):
            value = one_line(extraction.get(field))
            excerpt = one_line((evidence.get(field) or {}).get("excerpt"))
            if (
                not value
                or value.casefold() == "na"
                or not excerpt
                or value.casefold() not in excerpt.casefold()
            ):
                extraction[field] = "NA"
                evidence[field] = None
        gender_evidence = evidence.get("gender") or {}
        if not _gender_has_explicit_support(
            extraction["gender"], gender_evidence.get("excerpt")
        ):
            extraction["gender"] = "NA"
            evidence["gender"] = None
    p_excerpt = one_line((evidence.get("p_value") or {}).get("excerpt"))
    extraction["p_value_reported_as"] = one_line(raw_p_value)
    extraction["p_value_is_exact"] = bool(
        extraction.get("p_value") is not None
        and raw.get("p_value_is_exact") is not False
        and not _p_value_report_is_bounded(raw_p_value)
        and not _p_value_report_is_bounded(p_excerpt)
        and not _p_value_report_is_special_test(raw_p_value)
        and not _p_value_report_is_special_test(p_excerpt)
        and not _p_value_report_is_qualitative(raw_p_value)
        and not _p_value_report_is_qualitative(p_excerpt)
    )
    # Field-specific evidence is retained when available, but it is no longer
    # a prerequisite for retaining an extracted value.  Null evidence renders
    # as an empty excerpt in downstream audit/UI helpers.
    for field, evidence_field in {
        "effect_size": "effect_size",
        "ci_lower": "confidence_interval",
        "ci_upper": "confidence_interval",
        "p_value": "p_value",
        "total_n": "sample_size",
        "cases": "cases",
    }.items():
        _require_numeric_support(
            field,
            extraction.get(field),
            evidence.get(evidence_field),
            source_text=source_text,
            extraction=extraction,
        )
    add_wald_derivations(extraction)
    if extraction.get("exposure_subtype") == "mixed_or_unclear":
        extraction["exposure_classification_ambiguous"] = True
    if required_source != "full_text":
        impute_effect_direction(extraction)
    return extraction


def impute_effect_direction(extraction: dict[str, Any]) -> None:
    """Keep reported comparisons; label protocol assumptions without fake evidence."""
    comparison = one_line(extraction.get("comparison_type"))
    evidence = (extraction.get("evidence") or {}).get("comparison") or {}
    absent = comparison.casefold() in {
        "", "na", "n/a", "unclear", "unknown", "not stated", "not reported",
        "not clear", "cannot determine", "indeterminate",
    }
    previously_imputed = extraction.get("effect_direction_imputed") is True
    quote = one_line(evidence.get("excerpt")).casefold()
    contrast = bool(re.search(
        r"\b(?:versus|vs|compared|relative to|reference|referent)\b", quote,
    ))
    high = bool(re.search(
        r"\b(?:high(?:er|est)?|great(?:er|est)?|larg(?:e|er|est)|top|upper|most)\b", quote,
    ))
    low = bool(re.search(
        r"\b(?:low(?:er|est)?|small(?:er|est)?|bottom|least)\b", quote,
    ))
    positive = bool(re.search(
        r"(?<!non-)(?<!non )\b(?:yes|present|exposed|users?|use|ever)\b", quote,
    ))
    negative = bool(re.search(
        r"\b(?:no|absent|unexposed|non[- ]?users?|non[- ]?use|never)\b", quote,
    ))
    ranked_groups = set(re.findall(
        r"\b(?:q[1-9]|(?:quartile|tertile|quintile|decile)\s*[1-9]|"
        r"(?:first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth)"
        r"\s+(?:quartile|tertile|quintile|decile))\b", quote,
    ))
    # A rate denominator ("per 1000 person-years"), a risk direction ("lower
    # risk"), or significance prose ("no association") is not an exposure
    # contrast. Require both comparator levels or an explicit exposure unit.
    continuous = bool(re.search(
        r"\b(?:per|each)\s+(?:(?:a|an|one|two|ten|\d+(?:\.\d+)?)\s*[- ]?\s*)?"
        r"(?:sd|standard deviation|units?|g|mg|kg|ug|μg|µg|mmol|nmol|"
        r"servings?|cups?|portions?|doubling|halving|increment|increase|decrease)\b", quote,
    ))
    numeric_parts = re.split(r"\b(?:versus|vs\.?|compared\s+(?:with|to)|relative\s+to|reference|referent)\b", quote, maxsplit=1)
    numeric_contrast = bool(
        len(numeric_parts) == 2
        and all(re.search(r"\d+(?:\.\d+)?|\b(?:none|never|abstainers?|non[- ]?drinkers?|non[- ]?users?)\b", part) for part in numeric_parts)
        and re.search(r"\b(?:g|mg|kg|ug|μg|µg|mmol|nmol|servings?|cups?|portions?|times?|percentiles?|quartiles?|tertiles?|quintiles?|deciles?)\b|%", quote)
    )
    directional_evidence = continuous or numeric_contrast or (
        contrast and ((high and low) or (positive and negative) or len(ranked_groups) > 1)
    )
    # An extracted direction without article support is also an assumption.
    if absent or (not directional_evidence and not previously_imputed):
        binary = bool(re.search(
            r"\b(?:yes|no|present|absent|use|users?|nonusers?|exposed|unexposed)\b",
            comparison, re.IGNORECASE,
        ))
        extraction["comparison_type"] = "Yes versus no" if binary else "Higher versus lower"
        extraction["needs_inversion"] = False
        extraction["effect_direction_imputed"] = True
        extraction["effect_direction_imputation_reason"] = (
            "The article does not explicitly establish direction; the protocol assumes "
            + ("yes versus no." if binary else "higher versus lower.")
        )
    else:
        extraction.setdefault("effect_direction_imputed", False)
        extraction.setdefault("effect_direction_imputation_reason", "")


def missing_key_fields(extraction: dict[str, Any] | None) -> list[str]:
    extraction = extraction or {}
    add_wald_derivations(extraction)
    return [field for field in KEY_EVIDENCE_FIELDS if extraction.get(field) is None]


def invalid_key_fields(extraction: dict[str, Any] | None) -> list[str]:
    """Return present required quantitative fields that are incoherent."""
    extraction = extraction or {}
    invalid: set[str] = set()
    if extraction.get("effect_type") not in WALD_RATIO_EFFECT_TYPES:
        invalid.add("effect_type")
    coherent: dict[str, bool] = {}
    for field in ("effect_size", "ci_lower", "ci_upper"):
        value = extraction.get(field)
        coherent[field] = bool(
            value is not None
            and isinstance(value, (int, float))
            and not isinstance(value, bool)
            and math.isfinite(float(value))
            and float(value) > 0
        )
        if value is not None and not coherent[field]:
            invalid.add(field)
    effect = extraction.get("effect_size")
    lower = extraction.get("ci_lower")
    upper = extraction.get("ci_upper")
    if coherent["ci_lower"] and coherent["ci_upper"] and not float(lower) < float(upper):
        invalid.update({"ci_lower", "ci_upper"})
    if coherent["effect_size"] and coherent["ci_lower"] and float(effect) < float(lower):
        invalid.update({"effect_size", "ci_lower"})
    if coherent["effect_size"] and coherent["ci_upper"] and float(effect) > float(upper):
        invalid.update({"effect_size", "ci_upper"})
    p_value = extraction.get("p_value")
    valid_interval = (
        coherent["effect_size"] and coherent["ci_lower"] and coherent["ci_upper"]
        and float(lower) < float(upper) and float(lower) <= float(effect) <= float(upper)
    )
    if not valid_interval and p_value is not None and (
        not isinstance(p_value, (int, float))
        or isinstance(p_value, bool)
        or not math.isfinite(float(p_value))
        or not 0 < float(p_value) <= 1
    ):
        invalid.add("p_value")
    total_n = extraction.get("total_n")
    if total_n is not None and (
        not isinstance(total_n, int) or isinstance(total_n, bool) or total_n <= 0
    ):
        invalid.add("total_n")
    return sorted(invalid)


def required_quantitative_issues(extraction: dict[str, Any] | None) -> list[str]:
    return sorted(set(missing_key_fields(extraction)) | set(invalid_key_fields(extraction)))


def needs_full_text(extraction: dict[str, Any] | None, jbi: dict[str, Any] | None) -> bool:
    """Apply the post-Wald Fair or missing quantitative values third-round gate."""
    extraction = extraction or {}
    return bool(
        (jbi or {}).get("grade") == "Fair"
        or required_quantitative_issues(extraction)
    )


def is_full_text_candidate(item: dict[str, Any]) -> bool:
    """Require inclusion, a PMCID, and the exact post-Wald third-round gate."""
    return bool(
        item.get("eligibility") == "INCLUDE"
        and item.get("pmcid")
        and needs_full_text(item.get("extraction"), item.get("jbi"))
    )


def is_poolable(extraction: dict[str, Any] | None, jbi: dict[str, Any] | None) -> bool:
    extraction = extraction or {}
    return bool(
        not required_quantitative_issues(extraction)
        and (jbi or {}).get("grade") in {"Moderate", "Good"}
    )


def validate_first(payload: dict[str, Any], expected: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    returned = _exact_results(payload, expected)
    results = []
    for cid, base in expected.items():
        raw = returned[cid]
        decision = str(raw.get("decision") or "").upper()
        if decision not in {"PASS", "FAIL"}:
            raise ScreeningValidationError(f"Invalid first-screen decision for {cid}: {decision!r}")
        reason = one_sentence(raw.get("reason"))
        if base.get("protocol_exclusion"):
            decision = "PASS"
            reason = "Potential protocol exclusion requires explicit coding at the detailed screen."
        results.append(
            {
                "context_id": cid,
                "pmid": base["pmid"],
                "exposure": base["exposure"],
                "cancer": base["cancer"],
                "outcome": "Incidence",
                "decision": decision,
                "reason": reason,
            }
        )
    return sorted(results, key=lambda item: item["context_id"])


def validate_second(payload: dict[str, Any], expected: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    returned = _exact_results(payload, expected)
    results = []
    for cid, base in expected.items():
        raw = returned[cid]
        model_eligibility = str(raw.get("eligibility") or "").upper()
        eligibility = model_eligibility
        code = raw.get("exclusion_code")
        reason = one_sentence(raw.get("reason"))
        # A model-authored exclusion must not smuggle in a contradictory
        # extraction or appraisal that would otherwise be silently discarded.
        # Deterministic protocol and absolute-mean-difference overrides below
        # intentionally remain free to reclassify an INCLUDE payload.
        if model_eligibility == "EXCLUDE":
            for field in ("extraction", "jbi"):
                if field not in raw or raw[field] is not None:
                    raise ScreeningValidationError(
                        f"Excluded context {cid} must have null {field}"
                    )
        if base.get("protocol_exclusion"):
            eligibility = "EXCLUDE"
            code, reason = base["protocol_exclusion"]
        elif eligibility == "INCLUDE" and _is_absolute_mean_difference(
            raw.get("extraction")
        ):
            eligibility = "EXCLUDE"
            code = "S2-NO-TARGET-ESTIMATE"
            reason = (
                "The article reports an absolute mean difference that cannot be "
                "incorporated into this ratio-based meta-analysis."
            )
        if eligibility not in {"INCLUDE", "EXCLUDE"}:
            raise ScreeningValidationError(f"Invalid eligibility for {cid}: {eligibility!r}")
        if eligibility == "EXCLUDE":
            if code not in EXCLUSION_CODES:
                raise ScreeningValidationError(f"Invalid exclusion code for {cid}: {code!r}")
            extraction = None
            jbi = None
            missing = []
            invalid = []
            escalate = False
        else:
            if code not in (None, ""):
                raise ScreeningValidationError(f"Included context {cid} has exclusion code {code!r}")
            extraction = _normalise_extraction(
                raw.get("extraction"),
                required_source="abstract",
                source_text=base.get("_abstract_text") or "",
                source_identifier=base["pmid"],
            )
            jbi = _strict_jbi(raw.get("jbi"))
            missing = missing_key_fields(extraction)
            invalid = invalid_key_fields(extraction)
            escalate = needs_full_text(extraction, jbi)
            code = None
        results.append(
            {
                **{
                    key: value
                    for key, value in base.items()
                    if key != "protocol_exclusion" and not key.startswith("_")
                },
                "eligibility": eligibility,
                "exclusion_code": code,
                "reason": reason,
                "missing_key_fields": missing,
                "invalid_key_fields": invalid,
                "needs_full_text": escalate,
                "full_text_eligible": bool(escalate and base.get("pmcid")),
                "extraction": extraction,
                "jbi": jbi,
            }
        )
    return sorted(results, key=lambda item: item["context_id"])


def _chunks(values: list[Any], size: int) -> Iterable[list[Any]]:
    if size < 1:
        raise ValueError("batch size must be positive")
    for offset in range(0, len(values), size):
        yield values[offset : offset + size]


def _bounded_screening_concurrency(
    environment_name: str,
    default: int,
    maximum: int,
    value: int | None = None,
) -> int:
    """Return one explicitly bounded screening-stage worker count."""
    raw: Any = (
        os.getenv(environment_name, str(default))
        if value is None
        else value
    )
    if isinstance(raw, bool):
        raise ValueError(
            f"{environment_name} must be an integer between 1 and {maximum}"
        )
    try:
        workers = int(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(
            f"{environment_name} must be an integer between 1 and {maximum}"
        ) from exc
    if str(raw).strip() != str(workers) or not (
        1 <= workers <= maximum
    ):
        raise ValueError(
            f"{environment_name} must be an integer between 1 and {maximum}"
        )
    return workers


def _first_screen_concurrency(value: int | None = None) -> int:
    """Return the explicitly bounded number of concurrent R1 model calls."""
    return _bounded_screening_concurrency(
        "FIRST_SCREEN_CONCURRENCY",
        DEFAULT_FIRST_SCREEN_CONCURRENCY,
        MAX_FIRST_SCREEN_CONCURRENCY,
        value,
    )


def _second_screen_concurrency(value: int | None = None) -> int:
    """Return the explicitly bounded number of concurrent R2 model calls."""
    return _bounded_screening_concurrency(
        "SECOND_SCREEN_CONCURRENCY",
        DEFAULT_SECOND_SCREEN_CONCURRENCY,
        MAX_SECOND_SCREEN_CONCURRENCY,
        value,
    )


def _full_text_concurrency(value: int | None = None) -> int:
    """Return the explicitly bounded number of concurrent R3 model calls."""
    return _bounded_screening_concurrency(
        "FULL_TEXT_CONCURRENCY",
        DEFAULT_FULL_TEXT_CONCURRENCY,
        MAX_FULL_TEXT_CONCURRENCY,
        value,
    )


def _load_json_strict(path: Path, label: str) -> dict[str, Any]:
    """Load a resumable artifact without silently discarding corrupt work."""
    try:
        with path.open(encoding="utf-8") as handle:
            value = json.load(handle)
    except (OSError, json.JSONDecodeError) as exc:
        raise ScreeningValidationError(
            f"{label} is unreadable; preserve it for audit or remove it explicitly: {path}"
        ) from exc
    if not isinstance(value, dict):
        raise ScreeningValidationError(f"{label} must contain a JSON object: {path}")
    return value


def _screening_progress_root(output_dir: Path, track: str, stage: str) -> Path:
    suffix = (
        "full_text_review_progress"
        if stage == "full_text"
        else f"{stage}_screen_progress"
    )
    return output_dir / f"{track}_{suffix}"


@contextmanager
def _exclusive_screening_stage_lock(output_dir: Path, track: str, stage: str, *, wait: bool = False):
    """Prevent concurrent runners from issuing duplicate paid stage calls."""
    output_dir.mkdir(parents=True, exist_ok=True)
    lock_path = output_dir / f"{track}_{stage}_screen.lock"
    handle = lock_path.open("a+", encoding="utf-8")
    locked = False
    try:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        except BlockingIOError as exc:
            raise RuntimeError(
                f"{track} {stage}-screen stage is already running for this output directory"
            ) from exc
        locked = True
        handle.seek(0)
        handle.truncate()
        json.dump(
            {"pid": os.getpid(), "acquired_at": utc_now()},
            handle,
        )
        handle.flush()
        yield
    finally:
        if locked:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        handle.close()


def _screening_generation_dir(
    output_dir: Path,
    track: str,
    stage: str,
    input_digest: str,
) -> Path:
    return _screening_progress_root(output_dir, track, stage) / input_digest


def _screening_result_shard_identity(
    *,
    track: str,
    stage: str,
    model: str,
    input_digest: str,
    context_ids: list[str],
) -> str:
    return stable_json_digest(
        {
            "checkpoint_layout": SCREENING_PROGRESS_LAYOUT,
            "shard_schema_version": SCREENING_RESULT_SHARD_SCHEMA_VERSION,
            "track": track,
            "stage": stage,
            "model": model,
            "input_digest": input_digest,
            "context_ids": context_ids,
        }
    )


def _screening_result_shard_path(
    output_dir: Path,
    *,
    track: str,
    stage: str,
    input_digest: str,
    shard_identity: str,
) -> Path:
    return (
        _screening_generation_dir(output_dir, track, stage, input_digest)
        / "results"
        / shard_identity[:2]
        / f"shard_{shard_identity}.json"
    )


def _validate_durable_screening_results(
    stage: str,
    results: list[dict[str, Any]],
    expected: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    """Validate already-normalized results without transforming them again."""
    returned = _exact_results({"results": results}, expected)
    durable: list[dict[str, Any]] = []
    for cid, base in expected.items():
        raw = returned[cid]
        if stage == "first":
            expected_keys = {
                "context_id",
                "pmid",
                "exposure",
                "cancer",
                "outcome",
                "decision",
                "reason",
            }
            if (
                set(raw) != expected_keys
                or raw.get("pmid") != base["pmid"]
                or raw.get("exposure") != base["exposure"]
                or raw.get("cancer") != base["cancer"]
                or raw.get("outcome") != "Incidence"
                or raw.get("decision") not in {"PASS", "FAIL"}
            ):
                raise ScreeningValidationError(
                    f"Durable first-screen result is invalid for {cid}"
                )
            if base.get("protocol_exclusion") and (
                raw.get("decision") != "PASS"
                or raw.get("reason")
                != "Potential protocol exclusion requires explicit coding at the detailed screen."
            ):
                raise ScreeningValidationError(
                    f"Durable first-screen protocol override is invalid for {cid}"
                )
        elif stage == "second":
            durable_base = {
                key: value
                for key, value in base.items()
                if key != "protocol_exclusion" and not key.startswith("_")
            }
            expected_keys = set(durable_base) | {
                "eligibility",
                "exclusion_code",
                "reason",
                "missing_key_fields",
                "invalid_key_fields",
                "needs_full_text",
                "full_text_eligible",
                "extraction",
                "jbi",
            }
            if set(raw) != expected_keys or any(
                raw.get(key) != value for key, value in durable_base.items()
            ):
                raise ScreeningValidationError(
                    f"Durable second-screen source fields are invalid for {cid}"
                )
            eligibility = raw.get("eligibility")
            if base.get("protocol_exclusion"):
                protocol_code, protocol_reason = base["protocol_exclusion"]
                if (
                    eligibility != "EXCLUDE"
                    or raw.get("exclusion_code") != protocol_code
                    or raw.get("reason") != protocol_reason
                ):
                    raise ScreeningValidationError(
                        f"Durable second-screen protocol override is invalid for {cid}"
                    )
            if eligibility == "EXCLUDE":
                if (
                    raw.get("exclusion_code") not in EXCLUSION_CODES
                    or raw.get("extraction") is not None
                    or raw.get("jbi") is not None
                    or raw.get("missing_key_fields") != []
                    or raw.get("invalid_key_fields") != []
                    or raw.get("needs_full_text") is not False
                    or raw.get("full_text_eligible") is not False
                ):
                    raise ScreeningValidationError(
                        f"Durable second-screen exclusion is invalid for {cid}"
                    )
            elif eligibility == "INCLUDE":
                if raw.get("exclusion_code") is not None:
                    raise ScreeningValidationError(
                        f"Durable second-screen inclusion has an exclusion code for {cid}"
                    )
                extraction = raw.get("extraction")
                if not isinstance(extraction, dict):
                    raise ScreeningValidationError(
                        f"Durable second-screen extraction is invalid for {cid}"
                    )
                replay_extraction = dict(extraction)
                # Reconstruct source inputs before recomputing derived metadata;
                # otherwise canonical labels and assumed levels erase their
                # own provenance during the strict durable replay comparison.
                if extraction.get("reported_effect_type") is not None:
                    replay_extraction["effect_type"] = extraction["reported_effect_type"]
                if (extraction.get("ci_level_assumed") is True
                        or extraction.get("ci_confidence_level_source") == "Explicit confidence interval evidence"):
                    replay_extraction["ci_confidence_level"] = None
                if extraction.get("ci_original_reported_bounds") is not None:
                    original_bounds = extraction["ci_original_reported_bounds"]
                    if not isinstance(original_bounds, list) or len(original_bounds) != 2:
                        raise ScreeningValidationError(f"Invalid source confidence interval for {cid}")
                    replay_extraction["ci_lower"], replay_extraction["ci_upper"] = original_bounds
                    replay_extraction["ci_confidence_level"] = extraction.get("ci_original_confidence_level")
                # Preserve inequality semantics during validation. Replaying the
                # normalized numeric p-value alone would turn `<0.01` into an
                # exact 0.01 and is the reason shards must not call validate_second.
                replay_extraction["p_value"] = extraction.get(
                    "p_value_reported_as",
                    extraction.get("p_value"),
                )
                if extraction.get("ci_method") == WALD_CONFIDENCE_INTERVAL_METHOD:
                    # Replay the source report, not the completed interval. The
                    # normalizer must independently reproduce the interval and
                    # its derivation metadata so tampered bounds still fail.
                    replay_extraction["ci_lower"] = None
                    replay_extraction["ci_upper"] = None
                replayed = _normalise_extraction(
                    replay_extraction,
                    required_source="abstract",
                    source_text=base.get("_abstract_text") or "",
                    source_identifier=base["pmid"],
                    durable_replay=True,
                )
                jbi = _strict_jbi(raw.get("jbi"))
                escalate = needs_full_text(extraction, jbi)
                if (
                    replayed != extraction
                    or jbi != raw.get("jbi")
                    or raw.get("missing_key_fields") != missing_key_fields(extraction)
                    or raw.get("invalid_key_fields") != invalid_key_fields(extraction)
                    or raw.get("needs_full_text") is not escalate
                    or raw.get("full_text_eligible")
                    is not bool(escalate and base.get("pmcid"))
                ):
                    raise ScreeningValidationError(
                        f"Durable second-screen extraction audit is invalid for {cid}"
                    )
            else:
                raise ScreeningValidationError(
                    f"Durable second-screen eligibility is invalid for {cid}"
                )
        elif stage == "full_text":
            overwritten = {
                "exclusion_code",
                "reason",
                "missing_key_fields",
                "invalid_key_fields",
                "extraction",
                "jbi",
            }
            if any(
                raw.get(key) != value
                for key, value in base.items()
                if key not in overwritten
            ):
                raise ScreeningValidationError(
                    f"Durable full-text source fields are invalid for {cid}"
                )
            if raw.get("source_format_exclusion_policy") is not None:
                _validate_pdf_only_r3_exclusion(raw, base)
                durable.append(dict(raw))
                continue
            final_status = raw.get("final_status")
            if (
                final_status
                not in {"INCLUDE_META", "ELIGIBLE_NOT_POOLABLE", "EXCLUDE"}
                or raw.get("full_text_status") != final_status
                or raw.get("third_round_status") != "COMPLETED"
                or not isinstance(raw.get("third_round_model"), str)
                or not raw.get("third_round_model")
                or raw.get("pmc_source_status") != "full_text"
                or isinstance(raw.get("full_text_characters_reviewed"), bool)
                or not isinstance(raw.get("full_text_characters_reviewed"), int)
                or raw["full_text_characters_reviewed"] < 2000
                or not isinstance(raw.get("pmc_source_sha256"), str)
                or re.fullmatch(r"[0-9a-f]{64}", raw["pmc_source_sha256"])
                is None
                or not isinstance(raw.get("extraction"), dict)
                or not isinstance(raw.get("missing_key_fields"), list)
                or not isinstance(raw.get("invalid_key_fields"), list)
            ):
                raise ScreeningValidationError(
                    f"Durable full-text result is invalid for {cid}"
                )
            if final_status == "EXCLUDE":
                if raw.get("exclusion_code") not in EXCLUSION_CODES:
                    raise ScreeningValidationError(
                        f"Durable full-text exclusion is invalid for {cid}"
                    )
            elif raw.get("exclusion_code") is not None:
                raise ScreeningValidationError(
                    f"Durable full-text inclusion has an exclusion code for {cid}"
                )
        else:
            raise ValueError(f"Unsupported sharded checkpoint stage: {stage}")
        if one_sentence(raw.get("reason")) != raw.get("reason"):
            raise ScreeningValidationError(
                f"Durable {stage}-screen reason is not canonical for {cid}"
            )
        durable.append(dict(raw))
    return sorted(durable, key=lambda item: item["context_id"])


def _read_screening_result_shard(
    path: Path,
    *,
    output_dir: Path,
    track: str,
    stage: str,
    model: str,
    input_digest: str,
    expected: dict[str, dict[str, Any]],
    context_input_digests: dict[str, str] | None,
) -> list[dict[str, Any]]:
    shard = _load_json_strict(path, f"{track} {stage}-screen result shard")
    context_ids = shard.get("context_ids")
    if (
        not isinstance(context_ids, list)
        or not context_ids
        or not all(isinstance(cid, str) and cid in expected for cid in context_ids)
        or context_ids != sorted(set(context_ids))
    ):
        raise ScreeningValidationError(
            f"{track} {stage}-screen result shard has invalid context IDs: {path}"
        )
    shard_identity = _screening_result_shard_identity(
        track=track,
        stage=stage,
        model=model,
        input_digest=input_digest,
        context_ids=context_ids,
    )
    expected_path = _screening_result_shard_path(
        output_dir,
        track=track,
        stage=stage,
        input_digest=input_digest,
        shard_identity=shard_identity,
    )
    results = shard.get("results")
    if (
        shard.get("schema_version") != SCREENING_RESULT_SHARD_SCHEMA_VERSION
        or shard.get("status") != "complete"
        or shard.get("checkpoint_layout") != SCREENING_PROGRESS_LAYOUT
        or shard.get("track") != track
        or shard.get("stage") != stage
        or shard.get("model") != model
        or shard.get("input_digest") != input_digest
        or shard.get("shard_identity") != shard_identity
        or path != expected_path
        or not isinstance(results, list)
        or [item.get("context_id") for item in results if isinstance(item, dict)]
        != context_ids
        or len(results) != len(context_ids)
        or shard.get("results_sha256") != stable_json_digest(results)
    ):
        raise ScreeningValidationError(
            f"{track} {stage}-screen result shard is incomplete or corrupt: {path}"
        )
    if stage == "first":
        recorded_context_digests = shard.get("context_input_digests")
        exact_context_digests = {
            cid: context_input_digests[cid]  # type: ignore[index]
            for cid in context_ids
        }
        if recorded_context_digests != exact_context_digests:
            raise ScreeningValidationError(
                f"{track} first-screen result shard has stale context inputs: {path}"
            )
    subset = {cid: expected[cid] for cid in context_ids}
    try:
        durable = _validate_durable_screening_results(stage, results, subset)
        if stage == "full_text" and any(
            item.get("third_round_model") != model
            for item in durable if item.get("source_format_exclusion_policy") is None
        ):
            raise ScreeningValidationError(
                f"{track} full-text result shard has the wrong model: {path}"
            )
        return durable
    except ScreeningValidationError as exc:
        raise ScreeningValidationError(
            f"{track} {stage}-screen result shard failed validation: {path}: {exc}"
        ) from exc


def _load_screening_result_shards(
    output_dir: Path,
    *,
    track: str,
    stage: str,
    model: str,
    input_digest: str,
    expected: dict[str, dict[str, Any]],
    context_input_digests: dict[str, str] | None = None,
) -> dict[str, dict[str, Any]]:
    results_dir = (
        _screening_generation_dir(output_dir, track, stage, input_digest)
        / "results"
    )
    if not results_dir.exists():
        return {}
    if not results_dir.is_dir():
        raise ScreeningValidationError(
            f"{track} {stage}-screen checkpoint results path is not a directory"
        )
    json_paths = sorted(results_dir.rglob("*.json"))
    shard_paths = sorted(results_dir.rglob("shard_*.json"))
    if json_paths != shard_paths:
        raise ScreeningValidationError(
            f"{track} {stage}-screen checkpoint contains an unknown JSON shard"
        )
    progress: dict[str, dict[str, Any]] = {}
    for path in shard_paths:
        items = _read_screening_result_shard(
            path,
            output_dir=output_dir,
            track=track,
            stage=stage,
            model=model,
            input_digest=input_digest,
            expected=expected,
            context_input_digests=context_input_digests,
        )
        for item in items:
            cid = item["context_id"]
            if cid in progress:
                raise ScreeningValidationError(
                    f"{track} {stage}-screen context appears in multiple result shards: {cid}"
                )
            progress[cid] = item
    return progress


def _write_screening_result_shard(
    output_dir: Path,
    *,
    track: str,
    stage: str,
    model: str,
    input_digest: str,
    results: list[dict[str, Any]],
    expected: dict[str, dict[str, Any]],
    context_input_digests: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    context_ids = sorted(str(item.get("context_id") or "") for item in results)
    if not context_ids or len(context_ids) != len(set(context_ids)):
        raise ScreeningValidationError(
            f"{track} {stage}-screen cannot checkpoint empty or duplicate contexts"
        )
    subset = {cid: expected[cid] for cid in context_ids if cid in expected}
    if len(subset) != len(context_ids):
        raise ScreeningValidationError(
            f"{track} {stage}-screen cannot checkpoint an unknown context"
        )
    normalised = _validate_durable_screening_results(stage, results, subset)
    shard_identity = _screening_result_shard_identity(
        track=track,
        stage=stage,
        model=model,
        input_digest=input_digest,
        context_ids=context_ids,
    )
    path = _screening_result_shard_path(
        output_dir,
        track=track,
        stage=stage,
        input_digest=input_digest,
        shard_identity=shard_identity,
    )
    payload = {
        "schema_version": SCREENING_RESULT_SHARD_SCHEMA_VERSION,
        "created_at": utc_now(),
        "status": "complete",
        "checkpoint_layout": SCREENING_PROGRESS_LAYOUT,
        "track": track,
        "stage": stage,
        "model": model,
        "input_digest": input_digest,
        "shard_identity": shard_identity,
        "context_ids": context_ids,
        **(
            {
                "context_input_digests": {
                    cid: context_input_digests[cid]  # type: ignore[index]
                    for cid in context_ids
                }
            }
            if stage == "first"
            else {}
        ),
        "results_sha256": stable_json_digest(normalised),
        "results": normalised,
    }
    if path.exists():
        existing = _read_screening_result_shard(
            path,
            output_dir=output_dir,
            track=track,
            stage=stage,
            model=model,
            input_digest=input_digest,
            expected=expected,
            context_input_digests=context_input_digests,
        )
        if existing != normalised:
            raise ScreeningValidationError(
                f"{track} {stage}-screen result shard conflicts with durable work: {path}"
            )
        return existing
    save_json(path, payload)
    return normalised


def _legacy_screening_checkpoint_results(
    checkpoint: dict[str, Any],
    *,
    output_dir: Path,
    track: str,
    stage: str,
    model: str,
    input_digest: str,
    expected: dict[str, dict[str, Any]],
    context_input_digests: dict[str, str] | None = None,
) -> dict[str, dict[str, Any]]:
    raw_results = checkpoint.get("results_by_context", {})
    if not isinstance(raw_results, dict):
        raise ScreeningValidationError(
            f"{track} {stage}-screen legacy results_by_context is invalid"
        )
    recorded_context_digests = checkpoint.get("context_input_digests")
    if stage == "first" and recorded_context_digests is not None and not isinstance(
        recorded_context_digests, dict
    ):
        raise ScreeningValidationError(
            f"{track} first-screen context digest map is invalid"
        )
    if (
        stage == "first"
        and isinstance(recorded_context_digests, dict)
        and set(recorded_context_digests) != set(raw_results)
    ):
        raise ScreeningValidationError(
            f"{track} first-screen legacy context digest map is incomplete or corrupt"
        )
    selected: list[dict[str, Any]] = []
    for cid, item in raw_results.items():
        if cid not in expected:
            raise ScreeningValidationError(
                f"{track} {stage}-screen legacy checkpoint has unknown context {cid}"
            )
        if (
            stage == "first"
            and recorded_context_digests is not None
            and recorded_context_digests.get(cid) != context_input_digests[cid]  # type: ignore[index]
        ):
            raise ScreeningValidationError(
                f"{track} first-screen legacy checkpoint has stale context input for {cid}"
            )
        if not isinstance(item, dict) or item.get("context_id") != cid:
            raise ScreeningValidationError(
                f"{track} {stage}-screen legacy result is invalid for {cid}"
            )
        selected.append(item)
    migrated: dict[str, dict[str, Any]] = {}
    for chunk in _chunks(
        sorted(selected, key=lambda item: item["context_id"]),
        SCREENING_LEGACY_MIGRATION_CHUNK_SIZE,
    ):
        normalised = _write_screening_result_shard(
            output_dir,
            track=track,
            stage=stage,
            model=model,
            input_digest=input_digest,
            results=chunk,
            expected=expected,
            context_input_digests=context_input_digests,
        )
        migrated.update({item["context_id"]: item for item in normalised})
    return migrated


def _write_screening_progress_state(
    progress_path: Path,
    *,
    track: str,
    stage: str,
    model: str,
    input_digest: str,
    usage: dict[str, Any],
    completed_contexts: int,
    deferred_by_key: dict[str, dict[str, Any]],
    generation_migration: dict[str, Any] | None = None,
) -> None:
    state = {
        "schema_version": 2,
        "updated_at": utc_now(),
        "status": "in_progress",
        "checkpoint_layout": SCREENING_PROGRESS_LAYOUT,
        "track": track,
        "stage": stage,
        "model": model,
        "input_digest": input_digest,
        "usage": usage,
        "completed_contexts": completed_contexts,
        # Keep the legacy field as an explicit empty compatibility marker;
        # durable results now live in bounded digest-checked shard files.
        "results_by_context": {},
        "deferred_screening_problems": sorted(
            deferred_by_key.values(), key=lambda item: item["unit_key"]
        ),
        **(
            {"generation_migration": generation_migration}
            if isinstance(generation_migration, dict)
            else {}
        ),
    }
    state["state_sha256"] = stable_json_digest(state)
    save_json(progress_path, state)


def _validated_screening_usage(
    value: Any,
    *,
    model: str,
    label: str,
) -> dict[str, Any]:
    if not isinstance(value, dict) or value.get("model") != model:
        raise ScreeningValidationError(f"{label} usage model or object is invalid")
    numeric_fields = (
        "calls",
        "input_tokens",
        "cached_input_tokens",
        "output_tokens",
        "reasoning_tokens",
    )
    if any(
        isinstance(value.get(field), bool)
        or not isinstance(value.get(field), int)
        or value[field] < 0
        for field in numeric_fields
    ) or value["cached_input_tokens"] > value["input_tokens"]:
        raise ScreeningValidationError(f"{label} usage totals are invalid")
    by_exposure = value.get("by_exposure")
    if not isinstance(by_exposure, dict):
        raise ScreeningValidationError(f"{label} usage by_exposure is invalid")
    for exposure, entry in by_exposure.items():
        if not isinstance(exposure, str) or not isinstance(entry, dict):
            raise ScreeningValidationError(f"{label} exposure usage entry is invalid")
        if any(
            isinstance(entry.get(field), bool)
            or not isinstance(entry.get(field), int)
            or entry[field] < 0
            for field in numeric_fields
        ) or entry["cached_input_tokens"] > entry["input_tokens"]:
            raise ScreeningValidationError(
                f"{label} exposure usage totals are invalid for {exposure}"
            )
    return value


def _validated_sharded_progress_state(
    checkpoint: dict[str, Any],
    *,
    track: str,
    stage: str,
    model: str,
    input_digest: str,
    expected_contexts: int,
) -> int:
    completed = checkpoint.get("completed_contexts")
    recorded_sha = checkpoint.get("state_sha256")
    digest_payload = dict(checkpoint)
    digest_payload.pop("state_sha256", None)
    if (
        checkpoint.get("schema_version") != 2
        or checkpoint.get("status") != "in_progress"
        or checkpoint.get("checkpoint_layout") != SCREENING_PROGRESS_LAYOUT
        or checkpoint.get("track") != track
        or checkpoint.get("stage") != stage
        or checkpoint.get("model") != model
        or checkpoint.get("input_digest") != input_digest
        or checkpoint.get("results_by_context") not in (None, {})
        or not isinstance(checkpoint.get("deferred_screening_problems"), list)
        or isinstance(completed, bool)
        or not isinstance(completed, int)
        or completed < 0
        or completed > expected_contexts
        or recorded_sha != stable_json_digest(digest_payload)
    ):
        raise ScreeningValidationError(
            f"{track} {stage}-screen checkpoint state is incomplete or corrupt"
        )
    return completed


def _validated_completed_screening_output(
    packet: dict[str, Any],
    *,
    track: str,
    stage: str,
    model: str,
    input_digest: str,
    expected: dict[str, dict[str, Any]],
    candidates: dict[str, Any],
    first_packet: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if "packet_seal_version" in packet or "packet_sha256" in packet:
        seal_payload = dict(packet)
        recorded_seal = seal_payload.pop("packet_sha256", None)
        if (
            packet.get("packet_seal_version") != 1
            or recorded_seal != stable_json_digest(seal_payload)
        ):
            raise ScreeningValidationError(
                f"{track} {stage}-screen final packet seal is invalid"
            )
    if (
        packet.get("schema_version") != 2
        or packet.get("track") != track
        or packet.get("model") != model
        or packet.get("protocol_version") != (
            FIRST_SCREEN_PROTOCOL_VERSION if stage == "first" else SCREENING_PROTOCOL_VERSION
        )
        or packet.get("input_digest") != input_digest
        or not isinstance(packet.get("results"), list)
    ):
        raise ScreeningValidationError(
            f"{track} {stage}-screen final packet is incomplete or corrupt"
        )
    try:
        normalised = _validate_durable_screening_results(
            stage,
            packet["results"],
            expected,
        )
    except ScreeningValidationError as exc:
        raise ScreeningValidationError(
            f"{track} {stage}-screen final packet failed validation: {exc}"
        ) from exc
    if packet["results"] != normalised:
        raise ScreeningValidationError(
            f"{track} {stage}-screen final results are not canonical"
        )
    usage = _validated_screening_usage(
        packet.get("usage"),
        model=model,
        label=f"{track} {stage}-screen final packet",
    )
    if expected and usage["calls"] < 1:
        raise ScreeningValidationError(
            f"{track} {stage}-screen final packet has results without billed calls"
        )
    if stage == "first":
        valid_counts = (
            packet.get("source_candidates") == len(candidates.get("articles", []))
            and packet.get("source_contexts") == len(expected)
            and packet.get("pass")
            == sum(item["decision"] == "PASS" for item in normalised)
            and packet.get("fail")
            == sum(item["decision"] == "FAIL" for item in normalised)
        )
    else:
        valid_counts = bool(
            first_packet is not None
            and packet.get("source_first_model") == first_packet.get("model")
            and packet.get("source_first_input_digest")
            == first_packet.get("input_digest")
            and packet.get("source_first_screen_pass") == len(expected)
            and packet.get("include")
            == sum(item["eligibility"] == "INCLUDE" for item in normalised)
            and packet.get("exclude")
            == sum(item["eligibility"] == "EXCLUDE" for item in normalised)
            and packet.get("needs_full_text")
            == sum(bool(item.get("needs_full_text")) for item in normalised)
            and packet.get("pmcid_full_text_candidates")
            == sum(bool(item.get("full_text_eligible")) for item in normalised)
        )
    if not valid_counts:
        raise ScreeningValidationError(
            f"{track} {stage}-screen final packet counts or lineage are invalid"
        )
    return packet


def _cleanup_screening_progress(
    output_dir: Path,
    *,
    track: str,
    stage: str,
    progress_path: Path,
) -> None:
    progress_path.unlink(missing_ok=True)
    shutil.rmtree(
        _screening_progress_root(output_dir, track, stage),
        ignore_errors=True,
    )


def _context_index(
    contexts: dict[str, dict[str, Any]],
) -> tuple[dict[str, list[str]], dict[str, int]]:
    """Index context IDs by PMID once while retaining global context order."""
    by_pmid: dict[str, list[str]] = {}
    rank: dict[str, int] = {}
    for index, (cid, value) in enumerate(contexts.items()):
        by_pmid.setdefault(str(value["pmid"]), []).append(cid)
        rank[cid] = index
    return by_pmid, rank


def _unit_context_ids(
    articles: list[dict[str, Any]],
    contexts_by_pmid: dict[str, list[str]],
    context_rank: dict[str, int],
) -> list[str]:
    context_ids = [
        cid
        for article in articles
        for cid in contexts_by_pmid.get(str(article.get("pmid") or ""), [])
    ]
    return sorted(context_ids, key=context_rank.__getitem__)


def _problem_unit_key(track: str, stage: str, context_ids: Iterable[str]) -> str:
    material = "\n".join([track, stage, *sorted(str(value) for value in context_ids)])
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def _safe_problem_error(error: Exception) -> str:
    value = one_line(error)
    value = re.sub(
        r"(?i)(api[_ -]?key|key|authorization|bearer)(\s*[:=]?\s*)\S+",
        r"\1\2[REDACTED]",
        value,
    )
    return value[:500]


def _problem_type(error: Exception) -> str:
    if isinstance(error, ScreeningGatewayError):
        return "gateway"
    if isinstance(error, ScreeningValidationError):
        return "strict_validation"
    if isinstance(error, ScreeningResponseError):
        return "malformed_response"
    raise TypeError(f"Unsupported recoverable screening problem: {type(error).__name__}")


def _context_audit(context_ids: Iterable[str]) -> dict[str, Any]:
    contexts: list[dict[str, str]] = []
    for value in sorted(str(item) for item in context_ids):
        parts = value.split("|", 2)
        pmid, exposure, disease_scope = (parts + [""] * 3)[:3]
        contexts.append(
            {
                "context_id": value,
                "pmid": pmid,
                "exposure": exposure,
                "disease_scope": disease_scope,
            }
        )
    return {
        "context_ids": [item["context_id"] for item in contexts],
        "contexts": contexts,
        "pmids": sorted({item["pmid"] for item in contexts if item["pmid"]}),
        "exposures": sorted(
            {item["exposure"] for item in contexts if item["exposure"]}
        ),
        "disease_scopes": sorted(
            {
                item["disease_scope"]
                for item in contexts
                if item["disease_scope"]
            }
        ),
    }


def _write_problem_event(
    output_dir: Path,
    record: dict[str, Any],
    event: str,
) -> None:
    """Keep a durable run-level audit of deferred and later resolved work."""
    path = output_dir / "screening_problem_ledger.json"
    ledger = load_json(path, {})
    if not isinstance(ledger, dict):
        ledger = {}
    pending = {
        str(item.get("unit_key")): item
        for item in ledger.get("pending", [])
        if isinstance(item, dict) and item.get("unit_key")
    }
    event_record = {
        "event": event,
        "at": utc_now(),
        **record,
    }
    if event == "deferred":
        pending[record["unit_key"]] = record
    elif event == "resolved":
        pending.pop(record["unit_key"], None)
    else:  # pragma: no cover - internal programming guard
        raise ValueError(f"Unknown screening-problem ledger event: {event}")
    events = [item for item in ledger.get("events", []) if isinstance(item, dict)]
    events.append(event_record)
    save_json(
        path,
        {
            "schema_version": 1,
            "updated_at": utc_now(),
            "pending_count": len(pending),
            "pending": sorted(pending.values(), key=lambda item: item["unit_key"]),
            "events": events,
        },
    )


def _active_deferred_problems(
    output_dir: Path,
    checkpoint: dict[str, Any],
    progress: dict[str, dict[str, Any]],
    *,
    track: str | None = None,
    stage: str | None = None,
) -> dict[str, dict[str, Any]]:
    active: dict[str, dict[str, Any]] = {}
    records = checkpoint.get("deferred_screening_problems")
    if records is None:  # resume checkpoints created by the earlier gateway-only contract
        records = checkpoint.get("deferred_gateway_batches", [])
    for record in records or []:
        if not isinstance(record, dict) or not record.get("unit_key"):
            continue
        active[str(record["unit_key"])] = record
    if track is not None and stage is not None:
        ledger = load_json(output_dir / "screening_problem_ledger.json", {})
        for record in ledger.get("pending", []) if isinstance(ledger, dict) else []:
            if (
                not isinstance(record, dict)
                or not record.get("unit_key")
                or record.get("track") != track
                or record.get("stage") != stage
            ):
                continue
            active[str(record["unit_key"])] = record
    _resolve_completed_deferred_problems(output_dir, active, progress)
    return active


def reconcile_completed_problem_ledger(
    output_dir: Path,
    progress: dict[str, dict[str, Any]],
    *,
    track: str,
    stage: str,
) -> None:
    """Resolve durable pending records whose complete results already exist."""
    _active_deferred_problems(
        output_dir,
        {},
        progress,
        track=track,
        stage=stage,
    )


def _resolve_completed_deferred_problems(
    output_dir: Path,
    deferred_by_key: dict[str, dict[str, Any]],
    progress: dict[str, dict[str, Any]],
) -> None:
    """Close old grouped failures when a finer-grained resume completes them."""
    for unit_key, record in list(deferred_by_key.items()):
        context_ids = [str(value) for value in record.get("context_ids", [])]
        if not context_ids or not all(context_id in progress for context_id in context_ids):
            continue
        deferred_by_key.pop(unit_key, None)
        _write_problem_event(
            output_dir,
            {**record, "resolved_at": utc_now()},
            "resolved",
        )


def _run_units_with_problem_deferral(
    output_dir: Path,
    runtime: TrackRuntime,
    stage: str,
    units: list[Any],
    process_unit: Callable[[Any], Any],
    context_ids_for: Callable[[Any], list[str]],
    label_for: Callable[[Any], str],
    deferred_by_key: dict[str, dict[str, Any]],
    persist_progress: Callable[[], None],
    *,
    max_workers: int = 1,
    state_lock: Any | None = None,
    commit_unit: Callable[[Any, Any], None] | None = None,
    call_gate: _ScreeningCallGate | None = None,
    adaptive_retry_split: Callable[[Any, Exception], list[Any] | None] | None = None,
    process_retry_unit: Callable[[Any], Any] | None = None,
    continue_on_errors: bool = False,
    retry_deferred_once: bool = False,
) -> None:
    """Finish ordinary work first, then revisit recoverable problem units.

    Model calls may execute concurrently, but outcomes are consumed in the
    original work-unit order. This retains deterministic breaker and ledger
    semantics while limiting speculative in-flight work to ``max_workers - 1``.
    A caller-provided re-entrant lock serializes every durable state mutation.
    An opt-in retry splitter may replace a still-invalid retry unit with an
    exact partition of smaller units. Split children remain under this same
    ordered coordinator and circuit breaker. An opt-in retry processor owns
    its commit, allowing a successful child to be sealed in its worker as soon
    as its response validates instead of waiting behind an earlier future.
    """
    if (
        isinstance(max_workers, bool)
        or not isinstance(max_workers, int)
        or max_workers < 1
    ):
        raise ValueError("max_workers must be a positive integer")

    @contextmanager
    def coordinated_state():
        if state_lock is None:
            yield
        else:
            with state_lock:
                yield

    if retry_deferred_once and not continue_on_errors:
        raise ValueError("retry_deferred_once requires continue_on_errors")

    def metadata(unit: Any) -> tuple[str, list[str], str]:
        context_ids = sorted(context_ids_for(unit))
        return (
            _problem_unit_key(runtime.name, stage, context_ids),
            context_ids,
            label_for(unit),
        )

    def retry_children(unit: Any, error: Exception) -> list[Any] | None:
        if adaptive_retry_split is None:
            return None
        children = adaptive_retry_split(unit, error)
        if children is None:
            return None
        if not isinstance(children, list) or len(children) < 2:
            raise RuntimeError(
                "Adaptive screening retry must return at least two child units"
            )
        parent_context_ids = metadata(unit)[1]
        child_context_ids = [metadata(child)[1] for child in children]
        flattened = [
            context_id
            for context_ids in child_context_ids
            for context_id in context_ids
        ]
        if (
            any(not context_ids for context_ids in child_context_ids)
            or len(flattened) != len(set(flattened))
            or sorted(flattened) != parent_context_ids
        ):
            raise RuntimeError(
                "Adaptive screening retry children must exactly partition the parent contexts"
            )
        return children

    # A resumed run must continue with untouched work before revisiting the
    # locations already marked as recoverable screening problems.
    deferred_context_ids = {
        str(context_id)
        for record in deferred_by_key.values()
        if isinstance(record, dict)
        for context_id in record.get("context_ids", [])
    }

    def was_deferred(unit: Any) -> bool:
        unit_key, context_ids, _label = metadata(unit)
        return unit_key in deferred_by_key or bool(
            deferred_context_ids.intersection(context_ids)
        )

    ordered_units = (
        [unit for unit in units if not was_deferred(unit)]
        if continue_on_errors and not retry_deferred_once else sorted(units, key=was_deferred)
    )
    cancelled = object()

    def defer(unit: Any, error: Exception) -> None:
        with coordinated_state():
            unit_key, context_ids, label = metadata(unit)
            previous = deferred_by_key.get(unit_key) or {}
            record = {
                "unit_key": unit_key,
                "track": runtime.name,
                "stage": stage,
                "model": runtime.model_for(stage),
                "location": label,
                **_context_audit(context_ids),
                "problem_type": _problem_type(error),
                "deferrals": int(previous.get("deferrals") or 0) + 1,
                "first_deferred_at": previous.get("first_deferred_at") or utc_now(),
                "last_deferred_at": utc_now(),
                "last_error": _safe_problem_error(error),
            }
            deferred_by_key[unit_key] = record
            _write_problem_event(output_dir, record, "deferred")
            persist_progress()
        print(
            f"{runtime.name} {stage}: deferred {record['problem_type']} problem at "
            f"{label}; "
            "continuing with later work",
            flush=True,
        )

    def resolve(unit: Any) -> None:
        with coordinated_state():
            unit_key, _context_ids, label = metadata(unit)
            record = deferred_by_key.pop(unit_key, None)
            if record is None:
                return
            resolved = {**record, "location": label, "resolved_at": utc_now()}
            _write_problem_event(output_dir, resolved, "resolved")
            persist_progress()
        print(
            f"{runtime.name} {stage}: resolved deferred screening problem at {label}",
            flush=True,
        )

    def consume(
        unit: Any,
        future: Future[Any] | None = None,
        *,
        processor: Callable[[Any], Any],
        committer: Callable[[Any, Any], None] | None,
    ) -> Exception | object | None:
        try:
            if future is None:
                result = processor(unit)
            else:
                result = future.result()
            if committer is not None:
                committer(unit, result)
        except _ScreeningCallCancelled:
            # The coordinator already owns the breaker/fatal outcome that
            # closed the gate. Leave this unit pending without manufacturing
            # a second problem-ledger event or resolving an older one.
            return cancelled
        except RECOVERABLE_SCREENING_PROBLEMS as exc:
            return exc
        else:
            resolve(unit)
            return None

    def run_ordered_pass(
        pass_units: list[Any],
        *,
        retry: bool,
        processor: Callable[[Any], Any],
        committer: Callable[[Any, Any], None] | None,
    ) -> tuple[list[tuple[Any, Exception]], list[Any]]:
        failed: list[tuple[Any, Exception]] = []
        split_children: list[Any] = []
        consecutive_failures = 0
        breaker: tuple[Exception, str] | None = None

        def record_outcome(unit: Any, future: Future[Any] | None = None) -> None:
            nonlocal consecutive_failures, breaker
            error = consume(
                unit,
                future,
                processor=processor,
                committer=committer,
            )
            if error is cancelled:
                return
            if error is None:
                consecutive_failures = 0
                return
            children = retry_children(unit, error) if retry else None
            if children is not None:
                # A strict oversized/omitted response has made deterministic
                # forward progress by becoming smaller retry work. Do not let
                # recursive bisection masquerade as a systemic outage.
                split_children.extend(children)
                consecutive_failures = 0
                return
            defer(unit, error)
            failed.append((unit, error))
            consecutive_failures += 1
            if (
                not continue_on_errors
                and breaker is None
                and consecutive_failures
                >= MAX_CONSECUTIVE_RECOVERABLE_UNIT_FAILURES
            ):
                locations = ", ".join(
                    label_for(value)
                    for value, _error in failed[
                        -MAX_CONSECUTIVE_RECOVERABLE_UNIT_FAILURES:
                    ]
                )
                if retry:
                    message = (
                        f"{runtime.name} {stage} stopped after {consecutive_failures} "
                        "consecutive deferred-retry failures; durable progress was "
                        f"preserved for resume: {locations}"
                    )
                else:
                    message = (
                        f"{runtime.name} {stage} stopped after {consecutive_failures} "
                        "consecutive recoverable work-unit failures; durable progress "
                        "was preserved and untouched work will run first on resume: "
                        f"{locations}"
                    )
                breaker = (error, message)
                if call_gate is not None:
                    call_gate.stop()

        def record_started_isolated(
            unit: Any,
            future: Future[Any],
        ) -> BaseException | None:
            """Commit one started future without abandoning siblings on a fatal."""
            try:
                record_outcome(unit, future)
            except BaseException as fatal:
                if call_gate is not None:
                    call_gate.stop()
                # If the coordinator itself was interrupted while awaiting or
                # committing this future, the request can still have completed.
                # Re-consume it once: model calls are never repeated, while the
                # result-shard write is identity-bound and idempotent.
                try:
                    record_outcome(unit, future)
                except BaseException:
                    pass
                return fatal
            return None

        if max_workers == 1:
            for unit in pass_units:
                try:
                    record_outcome(unit)
                except BaseException:
                    if call_gate is not None:
                        call_gate.stop()
                    raise
                if breaker is not None:
                    break
        else:
            # Keep only a bounded window in flight and consume futures in exact
            # work-unit order.  Once the circuit opens no new call is launched;
            # already-started calls are drained so their usage/results/problems
            # are durably recorded before control returns to the caller.
            with ThreadPoolExecutor(
                max_workers=max_workers,
                thread_name_prefix=f"{runtime.name}-{stage}",
            ) as executor:
                next_index = 0
                in_flight: list[tuple[Any, Future[Any]]] = []
                while next_index < len(pass_units) and len(in_flight) < max_workers:
                    unit = pass_units[next_index]
                    next_index += 1
                    in_flight.append((unit, executor.submit(processor, unit)))
                while in_flight:
                    unit, future = in_flight.pop(0)
                    fatal = record_started_isolated(unit, future)
                    if fatal is not None:
                        # A local interruption or non-recoverable error must not
                        # discard a successful response already in flight. Drain
                        # the bounded window and durably commit whatever finished,
                        # then propagate the original failure.
                        for started_unit, started_future in in_flight:
                            record_started_isolated(started_unit, started_future)
                        in_flight.clear()
                        raise fatal
                    if breaker is None and next_index < len(pass_units):
                        next_unit = pass_units[next_index]
                        next_index += 1
                        in_flight.append(
                            (next_unit, executor.submit(processor, next_unit))
                        )
                    if breaker is not None:
                        drain_fatal: BaseException | None = None
                        for started_unit, started_future in in_flight:
                            started_fatal = record_started_isolated(
                                started_unit,
                                started_future,
                            )
                            if drain_fatal is None and started_fatal is not None:
                                drain_fatal = started_fatal
                        in_flight.clear()
                        if drain_fatal is not None:
                            raise drain_fatal
                        break

        if breaker is not None:
            cause, message = breaker
            raise UnresolvedScreeningProblems(message) from cause
        return failed, split_children

    deferred_outcomes, unexpected_splits = run_ordered_pass(
        ordered_units,
        retry=False,
        processor=process_unit,
        committer=commit_unit,
    )
    if unexpected_splits:  # pragma: no cover - internal programming guard
        raise AssertionError("The ordinary screening pass cannot create retry splits")
    if continue_on_errors:
        # This pass deliberately does not retry either old or new failures.
        # The R2 caller verifies that every remaining context is in the ledger.
        return
    deferred_this_pass = [unit for unit, _error in deferred_outcomes]

    if deferred_this_pass:
        print(
            f"{runtime.name} {stage}: retrying {len(deferred_this_pass)} deferred "
            "screening-problem work unit(s) after the main pass",
            flush=True,
        )

    retry_units: list[Any] = []
    for unit, error in deferred_outcomes:
        retry_units.extend(retry_children(unit, error) or [unit])

    retry_processor = process_retry_unit or process_unit
    retry_committer = None if process_retry_unit is not None else commit_unit
    unresolved: list[Any] = []
    while retry_units:
        failed_outcomes, retry_units = run_ordered_pass(
            retry_units,
            retry=True,
            processor=retry_processor,
            committer=retry_committer,
        )
        unresolved.extend(unit for unit, _error in failed_outcomes)

    if unresolved:
        locations = ", ".join(label_for(unit) for unit in unresolved[:10])
        suffix = "" if len(unresolved) <= 10 else f" and {len(unresolved) - 10} more"
        raise UnresolvedScreeningProblems(
            f"{runtime.name} {stage} has {len(unresolved)} unresolved deferred screening "
            f"work unit(s) after the end-of-stage retry: {locations}{suffix}; rerun "
            "the same stage to resume only the missing contexts"
        )


def _validated_call(
    runtime: TrackRuntime,
    stage: str,
    system: str,
    prompt: str,
    usage: dict[str, Any],
    validator: Callable[[dict[str, Any]], list[dict[str, Any]]],
    *,
    exposure_weights: dict[str, int] | None = None,
    on_usage: Callable[[], None] | None = None,
    validation_attempts: int = 2,
    call_attempts: int = 3,
    call_gate: _ScreeningCallGate | None = None,
) -> list[dict[str, Any]]:
    errors: list[str] = []
    retry_prompt = prompt
    if validation_attempts < 1:
        raise ValueError("validation_attempts must be positive")
    for _ in range(validation_attempts):
        if call_gate is not None:
            call_gate.admit()
        payload = call_json(
            runtime,
            stage,
            system,
            retry_prompt,
            usage,
            exposure_weights=exposure_weights,
            on_usage=on_usage,
            max_attempts=call_attempts,
        )
        try:
            return validator(payload)
        except ScreeningValidationError as exc:
            errors.append(str(exc))
            retry_prompt = (
                prompt
                + "\n\nVALIDATION FEEDBACK FROM THE PREVIOUS RESPONSE:\n"
                + str(exc)
                + "\nCorrect every listed contract violation and return the complete result set again."
            )
    raise ScreeningValidationError(
        f"{runtime.name} {stage} response failed strict validation: {'; '.join(errors)}"
    )


def _is_adaptive_split_error(error: BaseException) -> bool:
    if isinstance(error, (ScreeningValidationError, ScreeningResponseError)):
        return True
    message = str(error).casefold()
    return any(
        marker in message
        for marker in (
            "context length",
            "context_length",
            "maximum context",
            "max output",
            "maximum output",
            "output too large",
            "response too large",
            "too many tokens",
            "token limit",
        )
    )


def _exposure_weights(contexts: Iterable[dict[str, Any]]) -> dict[str, int]:
    """Count contexts so shared-call token allocation is explicit and reproducible."""
    return dict(
        Counter(
            str(context.get("exposure") or "").strip()
            for context in contexts
            if str(context.get("exposure") or "").strip()
        )
    )


def _update_cost_report(output_dir: Path, runtime: TrackRuntime) -> None:
    if runtime.name != "chatgpt":
        return
    # Lazy import avoids coupling the standalone accounting helper to model code.
    from scripts import cost_accounting

    cost_accounting.update_cost_report_for_run(output_dir)


def _article_lookup(candidates: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {str(article.get("pmid") or ""): article for article in candidates.get("articles", [])}


def _first_prompt(
    articles: list[dict[str, Any]],
    contexts: dict[str, dict[str, Any]],
) -> str:
    contexts_by_pmid: dict[str, list[dict[str, str]]] = {}
    for cid, value in contexts.items():
        contexts_by_pmid.setdefault(str(value["pmid"]), []).append(
            {
                "context_id": cid,
                "exposure": value["exposure"],
                "cancer": value["cancer"],
                "outcome": "Incidence",
            }
        )
    compact = []
    for article in articles:
        pmid = str(article.get("pmid") or "")
        article_contexts = contexts_by_pmid.get(pmid, [])
        if article_contexts:
            compact.append(
                {
                    "pmid": pmid,
                    "title": article.get("title") or "",
                    "abstract": str(article.get("abstract") or ""),
                    "mesh": article.get("mesh") or [],
                    "contexts": article_contexts,
                }
            )
    return FIRST_INSTRUCTIONS + "\n\nARTICLES:\n" + json.dumps(
        compact, ensure_ascii=False, separators=(",", ":")
    )


def run_first_track(
    output_dir: Path,
    candidates: dict[str, Any],
    runtime: TrackRuntime,
    batch_size: int = 20,
    force: bool = False,
    *,
    concurrency: int | None = None,
) -> dict[str, Any]:
    max_workers = _first_screen_concurrency(concurrency)
    with _exclusive_screening_stage_lock(output_dir, runtime.name, "first"):
        return _run_first_track_locked(
            output_dir,
            candidates,
            runtime,
            batch_size=batch_size,
            force=force,
            concurrency=max_workers,
        )


def _run_first_track_locked(
    output_dir: Path,
    candidates: dict[str, Any],
    runtime: TrackRuntime,
    batch_size: int = 20,
    force: bool = False,
    *,
    concurrency: int = DEFAULT_FIRST_SCREEN_CONCURRENCY,
) -> dict[str, Any]:
    retry_deferred_once = os.environ.get("FIRST_SCREEN_RETRY_DEFERRED_ONCE", "0") == "1"
    output_path = output_dir / f"{runtime.name}_first_screen.json"
    progress_path = output_dir / f"{runtime.name}_first_screen_progress.json"
    expected = expected_contexts(candidates)
    input_digest = first_input_digest(candidates, runtime.first_model)
    context_input_digests = first_context_input_digests(
        candidates, runtime.first_model
    )
    if force:
        output_path.unlink(missing_ok=True)
        _cleanup_screening_progress(
            output_dir,
            track=runtime.name,
            stage="first",
            progress_path=progress_path,
        )
    existing = (
        _load_json_strict(output_path, f"{runtime.name} first-screen final packet")
        if not force and output_path.exists()
        else {}
    )
    if existing and (
        existing.get("model") == runtime.first_model
        and existing.get("input_digest") == input_digest
    ):
        existing = _validated_completed_screening_output(
            existing,
            track=runtime.name,
            stage="first",
            model=runtime.first_model,
            input_digest=input_digest,
            expected=expected,
            candidates=candidates,
        )
        reconcile_completed_problem_ledger(
            output_dir,
            {item["context_id"]: item for item in existing["results"]},
            track=runtime.name,
            stage="first",
        )
        _cleanup_screening_progress(
            output_dir,
            track=runtime.name,
            stage="first",
            progress_path=progress_path,
        )
        _update_cost_report(output_dir, runtime)
        return existing
    existing = {}

    raw_checkpoint = (
        _load_json_strict(progress_path, f"{runtime.name} first-screen checkpoint")
        if not force and progress_path.exists()
        else {}
    )
    checkpoint = raw_checkpoint
    if checkpoint and (
        checkpoint.get("model") != runtime.first_model
        or checkpoint.get("input_digest") != input_digest
    ):
        checkpoint = {}
    layout = checkpoint.get("checkpoint_layout") if checkpoint else None
    if layout not in (None, SCREENING_PROGRESS_LAYOUT):
        raise ScreeningValidationError(
            f"{runtime.name} first-screen checkpoint layout is unsupported"
        )
    manifest_completed = (
        _validated_sharded_progress_state(
            checkpoint,
            track=runtime.name,
            stage="first",
            model=runtime.first_model,
            input_digest=input_digest,
            expected_contexts=len(expected),
        )
        if layout == SCREENING_PROGRESS_LAYOUT
        else None
    )
    generation_dir = _screening_generation_dir(
        output_dir,
        runtime.name,
        "first",
        input_digest,
    )
    if not checkpoint and generation_dir.exists():
        raise ScreeningValidationError(
            f"{runtime.name} first-screen result shards lack their matching usage state"
        )
    progress: dict[str, dict[str, Any]] = {}
    migrated_legacy = bool(checkpoint and layout is None)
    if (
        migrated_legacy
        and isinstance(checkpoint.get("results_by_context"), dict)
        and checkpoint["results_by_context"]
        and (
            checkpoint.get("usage") is None
            or (
                isinstance(checkpoint.get("usage"), dict)
                and checkpoint["usage"].get("calls") == 0
            )
        )
    ):
        raise ScreeningValidationError(
            f"{runtime.name} first-screen legacy results lack usage accounting"
        )
    checkpoint_results = (
        _load_screening_result_shards(
            output_dir,
            track=runtime.name,
            stage="first",
            model=runtime.first_model,
            input_digest=input_digest,
            expected=expected,
            context_input_digests=context_input_digests,
        )
        if layout == SCREENING_PROGRESS_LAYOUT
        else _legacy_screening_checkpoint_results(
            checkpoint,
            output_dir=output_dir,
            track=runtime.name,
            stage="first",
            model=runtime.first_model,
            input_digest=input_digest,
            expected=expected,
            context_input_digests=context_input_digests,
        )
        if checkpoint
        else {}
    )
    for cid, item in checkpoint_results.items():
        if cid in progress and progress[cid] != item:
            raise ScreeningValidationError(
                f"{runtime.name} first-screen durable results conflict for {cid}"
            )
        progress[cid] = item
    if manifest_completed is not None and manifest_completed > len(checkpoint_results):
        raise ScreeningValidationError(
            f"{runtime.name} first-screen checkpoint claims results without durable shards"
        )
    repair_manifest = (
        manifest_completed is not None
        and manifest_completed < len(checkpoint_results)
    )
    usage = checkpoint.get("usage") if checkpoint else None
    if layout == SCREENING_PROGRESS_LAYOUT:
        usage = _validated_screening_usage(
            usage,
            model=runtime.first_model,
            label=f"{runtime.name} first-screen checkpoint",
        )
    elif usage is not None:
        usage = _validated_screening_usage(
            usage,
            model=runtime.first_model,
            label=f"{runtime.name} first-screen legacy checkpoint",
        )
    else:
        if checkpoint_results:
            raise ScreeningValidationError(
                f"{runtime.name} first-screen legacy results lack usage accounting"
            )
        usage = empty_usage(runtime.first_model)
    if progress and usage["calls"] < 1:
        raise ScreeningValidationError(
            f"{runtime.name} first-screen durable results lack usage accounting"
        )
    generation_migration = checkpoint.get("generation_migration")
    deferred_by_key = _active_deferred_problems(
        output_dir,
        checkpoint,
        progress,
        track=runtime.name,
        stage="first",
    )
    state_lock = threading.RLock()
    call_gate = _ScreeningCallGate()

    def persist_progress() -> None:
        with state_lock:
            _resolve_completed_deferred_problems(output_dir, deferred_by_key, progress)
            _write_screening_progress_state(
                progress_path,
                track=runtime.name,
                stage="first",
                model=runtime.first_model,
                input_digest=input_digest,
                usage=_usage_snapshot(usage),
                completed_contexts=len(progress),
                deferred_by_key=deferred_by_key,
                generation_migration=generation_migration,
            )

    if migrated_legacy or repair_manifest:
        # Shards were written first, so a crash before this compact state swap
        # simply repeats an idempotent migration from the intact legacy file.
        persist_progress()

    article_by_pmid = _article_lookup(candidates)
    contexts_by_pmid, context_rank = _context_index(expected)
    pending_pmids = sorted(
        {base["pmid"] for cid, base in expected.items() if cid not in progress},
        key=lambda value: (not value.isdigit(), int(value) if value.isdigit() else value),
    )
    pending_articles = [article_by_pmid[pmid] for pmid in pending_pmids]
    work_units = list(enumerate(_chunks(pending_articles, batch_size), start=1))

    def context_ids_for(unit: tuple[int, list[dict[str, Any]]]) -> list[str]:
        _batch_number, article_batch = unit
        return _unit_context_ids(
            article_batch,
            contexts_by_pmid,
            context_rank,
        )

    def label_for(unit: tuple[int, list[dict[str, Any]]]) -> str:
        _batch_number, article_batch = unit
        pmids = [str(article.get("pmid") or "") for article in article_batch]
        return "PMIDs " + ",".join(pmids)

    def process_unit(
        unit: tuple[int, list[dict[str, Any]]],
    ) -> list[dict[str, Any]]:
        _batch_number, article_batch = unit
        with state_lock:
            batch_expected = {
                cid: expected[cid]
                for cid in context_ids_for(unit)
                if cid not in progress
            }
        if not batch_expected:
            return []
        prompt = _first_prompt(article_batch, batch_expected)
        try:
            return _validated_call(
                runtime,
                "first",
                FIRST_SYSTEM,
                prompt,
                usage,
                lambda payload, values=batch_expected: validate_first(payload, values),
                exposure_weights=_exposure_weights(batch_expected.values()),
                on_usage=persist_progress,
                call_gate=call_gate,
                call_attempts=1 if retry_deferred_once else 3,
                validation_attempts=1 if retry_deferred_once else 2,
            )
        except ScreeningValidationError as exc:
            # Only a response that exhausted R1's strict correction attempt is
            # eligible for article-level bisection. Durable-shard validation
            # errors occur later in commit_unit and must remain fatal.
            raise _AdaptiveFirstScreenValidationError(str(exc)) from exc

    def commit_unit(
        unit: tuple[int, list[dict[str, Any]]],
        results: list[dict[str, Any]],
    ) -> None:
        batch_number, _article_batch = unit
        if not results:
            return
        with state_lock:
            durable_results = _write_screening_result_shard(
                output_dir,
                track=runtime.name,
                stage="first",
                model=runtime.first_model,
                input_digest=input_digest,
                results=results,
                expected=expected,
                context_input_digests=context_input_digests,
            )
            progress.update({item["context_id"]: item for item in durable_results})
            # The result shard is sealed before the compact manifest advances.
            persist_progress()
            completed = len(progress)
        print(
            f"{runtime.name} first screen: batch {batch_number}; {completed}/{len(expected)} contexts",
            flush=True,
        )

    def process_retry_unit(
        unit: tuple[int, list[dict[str, Any]]],
    ) -> None:
        # Retry children seal inside their worker immediately after validation.
        # The shared re-entrant lock keeps usage/shard/manifest/ledger writes
        # serialized even when multiple adaptive children finish together.
        results = process_unit(unit)
        commit_unit(unit, results)

    def adaptive_retry_split(
        unit: tuple[int, list[dict[str, Any]]],
        error: Exception,
    ) -> list[tuple[int, list[dict[str, Any]]]] | None:
        if not isinstance(error, _AdaptiveFirstScreenValidationError):
            return None
        batch_number, article_batch = unit
        if len(article_batch) <= 1:
            return None
        midpoint = len(article_batch) // 2
        children = [
            (batch_number, article_batch[:midpoint]),
            (batch_number, article_batch[midpoint:]),
        ]
        print(
            f"{runtime.name} first screen: adaptively splitting "
            f"{len(article_batch)} articles after strict validation failure",
            flush=True,
        )
        return children

    _run_units_with_problem_deferral(
        output_dir,
        runtime,
        "first",
        work_units,
        process_unit,
        context_ids_for,
        label_for,
        deferred_by_key,
        persist_progress,
        max_workers=concurrency,
        state_lock=state_lock,
        commit_unit=commit_unit,
        call_gate=call_gate,
        adaptive_retry_split=adaptive_retry_split,
        process_retry_unit=process_retry_unit,
        continue_on_errors=retry_deferred_once,
        retry_deferred_once=retry_deferred_once,
    )

    results = sorted(progress.values(), key=lambda item: item["context_id"])
    if len(results) != len(expected):
        if retry_deferred_once:
            pending = set(expected) - set(progress)
            recorded = {cid for problem in deferred_by_key.values() for cid in problem.get("context_ids", [])}
            if pending - recorded:
                raise ScreeningValidationError("R1 retry pass left unattempted contexts without error records")
            errors = [{"unit_key": problem["unit_key"], "problem_type": problem.get("problem_type"),
                       "last_error": _safe_problem_error(RuntimeError(problem.get("last_error", ""))),
                       "last_deferred_at": problem.get("last_deferred_at"),
                       "context_ids": sorted(pending.intersection(problem.get("context_ids", [])))}
                      for problem in deferred_by_key.values()
                      if pending.intersection(problem.get("context_ids", []))]
            report = {
                "schema_version": 1, "status": "retry_pass_complete_with_deferred",
                "updated_at": utc_now(), "track": runtime.name, "stage": "first",
                "model": runtime.first_model, "input_digest": input_digest,
                "total_contexts": len(expected), "completed_contexts": len(progress),
                "deferred_contexts": len(pending), "untouched_contexts": 0,
                "automatic_retries": False, "retry_policy": "one_retry_then_record_and_proceed",
                "errors": sorted(errors, key=lambda row: row["unit_key"]),
            }
            persist_progress()
            save_json(output_dir / f"{runtime.name}_first_screen_pass_report.json", report)
            _update_cost_report(output_dir, runtime)
            raise DeferredScreeningPassComplete(report)
        raise ScreeningValidationError(f"{runtime.name} first screen is incomplete")
    packet = {
        "schema_version": 2,
        "created_at": utc_now(),
        "track": runtime.name,
        "model": runtime.first_model,
        "protocol_version": FIRST_SCREEN_PROTOCOL_VERSION,
        "input_digest": input_digest,
        "source_candidates": len(candidates.get("articles", [])),
        "source_contexts": len(expected),
        "pass": sum(item["decision"] == "PASS" for item in results),
        "fail": sum(item["decision"] == "FAIL" for item in results),
        "usage": _usage_snapshot(usage),
        "results": results,
        "packet_seal_version": 1,
    }
    packet["packet_sha256"] = stable_json_digest(packet)
    save_json(output_path, packet)
    _cleanup_screening_progress(
        output_dir,
        track=runtime.name,
        stage="first",
        progress_path=progress_path,
    )
    _update_cost_report(output_dir, runtime)
    return packet


def _second_prompt(
    articles: list[dict[str, Any]],
    contexts: dict[str, dict[str, Any]],
) -> str:
    contexts_by_pmid: dict[str, list[dict[str, str]]] = {}
    for cid, value in contexts.items():
        contexts_by_pmid.setdefault(str(value["pmid"]), []).append(
            {
                "context_id": cid,
                "exposure": value["exposure"],
                "cancer": value["cancer"],
                "outcome": "Incidence",
            }
        )
    compact = []
    for article in articles:
        pmid = str(article.get("pmid") or "")
        article_contexts = contexts_by_pmid.get(pmid, [])
        if article_contexts:
            compact.append(
                {
                    "pmid": pmid,
                    "title": article.get("title") or "",
                    "abstract": str(article.get("abstract") or ""),
                    "mesh": article.get("mesh") or [],
                    "contexts": article_contexts,
                }
            )
    return SECOND_INSTRUCTIONS + "\n\nARTICLES:\n" + json.dumps(
        compact, ensure_ascii=False, separators=(",", ":")
    )


def run_second_track(
    output_dir: Path,
    candidates: dict[str, Any],
    first_packet: dict[str, Any],
    runtime: TrackRuntime,
    batch_size: int = 8,
    force: bool = False,
    *,
    concurrency: int | None = None,
) -> dict[str, Any]:
    max_workers = _second_screen_concurrency(concurrency)
    with _exclusive_screening_stage_lock(output_dir, runtime.name, "second"):
        return _run_second_track_locked(
            output_dir,
            candidates,
            first_packet,
            runtime,
            batch_size=batch_size,
            force=force,
            concurrency=max_workers,
        )


def _run_second_track_locked(
    output_dir: Path,
    candidates: dict[str, Any],
    first_packet: dict[str, Any],
    runtime: TrackRuntime,
    batch_size: int = 8,
    force: bool = False,
    *,
    concurrency: int = DEFAULT_SECOND_SCREEN_CONCURRENCY,
) -> dict[str, Any]:
    retry_deferred_once = os.environ.get("SECOND_SCREEN_RETRY_DEFERRED_ONCE", "0") == "1"
    continue_on_errors = retry_deferred_once or os.environ.get("SECOND_SCREEN_CONTINUE_ON_ERROR", "0") == "1"
    output_path = output_dir / f"{runtime.name}_second_screen.json"
    progress_path = output_dir / f"{runtime.name}_second_screen_progress.json"
    all_expected = expected_contexts(candidates)
    first_digest = first_input_digest(candidates, runtime.first_model)
    if runtime.name == "claude_gemini" and first_packet.get("role") == "shared_gpt_r1_input":
        # Sharing an authenticated source does not generate a second billed R1.
        # Validate the paid original and exact shared content before accepting
        # the deliberately zero-usage validation input.
        source = _load_json_strict(output_dir / "chatgpt_first_screen.json", "shared R1 source")
        _validated_completed_screening_output(
            source, track="chatgpt", stage="first", model=runtime.first_model,
            input_digest=first_digest, expected=all_expected, candidates=candidates,
        )
        _validate_packet_header(first_packet, stage="first", track=runtime.name, expected_model=runtime.first_model)
        if (
            first_packet.get("source_packet_sha256") != (source.get("packet_sha256") or stable_json_digest(source))
            or first_packet.get("source_track") != "chatgpt"
            or first_packet.get("source_model") != runtime.first_model
            or first_packet.get("source_packet") != "chatgpt_first_screen.json"
            or first_packet.get("input_digest") != first_digest
            or first_packet.get("source_input_digest") != first_digest
            or first_packet.get("results") != source["results"]
            or first_packet.get("usage") != empty_usage(runtime.first_model)
            or first_packet.get("r1_calls_performed_for_validation") != 0
            or any(first_packet.get(key) != source.get(key) for key in ("source_candidates", "source_contexts", "pass", "fail"))
        ):
            raise ScreeningValidationError("Shared R1 does not match its validated paid source")
    else:
        first_packet = _validated_completed_screening_output(
            first_packet,
            track=runtime.name,
            stage="first",
            model=runtime.first_model,
            input_digest=first_digest,
            expected=all_expected,
            candidates=candidates,
        )
    passing = {
        item["context_id"]: item
        for item in first_packet.get("results", [])
        if item.get("decision") == "PASS"
    }
    expected = {cid: all_expected[cid] for cid in passing if cid in all_expected}
    input_digest = second_input_digest(candidates, first_packet, runtime.second_model)
    if force:
        output_path.unlink(missing_ok=True)
        _cleanup_screening_progress(
            output_dir,
            track=runtime.name,
            stage="second",
            progress_path=progress_path,
        )
    existing = (
        _load_json_strict(output_path, f"{runtime.name} second-screen final packet")
        if not force and output_path.exists()
        else {}
    )
    if existing and (
        existing.get("model") == runtime.second_model
        and existing.get("input_digest") == input_digest
    ):
        existing = _validated_completed_screening_output(
            existing,
            track=runtime.name,
            stage="second",
            model=runtime.second_model,
            input_digest=input_digest,
            expected=expected,
            candidates=candidates,
            first_packet=first_packet,
        )
        reconcile_completed_problem_ledger(
            output_dir,
            {item["context_id"]: item for item in existing["results"]},
            track=runtime.name,
            stage="second",
        )
        _cleanup_screening_progress(
            output_dir,
            track=runtime.name,
            stage="second",
            progress_path=progress_path,
        )
        _update_cost_report(output_dir, runtime)
        return existing
    existing = {}

    raw_checkpoint = (
        _load_json_strict(progress_path, f"{runtime.name} second-screen checkpoint")
        if not force and progress_path.exists()
        else {}
    )
    checkpoint = raw_checkpoint
    if checkpoint and (
        checkpoint.get("model") != runtime.second_model
        or checkpoint.get("input_digest") != input_digest
    ):
        checkpoint = {}
    layout = checkpoint.get("checkpoint_layout") if checkpoint else None
    if layout not in (None, SCREENING_PROGRESS_LAYOUT):
        raise ScreeningValidationError(
            f"{runtime.name} second-screen checkpoint layout is unsupported"
        )
    manifest_completed = (
        _validated_sharded_progress_state(
            checkpoint,
            track=runtime.name,
            stage="second",
            model=runtime.second_model,
            input_digest=input_digest,
            expected_contexts=len(expected),
        )
        if layout == SCREENING_PROGRESS_LAYOUT
        else None
    )
    generation_dir = _screening_generation_dir(
        output_dir,
        runtime.name,
        "second",
        input_digest,
    )
    if not checkpoint and generation_dir.exists():
        raise ScreeningValidationError(
            f"{runtime.name} second-screen result shards lack their matching usage state"
        )
    progress: dict[str, dict[str, Any]] = {}
    migrated_legacy = bool(checkpoint and layout is None)
    if (
        migrated_legacy
        and isinstance(checkpoint.get("results_by_context"), dict)
        and checkpoint["results_by_context"]
        and (
            checkpoint.get("usage") is None
            or (
                isinstance(checkpoint.get("usage"), dict)
                and checkpoint["usage"].get("calls") == 0
            )
        )
    ):
        raise ScreeningValidationError(
            f"{runtime.name} second-screen legacy results lack usage accounting"
        )
    checkpoint_results = (
        _load_screening_result_shards(
            output_dir,
            track=runtime.name,
            stage="second",
            model=runtime.second_model,
            input_digest=input_digest,
            expected=expected,
        )
        if layout == SCREENING_PROGRESS_LAYOUT
        else _legacy_screening_checkpoint_results(
            checkpoint,
            output_dir=output_dir,
            track=runtime.name,
            stage="second",
            model=runtime.second_model,
            input_digest=input_digest,
            expected=expected,
        )
        if checkpoint
        else {}
    )
    for cid, item in checkpoint_results.items():
        if cid in progress and progress[cid] != item:
            raise ScreeningValidationError(
                f"{runtime.name} second-screen durable results conflict for {cid}"
            )
        progress[cid] = item
    if manifest_completed is not None and manifest_completed > len(checkpoint_results):
        raise ScreeningValidationError(
            f"{runtime.name} second-screen checkpoint claims results without durable shards"
        )
    repair_manifest = (
        manifest_completed is not None
        and manifest_completed < len(checkpoint_results)
    )
    usage = checkpoint.get("usage") if checkpoint else None
    if layout == SCREENING_PROGRESS_LAYOUT:
        usage = _validated_screening_usage(
            usage,
            model=runtime.second_model,
            label=f"{runtime.name} second-screen checkpoint",
        )
    elif usage is not None:
        usage = _validated_screening_usage(
            usage,
            model=runtime.second_model,
            label=f"{runtime.name} second-screen legacy checkpoint",
        )
    else:
        if checkpoint_results:
            raise ScreeningValidationError(
                f"{runtime.name} second-screen legacy results lack usage accounting"
            )
        usage = empty_usage(runtime.second_model)
    if progress and usage["calls"] < 1:
        raise ScreeningValidationError(
            f"{runtime.name} second-screen durable results lack usage accounting"
        )
    deferred_by_key = _active_deferred_problems(
        output_dir,
        checkpoint,
        progress,
        track=runtime.name,
        stage="second",
    )
    state_lock = threading.RLock()
    call_gate = _ScreeningCallGate()

    def persist_progress() -> None:
        with state_lock:
            _resolve_completed_deferred_problems(
                output_dir,
                deferred_by_key,
                progress,
            )
            _write_screening_progress_state(
                progress_path,
                track=runtime.name,
                stage="second",
                model=runtime.second_model,
                input_digest=input_digest,
                usage=_usage_snapshot(usage),
                completed_contexts=len(progress),
                deferred_by_key=deferred_by_key,
            )

    if migrated_legacy or repair_manifest:
        persist_progress()

    article_by_pmid = _article_lookup(candidates)
    contexts_by_pmid, context_rank = _context_index(expected)
    pending_pmids = sorted({base["pmid"] for cid, base in expected.items() if cid not in progress})
    pending_articles = [article_by_pmid[pmid] for pmid in pending_pmids]
    work_units = list(enumerate(_chunks(pending_articles, batch_size), start=1))
    unit_contexts = {
        batch_number: _unit_context_ids(
            article_batch,
            contexts_by_pmid,
            context_rank,
        )
        for batch_number, article_batch in work_units
    }

    if continue_on_errors:
        held = {cid for problem in deferred_by_key.values() for cid in problem.get("context_ids", [])}
        original_units = work_units
        work_units = []
        unit_contexts = {}
        # Make each request its own work unit. A failure in one subchunk must
        # not suppress the other exposure/outcome contexts from that article.
        for _number, article_batch in original_units:
            ids = [cid for cid in _unit_context_ids(article_batch, contexts_by_pmid, context_rank)
                   if cid not in progress and (retry_deferred_once or cid not in held)]
            for chunk in _chunks(ids, SECOND_SCREEN_CONTEXTS_PER_CALL):
                number = len(work_units) + 1
                work_units.append((number, article_batch))
                unit_contexts[number] = chunk
        print(f"{runtime.name} second: {len(progress)} saved contexts; "
              f"{len(held - set(progress))} previously deferred; {len(work_units)} "
              f"{'retry-once' if retry_deferred_once else 'untouched'} request units", flush=True)

    def context_ids_for(unit: tuple[int, list[dict[str, Any]]]) -> list[str]:
        batch_number, _article_batch = unit
        return unit_contexts[batch_number]

    def label_for(unit: tuple[int, list[dict[str, Any]]]) -> str:
        _batch_number, article_batch = unit
        pmids = [str(article.get("pmid") or "") for article in article_batch]
        return "PMIDs " + ",".join(pmids)

    def process_unit(unit: tuple[int, list[dict[str, Any]]]) -> None:
        batch_number, article_batch = unit

        def screen_context_ids(context_ids: list[str]) -> None:
            with state_lock:
                pending_ids = [cid for cid in context_ids if cid not in progress]
            if not pending_ids:
                return
            batch_expected = {cid: expected[cid] for cid in pending_ids}
            pmids = {value["pmid"] for value in batch_expected.values()}
            prompt_articles = [
                article
                for article in article_batch
                if str(article.get("pmid") or "") in pmids
            ]
            prompt = _second_prompt(prompt_articles, batch_expected)
            try:
                results = _validated_call(
                    runtime,
                    "second",
                    SECOND_SYSTEM,
                    prompt,
                    usage,
                    lambda payload, values=batch_expected: validate_second(
                        payload, values
                    ),
                    exposure_weights=_exposure_weights(batch_expected.values()),
                    on_usage=persist_progress,
                    # Multi-context contract failures are isolated by
                    # bisection.  At the singleton leaf, one feedback-bearing
                    # correction attempt addresses Sol's observed tendency to
                    # omit a data-poor context or repeat an invalid field.  A
                    # second failure still propagates into the durable
                    # defer/resume and circuit-breaker contract.
                    validation_attempts=1 if continue_on_errors else (2 if len(pending_ids) == 1 else 1),
                    call_attempts=1,
                    call_gate=call_gate,
                )
            except Exception as exc:
                if continue_on_errors and not isinstance(exc, (*RECOVERABLE_SCREENING_PROBLEMS, _ScreeningCallCancelled)):
                    # Provider 4xx responses and malformed nested model fields
                    # are request-local failures too. Disk writes are outside
                    # this handler, so persistence failures still stop safely.
                    raise ScreeningResponseError(
                        f"{runtime.name} second request/response error ({type(exc).__name__}): {_safe_problem_error(exc)}"
                    ) from exc
                if not continue_on_errors and _is_adaptive_split_error(exc) and len(pending_ids) > 1:
                    midpoint = len(pending_ids) // 2
                    print(
                        f"{runtime.name} second screen: adaptively splitting "
                        f"{len(pending_ids)} contexts after {type(exc).__name__}",
                        flush=True,
                    )
                    screen_context_ids(pending_ids[:midpoint])
                    screen_context_ids(pending_ids[midpoint:])
                    return
                raise
            # A bounded article unit may make several calls, including adaptive
            # splits. Seal every successful subchunk immediately so an
            # interruption never rebills it, while the shared lock serializes
            # shard -> manifest advancement across workers.
            with state_lock:
                try:
                    durable_results = _write_screening_result_shard(
                        output_dir,
                        track=runtime.name,
                        stage="second",
                        model=runtime.second_model,
                        input_digest=input_digest,
                        results=results,
                        expected=expected,
                    )
                except ScreeningValidationError as exc:
                    if continue_on_errors:
                        # Keep already-billed returned rows for later diagnosis,
                        # distinct from accepted result shards and pooling input.
                        rejected = {
                            "schema_version": 1, "status": "rejected_pending_review",
                            "created_at": utc_now(), "track": runtime.name,
                            "stage": "second", "model": runtime.second_model,
                            "input_digest": input_digest, "context_ids": pending_ids,
                            "error": _safe_problem_error(exc), "results": results,
                        }
                        save_json(output_dir / f"{runtime.name}_second_screen_rejected_results"
                                  / f"rejected_{stable_json_digest(results)}.json", rejected)
                    raise
                progress.update(
                    {item["context_id"]: item for item in durable_results}
                )
                persist_progress()

        # Bound extraction output proactively even when one PMID contributes
        # dozens of exposure/disease contexts.  Any strict response/size error
        # inside one bounded chunk is then bisected further down to one context.
        for context_chunk in _chunks(
            context_ids_for(unit),
            SECOND_SCREEN_CONTEXTS_PER_CALL,
        ):
            screen_context_ids(context_chunk)
        with state_lock:
            completed = len(progress)
        print(
            f"{runtime.name} second screen: batch {batch_number}; "
            f"{completed}/{len(expected)} contexts",
            flush=True,
        )

    _run_units_with_problem_deferral(
        output_dir,
        runtime,
        "second",
        work_units,
        process_unit,
        context_ids_for,
        label_for,
        deferred_by_key,
        persist_progress,
        max_workers=concurrency,
        state_lock=state_lock,
        call_gate=call_gate,
        continue_on_errors=continue_on_errors,
        retry_deferred_once=retry_deferred_once,
    )

    results = sorted(progress.values(), key=lambda item: item["context_id"])
    if len(results) != len(expected):
        if continue_on_errors:
            pending = set(expected) - set(progress)
            recorded = {cid for problem in deferred_by_key.values() for cid in problem.get("context_ids", [])}
            if pending - recorded:
                raise ScreeningValidationError("R2 main pass left unattempted contexts without error records")
            errors = [{"unit_key": problem["unit_key"], "problem_type": problem.get("problem_type"),
                       "last_error": _safe_problem_error(RuntimeError(problem.get("last_error", ""))),
                       "last_deferred_at": problem.get("last_deferred_at"),
                       "context_ids": sorted(pending.intersection(problem.get("context_ids", [])))}
                      for problem in deferred_by_key.values()
                      if pending.intersection(problem.get("context_ids", []))]
            report = {
                "schema_version": 1, "status": "retry_pass_complete_with_deferred" if retry_deferred_once else "main_pass_complete_with_deferred",
                "updated_at": utc_now(), "track": runtime.name, "stage": "second",
                "model": runtime.second_model, "input_digest": input_digest,
                "total_contexts": len(expected), "completed_contexts": len(progress),
                "deferred_contexts": len(pending), "untouched_contexts": 0,
                "automatic_retries": False, "retry_policy": "one_retry_then_record_and_proceed" if retry_deferred_once else "defer_until_after_both_r2_passes",
                "errors": sorted(errors, key=lambda row: row["unit_key"]),
            }
            persist_progress()
            save_json(output_dir / f"{runtime.name}_second_screen_pass_report.json", report)
            _update_cost_report(output_dir, runtime)
            raise DeferredScreeningPassComplete(report)
        raise ScreeningValidationError(f"{runtime.name} second screen is incomplete")
    packet = {
        "schema_version": 2,
        "created_at": utc_now(),
        "track": runtime.name,
        "model": runtime.second_model,
        "protocol_version": SCREENING_PROTOCOL_VERSION,
        "input_digest": input_digest,
        "source_first_model": first_packet.get("model"),
        "source_first_input_digest": first_packet.get("input_digest"),
        "source_first_screen_pass": len(expected),
        "include": sum(item["eligibility"] == "INCLUDE" for item in results),
        "exclude": sum(item["eligibility"] == "EXCLUDE" for item in results),
        "needs_full_text": sum(bool(item.get("needs_full_text")) for item in results),
        "pmcid_full_text_candidates": sum(bool(item.get("full_text_eligible")) for item in results),
        "usage": _usage_snapshot(usage),
        "results": results,
        "packet_seal_version": 1,
    }
    packet["packet_sha256"] = stable_json_digest(packet)
    save_json(output_path, packet)
    _cleanup_screening_progress(
        output_dir,
        track=runtime.name,
        stage="second",
        progress_path=progress_path,
    )
    _update_cost_report(output_dir, runtime)
    return packet


def _merge_extractions(abstract: dict[str, Any], full_text: dict[str, Any]) -> dict[str, Any]:
    merged = dict(abstract or {})
    full_evidence = full_text.get("evidence") or {}
    # A P-only full-text update can carry a computed CI. A directly reported
    # interval for the same effect still takes precedence over that calculation.
    if (full_text.get("ci_imputed") and not merged.get("ci_imputed")
            and merged.get("ci_lower") is not None and merged.get("ci_upper") is not None
            and all(full_text.get(key) in (None, merged.get(key)) for key in (
                "effect_type", "effect_size", "comparison_type", "needs_inversion"))):
        full_text = {k: v for k, v in full_text.items() if k not in {
            "ci_lower", "ci_upper", "ci_confidence_level", "ci_imputed", "ci_method",
            "ci_source_p_value", "ci_source_p_value_role", "standard_error",
        }}
        full_evidence = {k: v for k, v in full_evidence.items() if k != "confidence_interval"}
        full_text["wald_derivations"] = [entry for entry in full_text.get("wald_derivations") or []
                                         if entry.get("output") != "ci_lower,ci_upper"]
    for field in EXTRACTION_FIELDS:
        if field in {"gender", "ethnicity", "location"}:
            # These are owned by R2 Sol. Conditional R3 Luna may recover
            # quantitative/JBI information, but it must preserve the R2 value or NA.
            continue
        value = full_text.get(field)
        if value is None:
            continue
        if field == "needs_inversion" and not (
            full_text.get("comparison_type") and full_evidence.get("comparison")
        ):
            # The full-text schema requires a boolean. Do not let a default
            # False silently undo an abstract direction decision without new
            # verbatim comparison evidence.
            continue
        if field == "exposure_subtype" and value == "mixed_or_unclear" and merged.get(field):
            continue
        if field == "exposure_measurement_type" and value in {"unclear", "NA"} and merged.get(field):
            continue
        if (
            field == "exposure_classification_ambiguous"
            and value is True
            and full_text.get("exposure_subtype") == "mixed_or_unclear"
            and full_text.get("exposure_measurement_type") == "unclear"
            and merged.get("exposure_subtype") != "mixed_or_unclear"
            and merged.get("exposure_measurement_type") != "unclear"
        ):
            # The full-text schema needs placeholder classification values.
            # Do not let them erase a definitive R2 Sol classification when R3
            # supplied no new exposure-classification evidence.
            continue
        if field == "wald_inputs_same_estimate" and value is False and not any(
            full_evidence.get(name)
            for name in ("effect_size", "confidence_interval", "p_value", "comparison")
        ):
            continue
        merged[field] = value
    merged_evidence = dict((abstract or {}).get("evidence") or {})
    for field, evidence in full_evidence.items():
        if field in {"gender", "ethnicity", "location"}:
            continue
        if evidence:
            merged_evidence[field] = evidence
    merged["evidence"] = merged_evidence
    if full_text.get("comparison_type") and full_evidence.get("comparison"):
        merged["effect_direction_imputed"] = False
        merged["effect_direction_imputation_reason"] = ""
    # R3 nulls mean unchanged. Do not erase the abstract's p reporting semantics
    # with metadata generated for a full-text null placeholder. Conversely,
    # recompute derived uncertainty whenever its actual inputs were revised.
    ci_replaced = any(full_text.get(field) is not None for field in ("ci_lower", "ci_upper"))
    p_replaced = full_text.get("p_value") is not None

    def changed(fields: tuple[str, ...]) -> bool:
        return any(merged.get(field) != (abstract or {}).get(field) for field in fields)

    ci_expired = (
        not ci_replaced
        and (abstract or {}).get("ci_method") == WALD_CONFIDENCE_INTERVAL_METHOD
        and changed(("effect_size", "effect_type", "p_value"))
    )
    p_expired = (
        not p_replaced
        and (abstract or {}).get("p_value_method") == WALD_P_VALUE_METHOD
        and changed(("effect_size", "effect_type", "ci_lower", "ci_upper", "ci_confidence_level"))
    )
    ci_fields = ("ci_method", "ci_source_p_value", "ci_source_p_value_role", "ci_imputed")
    if ci_replaced or ci_expired:
        for field in ci_fields:
            merged.pop(field, None)
        if ci_expired:
            merged["ci_lower"] = merged["ci_upper"] = None
        else:
            merged["ci_confidence_level"] = full_text.get("ci_confidence_level")
            for field in ci_fields:
                if full_text.get(field) is not None:
                    merged[field] = full_text[field]
    # A P value is usable for inversion only with its own test metadata.
    # Do not let a new point estimate inherit a different model's Wald test.
    p_fields = (
        "p_value_reported_as", "p_value_is_exact", "p_value_method", "p_value_test",
        "p_value_kind", "p_value_type", "p_value_relation", "p_value_is_two_sided_wald",
        "p_value_is_two_sided", "p_value_is_wald", "p_value_imputed",
        "p_value_targets_selected_estimate", "p_source_ci_role",
    )
    if not p_replaced and changed(("effect_size", "effect_type")) and merged.get("p_value") is not None:
        merged["p_value_targets_selected_estimate"] = False
    if p_replaced or p_expired:
        for field in p_fields:
            merged.pop(field, None)
        if p_expired:
            merged.update(p_value=None, p_value_reported_as="", p_value_is_exact=False)
        else:
            if not full_evidence.get("p_value"):
                merged_evidence["p_value"] = None
            for field in p_fields:
                if full_text.get(field) is not None:
                    merged[field] = full_text[field]
    if ci_replaced or ci_expired or p_replaced or p_expired:
        merged.pop("standard_error", None)
        if full_text.get("standard_error") is not None:
            merged["standard_error"] = full_text["standard_error"]
    revised_outputs = set()
    if ci_replaced or ci_expired:
        revised_outputs.add("ci_lower,ci_upper")
    if p_replaced or p_expired:
        revised_outputs.add("p_value")
    derivations = [
        entry for entry in (abstract or {}).get("wald_derivations", [])
        if entry.get("output") not in revised_outputs
    ]
    derivations.extend(full_text.get("wald_derivations") or [])
    if derivations:
        merged["wald_derivations"] = derivations
    else:
        merged.pop("wald_derivations", None)
    add_wald_derivations(merged)
    impute_effect_direction(merged)
    return merged


def validate_full_text(
    payload: dict[str, Any],
    expected: dict[str, dict[str, Any]],
    *,
    source_text: str | None = None,
    source_identifier: str | None = None,
) -> list[dict[str, Any]]:
    returned = _exact_results(payload, expected)
    results = []
    for cid, base in expected.items():
        raw = returned[cid]
        status = str(raw.get("status") or "").upper()
        code = raw.get("exclusion_code")
        reason = one_sentence(raw.get("reason"))
        if status not in {"INCLUDE", "EXCLUDE"}:
            raise ScreeningValidationError(f"Invalid full-text status for {cid}: {status!r}")
        if status == "EXCLUDE":
            if code not in EXCLUSION_CODES:
                raise ScreeningValidationError(f"Invalid full-text exclusion code for {cid}: {code!r}")
            extraction = base.get("extraction") or {}
            jbi = base.get("jbi")
            final_status = "EXCLUDE"
        else:
            if code not in (None, ""):
                raise ScreeningValidationError(f"Included full-text context {cid} has exclusion code")
            full_extraction = _normalise_extraction(
                raw.get("extraction"),
                required_source="full_text",
                source_text=source_text,
                source_identifier=source_identifier,
            )
            extraction = _merge_extractions(base.get("extraction") or {}, full_extraction)
            jbi = _strict_jbi(raw.get("jbi"))
            code = None
            final_status = "INCLUDE_META" if is_poolable(extraction, jbi) else "ELIGIBLE_NOT_POOLABLE"
        results.append(
            {
                **base,
                "final_status": final_status,
                "full_text_status": final_status,
                "exclusion_code": code,
                "reason": reason,
                "missing_key_fields": missing_key_fields(extraction),
                "invalid_key_fields": invalid_key_fields(extraction),
                "extraction": extraction,
                "jbi": jbi,
                "pmc_source_status": "full_text",
            }
        )
    return sorted(results, key=lambda item: item["context_id"])


def load_full_text_manual_adjudications(
    output_dir: Path,
    contexts: dict[str, dict[str, Any]],
) -> dict[str, dict[str, str | None]]:
    """Load conservative, run-specific resolutions for repeatedly deferred contexts."""
    path = output_dir / FULL_TEXT_MANUAL_ADJUDICATIONS_FILENAME
    if not path.exists():
        return {}
    packet = load_json(path, {})
    records = packet.get("adjudications")
    if packet.get("schema_version") != 1 or not isinstance(records, list):
        raise ScreeningValidationError(f"Invalid manual adjudication packet: {path}")
    recorded_at = one_line(packet.get("recorded_at"))
    if not recorded_at:
        raise ScreeningValidationError(f"Manual adjudication packet lacks recorded_at: {path}")
    adjudications: dict[str, dict[str, str | None]] = {}
    for record in records:
        if not isinstance(record, dict):
            raise ScreeningValidationError(f"Invalid manual adjudication record: {record!r}")
        context_id = one_line(record.get("context_id"))
        status = one_line(record.get("full_text_status")).upper()
        code = one_line(record.get("exclusion_code")) or None
        reason = one_sentence(record.get("reason"))
        if context_id not in contexts or context_id in adjudications:
            raise ScreeningValidationError(
                f"Unknown or duplicate manual adjudication context: {context_id!r}"
            )
        if status not in {"ELIGIBLE_NOT_POOLABLE", "EXCLUDE"}:
            raise ScreeningValidationError(
                f"Manual adjudication {context_id} has invalid status: {status!r}"
            )
        if status == "EXCLUDE" and code not in EXCLUSION_CODES:
            raise ScreeningValidationError(
                f"Manual adjudication {context_id} has invalid exclusion code: {code!r}"
            )
        if status != "EXCLUDE" and code is not None:
            raise ScreeningValidationError(
                f"Non-excluded manual adjudication {context_id} cannot have an exclusion code"
            )
        adjudications[context_id] = {
            "full_text_status": status,
            "exclusion_code": code,
            "reason": reason,
            "recorded_at": recorded_at,
        }
    return adjudications


def _full_text_prompt(
    expected: dict[str, dict[str, Any]],
    source_text: str,
) -> str:
    compact = [
        {
            "context_id": item["context_id"],
            "pmid": item["pmid"],
            "pmcid": item["pmcid"],
            "title": item["title"],
            "exposure": item["exposure"],
            "cancer": item["cancer"],
            "missing_key_fields": item.get("missing_key_fields") or [],
            "invalid_key_fields": item.get("invalid_key_fields") or [],
            "abstract_jbi_grade": (item.get("jbi") or {}).get("grade"),
        }
        for item in expected.values()
    ]
    return (
        FULL_TEXT_INSTRUCTIONS
        + "\n\nCONTEXTS:\n"
        + json.dumps(compact, ensure_ascii=False, separators=(",", ":"))
        + "\n\nFULL ARTICLE TEXT:\n"
        + source_text
    )


def _apply_manual_full_text_adjudication(
    item: dict[str, Any],
    adjudication: dict[str, Any] | None,
) -> None:
    if adjudication is None:
        return
    item["full_text_model_result_before_manual_adjudication"] = {
        "final_status": item.get("final_status"),
        "full_text_status": item.get("full_text_status"),
        "exclusion_code": item.get("exclusion_code"),
        "reason": item.get("reason"),
    }
    status = str(adjudication["full_text_status"])
    item.update(
        {
            "final_status": status,
            "full_text_status": status,
            "exclusion_code": adjudication["exclusion_code"],
            "reason": adjudication["reason"],
            "manual_full_text_adjudication": True,
            "manual_full_text_adjudication_source": (
                FULL_TEXT_MANUAL_ADJUDICATIONS_FILENAME
            ),
            "manual_full_text_adjudication_recorded_at": adjudication[
                "recorded_at"
            ],
        }
    )


def _validate_full_text_checkpoint_bindings(
    progress: dict[str, dict[str, Any]],
    contexts: dict[str, dict[str, Any]],
    source_manifest: dict[str, dict[str, Any]],
    manual_adjudications: dict[str, dict[str, Any]],
    model: str,
) -> None:
    """Bind durable R3 rows to the exact source and current adjudications."""
    for context_id, item in progress.items():
        context = contexts[context_id]
        pmcid = str(context.get("pmcid") or "")
        source = source_manifest[pmcid]
        if item.get("source_format_exclusion_policy") is not None:
            _validate_pdf_only_r3_exclusion(item, context, source)
            continue
        if (
            str(item.get("pmcid") or "") != pmcid
            or item.get("pmc_source_status") != "full_text"
            or item.get("pmc_source_sha256") != source.get("sha256")
            or item.get("full_text_characters_reviewed")
            != source.get("characters")
            or item.get("third_round_status") != "COMPLETED"
            or item.get("third_round_model") != model
        ):
            raise ScreeningValidationError(
                f"Durable full-text source binding is invalid for {context_id}"
            )
        adjudication = manual_adjudications.get(context_id)
        if adjudication is None:
            if item.get("manual_full_text_adjudication"):
                raise ScreeningValidationError(
                    f"Durable full-text result has a stale manual adjudication for {context_id}"
                )
            continue
        if (
            item.get("manual_full_text_adjudication") is not True
            or item.get("manual_full_text_adjudication_source")
            != FULL_TEXT_MANUAL_ADJUDICATIONS_FILENAME
            or item.get("manual_full_text_adjudication_recorded_at")
            != adjudication.get("recorded_at")
            or item.get("final_status") != adjudication.get("full_text_status")
            or item.get("full_text_status") != adjudication.get("full_text_status")
            or item.get("exclusion_code") != adjudication.get("exclusion_code")
            or item.get("reason") != adjudication.get("reason")
            or not isinstance(
                item.get("full_text_model_result_before_manual_adjudication"),
                dict,
            )
        ):
            raise ScreeningValidationError(
                f"Durable full-text manual adjudication is invalid for {context_id}"
            )


def run_full_text_track(
    output_dir: Path,
    second_packet: dict[str, Any],
    sources: dict[str, dict[str, str]],
    runtime: TrackRuntime,
    force: bool = False,
    *,
    concurrency: int | None = None,
) -> dict[str, Any]:
    max_workers = _full_text_concurrency(concurrency)
    with _exclusive_screening_stage_lock(output_dir, runtime.name, "full_text"):
        return _run_full_text_track_locked(
            output_dir,
            second_packet,
            sources,
            runtime,
            force=force,
            concurrency=max_workers,
        )


def _run_full_text_track_locked(
    output_dir: Path,
    second_packet: dict[str, Any],
    sources: dict[str, dict[str, str]],
    runtime: TrackRuntime,
    force: bool = False,
    *,
    concurrency: int = DEFAULT_FULL_TEXT_CONCURRENCY,
) -> dict[str, Any]:
    output_path = output_dir / f"{runtime.name}_full_text_review.json"
    progress_path = output_dir / f"{runtime.name}_full_text_review_progress.json"
    _validate_packet_header(
        second_packet,
        stage="second",
        track=runtime.name,
        expected_model=runtime.second_model,
    )
    _packet_context_ids(second_packet, track=runtime.name, stage="second")
    contexts = {
        item["context_id"]: item
        for item in second_packet.get("results", [])
        if is_full_text_candidate(item)
    }
    relevant_pmcids = {str(item.get("pmcid") or "") for item in contexts.values()}
    source_manifest = full_text_source_manifest(sources, relevant_pmcids)
    manual_adjudications = load_full_text_manual_adjudications(output_dir, contexts)
    input_digest = full_text_input_digest(
        second_packet,
        runtime.full_text_model,
        source_manifest,
        manual_adjudications,
    )
    if force:
        output_path.unlink(missing_ok=True)
        _cleanup_screening_progress(
            output_dir,
            track=runtime.name,
            stage="full_text",
            progress_path=progress_path,
        )
    existing = (
        _load_json_strict(output_path, f"{runtime.name} full-text final packet")
        if not force and output_path.exists()
        else {}
    )
    if existing:
        try:
            validate_full_text_packet_lineage(
                second_packet,
                existing,
                runtime.name,
                runtime.full_text_model,
                manual_adjudications=manual_adjudications,
            )
        except ScreeningValidationError:
            try:
                # Distinguish a valid prior manual-adjudication generation from
                # a corrupt sealed packet.  The former may migrate unchanged
                # contexts below; current sealed corruption must fail closed.
                validate_full_text_packet_lineage(
                    second_packet,
                    existing,
                    runtime.name,
                    runtime.full_text_model,
                )
            except ScreeningValidationError:
                if (
                    existing.get("source_second_model")
                    == second_packet.get("model")
                    and existing.get("source_second_input_digest")
                    == second_packet.get("input_digest")
                    and (
                        "packet_seal_version" in existing
                        or "packet_sha256" in existing
                    )
                ):
                    raise
        else:
            existing_results = {
                item["context_id"]: item for item in existing["results"]
            }
            reconcile_completed_problem_ledger(
                output_dir,
                existing_results,
                track=runtime.name,
                stage="full_text",
            )
            _cleanup_screening_progress(
                output_dir,
                track=runtime.name,
                stage="full_text",
                progress_path=progress_path,
            )
            _update_cost_report(output_dir, runtime)
            return existing
    source_failures = [
        {
            "pmcid": pmcid,
            "status": entry.get("status"),
            "characters": entry.get("characters"),
            "sha256": entry.get("sha256"),
            "error": entry.get("error") or "",
            "context_ids": sorted(
                cid
                for cid, context in contexts.items()
                if str(context.get("pmcid") or "") == pmcid
            ),
        }
        for pmcid, entry in sorted(source_manifest.items())
        if not is_pdf_only_r3_source(entry) and (
            entry.get("status") != "full_text"
            or isinstance(entry.get("characters"), bool)
            or not isinstance(entry.get("characters"), int)
            or int(entry.get("characters") or 0) < 2000
            or bool(entry.get("error"))
        )
    ]
    if source_failures:
        # A gated PMCID without complete source text is an operationally blocked
        # R3 unit, never a terminal screening disposition. Preserve the exact
        # source audit for retry, but remove any stale packet that could otherwise
        # be mistaken for a valid conditional-Luna result.
        output_path.unlink(missing_ok=True)
        blocked_state = {
            "schema_version": 2,
            "updated_at": utc_now(),
            "status": "blocked_incomplete_pmc_source",
            "track": runtime.name,
            "model": runtime.full_text_model,
            "protocol_version": SCREENING_PROTOCOL_VERSION,
            "input_digest": input_digest,
            "source_second_model": second_packet.get("model"),
            "source_second_input_digest": second_packet.get("input_digest"),
            "source_manifest": source_manifest,
            "source_manifest_digest": stable_json_digest(source_manifest),
            "source_failures": source_failures,
            "results_by_context": {},
        }
        if progress_path.exists():
            # A transient retrieval failure has a different source/input digest.
            # Never overwrite an earlier complete-source manifest containing
            # billed usage needed to resume its sealed result shards.
            save_json(
                _screening_generation_dir(
                    output_dir,
                    runtime.name,
                    "full_text",
                    input_digest,
                )
                / "source_blocked.json",
                blocked_state,
            )
        else:
            save_json(progress_path, blocked_state)
        failed = ", ".join(
            f"{item['pmcid']} ({item['status']})" for item in source_failures
        )
        raise ScreeningValidationError(
            "Conditional Luna screening requires complete verified PMC full text; "
            f"retry retrieval before finalization: {failed}"
        )

    reusable_previous_results: dict[str, dict[str, Any]] = {}
    reusable_previous_usage: dict[str, Any] | None = None
    if existing and (
        existing.get("model") == runtime.full_text_model
        and existing.get("input_digest") == input_digest
    ):
        validate_full_text_packet_lineage(
            second_packet,
            existing,
            runtime.name,
            runtime.full_text_model,
            manual_adjudications=manual_adjudications,
        )
        existing_results = {
            item["context_id"]: item for item in existing["results"]
        }
        reconcile_completed_problem_ledger(
            output_dir,
            existing_results,
            track=runtime.name,
            stage="full_text",
        )
        _cleanup_screening_progress(
            output_dir,
            track=runtime.name,
            stage="full_text",
            progress_path=progress_path,
        )
        _update_cost_report(output_dir, runtime)
        return existing

    # A valid prior generation may contribute unchanged contexts when only a
    # manual adjudication changed.  Its own lineage and optional integrity seal
    # must validate before any row is migrated to the new digest generation.
    if (
        existing
        and existing.get("model") == runtime.full_text_model
        and existing.get("source_manifest") == source_manifest
        and existing.get("source_second_model") == second_packet.get("model")
        and existing.get("source_second_input_digest")
        == second_packet.get("input_digest")
    ):
        try:
            validate_full_text_packet_lineage(
                second_packet,
                existing,
                runtime.name,
                runtime.full_text_model,
            )
        except ScreeningValidationError:
            if (
                "packet_seal_version" in existing
                or "packet_sha256" in existing
            ):
                # A sealed packet with otherwise matching source lineage is
                # current data corruption, not a stale legacy generation.
                raise
        else:
            previous_adjudications = _manual_full_text_adjudications_from_packet(
                existing,
                track=runtime.name,
            )
            reusable_previous_results = {
                item["context_id"]: item
                for item in existing["results"]
                if item["context_id"] in contexts
                and previous_adjudications.get(item["context_id"])
                == manual_adjudications.get(item["context_id"])
            }
            reusable_previous_usage = _validated_screening_usage(
                existing.get("usage"),
                model=runtime.full_text_model,
                label=f"{runtime.name} prior full-text final packet",
            )

    raw_checkpoint = (
        _load_json_strict(progress_path, f"{runtime.name} full-text checkpoint")
        if not force and progress_path.exists()
        else {}
    )
    checkpoint = raw_checkpoint
    if checkpoint and (
        checkpoint.get("model") != runtime.full_text_model
        or checkpoint.get("input_digest") != input_digest
    ):
        checkpoint = {}
    layout = checkpoint.get("checkpoint_layout") if checkpoint else None
    if layout not in (None, SCREENING_PROGRESS_LAYOUT):
        raise ScreeningValidationError(
            f"{runtime.name} full-text checkpoint layout is unsupported"
        )
    if checkpoint and layout is None and (
        checkpoint.get("protocol_version") != SCREENING_PROTOCOL_VERSION
        or checkpoint.get("source_second_model") != second_packet.get("model")
        or checkpoint.get("source_second_input_digest")
        != second_packet.get("input_digest")
        or checkpoint.get("source_manifest") != source_manifest
        or checkpoint.get("source_manifest_digest")
        != stable_json_digest(source_manifest)
    ):
        raise ScreeningValidationError(
            f"{runtime.name} full-text legacy checkpoint lineage is corrupt"
        )
    manifest_completed = (
        _validated_sharded_progress_state(
            checkpoint,
            track=runtime.name,
            stage="full_text",
            model=runtime.full_text_model,
            input_digest=input_digest,
            expected_contexts=len(contexts),
        )
        if layout == SCREENING_PROGRESS_LAYOUT
        else None
    )
    generation_dir = _screening_generation_dir(
        output_dir,
        runtime.name,
        "full_text",
        input_digest,
    )
    if (
        not checkpoint
        and generation_dir.exists()
        and not reusable_previous_results
    ):
        raise ScreeningValidationError(
            f"{runtime.name} full-text result shards lack their matching usage state"
        )

    migrated_legacy = bool(checkpoint and layout is None)
    if (
        migrated_legacy
        and isinstance(checkpoint.get("results_by_context"), dict)
        and checkpoint["results_by_context"]
        and (
            checkpoint.get("usage") is None
            or (
                isinstance(checkpoint.get("usage"), dict)
                and checkpoint["usage"].get("calls") == 0
            )
        )
    ):
        raise ScreeningValidationError(
            f"{runtime.name} full-text legacy results lack usage accounting"
        )
    if layout == SCREENING_PROGRESS_LAYOUT or (
        generation_dir.exists() and reusable_previous_results
    ):
        progress = _load_screening_result_shards(
            output_dir,
            track=runtime.name,
            stage="full_text",
            model=runtime.full_text_model,
            input_digest=input_digest,
            expected=contexts,
        )
    elif checkpoint:
        progress = _legacy_screening_checkpoint_results(
            checkpoint,
            output_dir=output_dir,
            track=runtime.name,
            stage="full_text",
            model=runtime.full_text_model,
            input_digest=input_digest,
            expected=contexts,
        )
    else:
        progress = {}

    migrated_final = False
    if not checkpoint and reusable_previous_results:
        for chunk in _chunks(
            sorted(
                reusable_previous_results.values(),
                key=lambda item: item["context_id"],
            ),
            SCREENING_LEGACY_MIGRATION_CHUNK_SIZE,
        ):
            durable = _write_screening_result_shard(
                output_dir,
                track=runtime.name,
                stage="full_text",
                model=runtime.full_text_model,
                input_digest=input_digest,
                results=chunk,
                expected=contexts,
            )
            for item in durable:
                existing_item = progress.get(item["context_id"])
                if existing_item is not None and existing_item != item:
                    raise ScreeningValidationError(
                        f"{runtime.name} full-text migrated results conflict for "
                        f"{item['context_id']}"
                    )
                progress[item["context_id"]] = item
        migrated_final = True

    if manifest_completed is not None and manifest_completed > len(progress):
        raise ScreeningValidationError(
            f"{runtime.name} full-text checkpoint claims results without durable shards"
        )
    repair_manifest = (
        manifest_completed is not None and manifest_completed < len(progress)
    )
    _validate_full_text_checkpoint_bindings(
        progress,
        contexts,
        source_manifest,
        manual_adjudications,
        runtime.full_text_model,
    )
    checkpoint_usage = checkpoint.get("usage") if checkpoint else None
    if layout == SCREENING_PROGRESS_LAYOUT:
        usage = _validated_screening_usage(
            checkpoint_usage,
            model=runtime.full_text_model,
            label=f"{runtime.name} full-text checkpoint",
        )
    elif checkpoint_usage is not None:
        usage = _validated_screening_usage(
            checkpoint_usage,
            model=runtime.full_text_model,
            label=f"{runtime.name} full-text legacy checkpoint",
        )
    elif reusable_previous_usage is not None:
        usage = reusable_previous_usage
    else:
        if progress:
            raise ScreeningValidationError(
                f"{runtime.name} full-text durable results lack usage accounting"
            )
        usage = empty_usage(runtime.full_text_model)
    if any(not row.get("source_format_exclusion_policy") for row in progress.values()) and usage["calls"] < 1:
        raise ScreeningValidationError(
            f"{runtime.name} full-text durable results lack usage accounting"
        )
    deferred_by_key = _active_deferred_problems(
        output_dir,
        checkpoint,
        progress,
        track=runtime.name,
        stage="full_text",
    )
    state_lock = threading.RLock()
    call_gate = _ScreeningCallGate()

    def persist_progress() -> None:
        with state_lock:
            _resolve_completed_deferred_problems(
                output_dir,
                deferred_by_key,
                progress,
            )
            _write_screening_progress_state(
                progress_path,
                track=runtime.name,
                stage="full_text",
                model=runtime.full_text_model,
                input_digest=input_digest,
                usage=_usage_snapshot(usage),
                completed_contexts=len(progress),
                deferred_by_key=deferred_by_key,
            )

    if migrated_legacy or migrated_final or repair_manifest:
        # Result shards are written before this bounded manifest.  The intact
        # legacy packet/checkpoint makes a crash in between idempotently resumable.
        persist_progress()
    unproven_pdf = [
        {"context_id": context_id, "pmcid": str(context.get("pmcid") or ""),
         "reason": "Official PDF exists, but exact-article PDF-only availability is not proven."}
        for context_id, context in contexts.items()
        if context_id not in progress
        and is_pdf_source(source_manifest[str(context.get("pmcid") or "")])
        and not is_pdf_only_r3_source(source_manifest[str(context.get("pmcid") or "")])
    ]
    if unproven_pdf:
        # This guard follows completed-shard validation. Preserve completed
        # scientific decisions and their usage, even when an unfinished sibling
        # has only a PDF fallback. No model unit has been dispatched here.
        persist_progress()
        save_json(_screening_generation_dir(output_dir, runtime.name, "full_text", input_digest)
                  / "source_blocked.json", {
            "schema_version": 1, "status": "blocked_unproven_pdf_only_availability",
            "input_digest": input_digest, "source_failures": unproven_pdf,
            "completed_contexts_preserved": len(progress), "model_calls_this_attempt": 0,
        })
        raise ScreeningValidationError(
            "PDF fallback alone does not establish PDF-only availability; retry retrieval "
            "or provide an exact official availability stub before R3."
        )
    if existing:
        output_path.unlink(missing_ok=True)

    # Existing completed shards were validated above and remain unchanged. The
    # user-authorized source rule applies only to unfinished R3 contexts.
    policy_results = [
        pdf_only_r3_exclusion(context, source_manifest[str(context.get("pmcid") or "")])
        for context_id, context in contexts.items()
        if context_id not in progress
        and is_pdf_only_r3_source(source_manifest[str(context.get("pmcid") or "")])
    ]
    if policy_results:
        durable_results = _write_screening_result_shard(
            output_dir, track=runtime.name, stage="full_text",
            model=runtime.full_text_model, input_digest=input_digest,
            results=policy_results, expected=contexts,
        )
        progress.update({item["context_id"]: item for item in durable_results})
        persist_progress()

    by_pmcid: dict[str, list[str]] = {}
    for context_id, context in contexts.items():
        if context_id in progress:
            continue
        pmcid = str(context.get("pmcid") or "")
        by_pmcid.setdefault(pmcid, []).append(context_id)
    work_units = [
        (pmcid, context_chunk)
        for pmcid in sorted(by_pmcid)
        for context_chunk in _chunks(
            sorted(by_pmcid[pmcid]),
            FULL_TEXT_CONTEXTS_PER_CALL,
        )
    ]
    full_text_request_overhead = len(FULL_TEXT_SYSTEM) + len(
        _json_output_contract_prompt("", response_schema("full_text"))
    )

    def request_characters(prompt: str) -> int:
        return len(prompt) + full_text_request_overhead

    # A complete PMC article is never silently truncated.  Refuse an article
    # that cannot fit even with one context, before issuing any new paid calls;
    # any already completed shards and usage remain resumable.
    oversized: list[tuple[str, str, int]] = []
    for pmcid, context_ids in work_units:
        for context_id in context_ids:
            prompt_length = request_characters(
                _full_text_prompt(
                    {context_id: contexts[context_id]},
                    sources[pmcid]["text"],
                )
            )
            if prompt_length > FULL_TEXT_MAX_PROMPT_CHARACTERS:
                oversized.append((pmcid, context_id, prompt_length))
    if oversized:
        persist_progress()
        sample = ", ".join(
            f"{pmcid}/{context_id} ({characters} characters)"
            for pmcid, context_id, characters in oversized[:5]
        )
        raise ScreeningValidationError(
            "Conditional Luna full-text prompt exceeds the complete-text safety "
            f"limit of {FULL_TEXT_MAX_PROMPT_CHARACTERS} characters; no source was "
            f"truncated: {sample}"
        )

    def context_ids_for(unit: tuple[str, list[str]]) -> list[str]:
        _pmcid, context_ids = unit
        return context_ids

    def label_for(unit: tuple[str, list[str]]) -> str:
        pmcid, context_ids = unit
        return f"PMCID {pmcid} ({len(context_ids)} context(s))"

    def process_unit(unit: tuple[str, list[str]]) -> None:
        pmcid, initial_context_ids = unit

        def screen_context_ids(context_ids: list[str]) -> None:
            with state_lock:
                pending_ids = [
                    context_id
                    for context_id in context_ids
                    if context_id not in progress
                ]
            if not pending_ids:
                return
            expected = {context_id: contexts[context_id] for context_id in pending_ids}
            prompt = _full_text_prompt(expected, sources[pmcid]["text"])
            if request_characters(prompt) > FULL_TEXT_MAX_PROMPT_CHARACTERS:
                if len(pending_ids) == 1:  # guarded by the preflight above
                    raise ScreeningValidationError(
                        f"Complete PMC text cannot fit the R3 prompt for {pending_ids[0]}"
                    )
                midpoint = len(pending_ids) // 2
                screen_context_ids(pending_ids[:midpoint])
                screen_context_ids(pending_ids[midpoint:])
                return
            try:
                call_gate.admit()
                results = _validated_call(
                    runtime,
                    "full_text",
                    FULL_TEXT_SYSTEM,
                    prompt,
                    usage,
                    lambda payload, values=expected, text=sources[pmcid]["text"], identifier=pmcid: validate_full_text(
                        payload,
                        values,
                        source_text=text,
                        source_identifier=identifier,
                    ),
                    exposure_weights=_exposure_weights(expected.values()),
                    on_usage=persist_progress,
                    validation_attempts=1,
                    call_attempts=1,
                )
            except Exception as exc:
                if _is_adaptive_split_error(exc) and len(pending_ids) > 1:
                    midpoint = len(pending_ids) // 2
                    print(
                        f"{runtime.name} full-text screen: adaptively splitting "
                        f"{len(pending_ids)} contexts for {pmcid} after "
                        f"{type(exc).__name__}",
                        flush=True,
                    )
                    screen_context_ids(pending_ids[:midpoint])
                    screen_context_ids(pending_ids[midpoint:])
                    return
                raise
            for item in results:
                item["third_round_status"] = "COMPLETED"
                item["third_round_model"] = runtime.full_text_model
                item["full_text_characters_reviewed"] = len(sources[pmcid]["text"])
                item["pmc_source_sha256"] = source_manifest[pmcid]["sha256"]
                _apply_manual_full_text_adjudication(
                    item,
                    manual_adjudications.get(item["context_id"]),
                )
            # Preserve every successful bounded/adaptively split response before
            # its worker advances. Complete source bindings are attached first;
            # the lock then makes shard -> manifest advancement atomic relative
            # to all other R3 workers and usage callbacks.
            with state_lock:
                durable_results = _write_screening_result_shard(
                    output_dir,
                    track=runtime.name,
                    stage="full_text",
                    model=runtime.full_text_model,
                    input_digest=input_digest,
                    results=results,
                    expected=contexts,
                )
                progress.update(
                    {item["context_id"]: item for item in durable_results}
                )
                persist_progress()

        screen_context_ids(initial_context_ids)
        with state_lock:
            completed = len(progress)
        print(
            f"{runtime.name} full-text screen: {pmcid}; "
            f"{completed}/{len(contexts)} contexts",
            flush=True,
        )

    _run_units_with_problem_deferral(
        output_dir,
        runtime,
        "full_text",
        work_units,
        process_unit,
        context_ids_for,
        label_for,
        deferred_by_key,
        persist_progress,
        max_workers=concurrency,
        state_lock=state_lock,
        call_gate=call_gate,
    )

    results = sorted(progress.values(), key=lambda item: item["context_id"])
    if len(results) != len(contexts):
        raise ScreeningValidationError(f"{runtime.name} full-text screen is incomplete")
    packet = {
        "schema_version": 2,
        "created_at": utc_now(),
        "track": runtime.name,
        "model": runtime.full_text_model,
        "protocol_version": SCREENING_PROTOCOL_VERSION,
        "input_digest": input_digest,
        "source_second_model": second_packet.get("model"),
        "source_second_input_digest": second_packet.get("input_digest"),
        "source_manifest": source_manifest,
        "source_manifest_digest": stable_json_digest(source_manifest),
        "contexts": len(results),
        "status_counts": dict(Counter(item["full_text_status"] for item in results)),
        "manual_full_text_adjudications": len(manual_adjudications),
        "manual_full_text_adjudications_digest": (
            manual_full_text_adjudications_digest(manual_adjudications)
        ),
        "usage": _usage_snapshot(usage),
        "results": results,
    }
    validate_full_text_packet_lineage(
        second_packet,
        packet,
        runtime.name,
        runtime.full_text_model,
        manual_adjudications=manual_adjudications,
    )
    packet["packet_seal_version"] = 1
    packet["packet_sha256"] = stable_json_digest(packet)
    save_json(output_path, packet)
    _cleanup_screening_progress(
        output_dir,
        track=runtime.name,
        stage="full_text",
        progress_path=progress_path,
    )
    _update_cost_report(output_dir, runtime)
    return packet


def _whole_food_subtype_review_reasons(item: dict[str, Any]) -> list[str]:
    """Return deterministic reasons that related-component evidence needs review."""
    exposure_key = str(item.get("exposure") or "").casefold()
    exposure_config = {
        "tomato": {
            "label": "Tomato",
            "component": "lycopene",
            "component_pattern": r"\blycopene\b|\blyc-o-mato\b",
            "food_pattern": r"\btomato(?:es)?\b",
        },
        "pepper (capsicum)": {
            "label": "Pepper (Capsicum)",
            "component": "capsaicin",
            "component_pattern": r"\bcapsaicin\b|\bcapsaicinoids?\b",
            "food_pattern": (
                r"\bcapsicum\b|\b(?:bell|sweet|chile|chili|chilli|hot|red|green|"
                r"cayenne|jalape(?:n|\u00f1)o) peppers?\b|\bpaprika\b|\bpimientos?\b|\bpimentos?\b"
            ),
        },
    }.get(exposure_key)
    if not exposure_config:
        return []

    extraction = item.get("extraction") or {}
    subtype = str(extraction.get("exposure_subtype") or "mixed_or_unclear")
    if subtype == "mixed_or_unclear":
        return []
    if subtype != "whole_food":
        return [f"model_classified_{subtype}"]

    evidence = extraction.get("evidence") or {}

    def excerpt(field: str) -> str:
        return one_line((evidence.get(field) or {}).get("excerpt"))

    comparison_text = " ".join(
        filter(None, [one_line(extraction.get("comparison_type")), excerpt("comparison")])
    ).casefold()
    measurement_text = excerpt("exposure_measurement").casefold()
    target_text = f"{comparison_text} {measurement_text}".strip()
    component_pattern = exposure_config["component_pattern"]
    food_pattern = exposure_config["food_pattern"]
    component_name = exposure_config["component"]
    whole_food_cue = bool(re.search(food_pattern, comparison_text))
    biomarker_pattern = (
        rf"\b(?:serum|plasma|blood|circulating|biospecimen)\b.{{0,80}}(?:{component_pattern})|"
        rf"(?:{component_pattern}).{{0,80}}\b(?:serum|plasma|blood|circulating|biospecimen)\b"
    )
    supplement_pattern = (
        rf"(?:{component_pattern}|{food_pattern}).{{0,50}}\b(?:supplement|capsule|tablet|dose|extract)\b|"
        rf"\b(?:supplement|capsule|tablet)\b.{{0,50}}(?:{component_pattern}|{food_pattern})"
    )
    dietary_component_pattern = (
        rf"\b(?:dietary|total)\b.{{0,30}}(?:{component_pattern})|"
        rf"(?:{component_pattern}).{{0,30}}\bintake\b"
    )

    reasons = []
    source_measurement = extraction.get("exposure_measurement_type_original") if extraction.get("exposure_measurement_overridden") is True else extraction.get("exposure_measurement_type")
    if source_measurement == "human_biospecimen":
        reasons.append("whole_food_conflicts_with_human_biospecimen_measurement")
    elif re.search(biomarker_pattern, comparison_text) or (
        re.search(biomarker_pattern, measurement_text) and not whole_food_cue
    ):
        reasons.append(f"whole_food_conflicts_with_{component_name}_biomarker_evidence")
    if re.search(supplement_pattern, target_text):
        reasons.append("whole_food_conflicts_with_supplement_evidence")
    if re.search(dietary_component_pattern, comparison_text) and not whole_food_cue:
        reasons.append(f"whole_food_conflicts_with_dietary_{component_name}_evidence")
    elif re.search(component_pattern, comparison_text) and not whole_food_cue:
        reasons.append(f"whole_food_conflicts_with_{component_name}_component_evidence")
    return reasons


def apply_whole_food_subtype_disposition(item: dict[str, Any]) -> dict[str, Any]:
    """Quarantine related components before whole-food pooling and reporting."""
    if item.get("final_status") != "INCLUDE_META":
        return item
    reasons = _whole_food_subtype_review_reasons(item)
    if not reasons:
        return item

    guarded = dict(item)
    guarded["screening_reason_before_subtype_guard"] = item.get("reason")
    guarded["subtype_review_reasons"] = reasons
    guarded["final_status"] = "ELIGIBLE_SUBTYPE_REVIEW"
    guarded["full_text_status"] = "ELIGIBLE_SUBTYPE_REVIEW"
    exposure_label = str(item.get("exposure") or "whole-food")
    subtype = str((item.get("extraction") or {}).get("exposure_subtype") or "mixed_or_unclear")
    if reasons == [f"model_classified_{subtype}"]:
        label = subtype.replace("_", "-")
        guarded["reason"] = one_sentence(
            f"The study is relevant {exposure_label} evidence, but its {label} exposure subtype is retained for separate review rather than pooled with the whole food"
        )
    else:
        guarded["reason"] = (
            f"The study is relevant {exposure_label} evidence, but its supporting text conflicts with the "
            "whole-food subtype and requires separate review before pooling."
        )
    return guarded


def _validate_packet_header(
    packet: dict[str, Any],
    *,
    stage: str,
    track: str,
    expected_model: str,
) -> None:
    """Reject stale, cross-provider, or model-substituted screening packets."""
    if not isinstance(packet, dict):
        raise ScreeningValidationError(f"{track} {stage} packet must be an object")
    # New packets carry an integrity seal.  Legacy packets without either seal
    # field remain readable, but a partial seal must never downgrade itself to
    # the legacy path merely because one field was deleted or set to null.
    if "packet_seal_version" in packet or "packet_sha256" in packet:
        seal_payload = dict(packet)
        recorded_seal = seal_payload.pop("packet_sha256", None)
        if (
            packet.get("packet_seal_version") != 1
            or recorded_seal != stable_json_digest(seal_payload)
        ):
            raise ScreeningValidationError(
                f"{track} {stage} packet integrity seal is invalid"
            )
    if packet.get("schema_version") != 2:
        raise ScreeningValidationError(
            f"{track} {stage} packet has unsupported schema_version "
            f"{packet.get('schema_version')!r}"
        )
    if packet.get("track") != track:
        raise ScreeningValidationError(
            f"{track} {stage} packet has track {packet.get('track')!r}"
        )
    if packet.get("model") != expected_model:
        raise ScreeningValidationError(
            f"{track} {stage} packet uses model {packet.get('model')!r}; "
            f"expected {expected_model!r}"
        )
    expected_protocol = FIRST_SCREEN_PROTOCOL_VERSION if stage == "first" else SCREENING_PROTOCOL_VERSION
    if packet.get("protocol_version") != expected_protocol:
        raise ScreeningValidationError(
            f"{track} {stage} packet uses protocol_version "
            f"{packet.get('protocol_version')!r}; expected {expected_protocol}"
        )
    digest = packet.get("input_digest")
    if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ScreeningValidationError(f"{track} {stage} packet has an invalid input_digest")


def _packet_context_ids(
    packet: dict[str, Any],
    *,
    track: str,
    stage: str,
) -> list[str]:
    results = packet.get("results")
    if not isinstance(results, list):
        raise ScreeningValidationError(f"{track} {stage} results must be an array")
    identifiers: list[str] = []
    for result in results:
        if not isinstance(result, dict):
            raise ScreeningValidationError(
                f"{track} {stage} contains a non-object result"
            )
        cid = str(result.get("context_id") or "")
        if not cid:
            raise ScreeningValidationError(
                f"{track} {stage} contains a result without context_id"
            )
        identifiers.append(cid)
    if len(identifiers) != len(set(identifiers)):
        raise ScreeningValidationError(f"{track} {stage} contains duplicate context_id values")
    return identifiers


def _require_exact_context_ids(
    packet: dict[str, Any],
    expected: Iterable[str],
    *,
    track: str,
    stage: str,
) -> None:
    actual_ids = _packet_context_ids(packet, track=track, stage=stage)
    expected_ids = set(expected)
    actual_set = set(actual_ids)
    if actual_set != expected_ids:
        missing = sorted(expected_ids - actual_set)
        unexpected = sorted(actual_set - expected_ids)
        raise ScreeningValidationError(
            f"{track} {stage} context lineage mismatch; "
            f"missing={missing}, unexpected={unexpected}"
        )


def _manual_full_text_adjudications_from_packet(
    packet: dict[str, Any],
    *,
    track: str,
) -> dict[str, dict[str, Any]]:
    """Recover and validate adjudication content embedded in full-text results."""
    adjudications: dict[str, dict[str, Any]] = {}
    for item in packet.get("results", []):
        if not item.get("manual_full_text_adjudication"):
            continue
        context_id = one_line(item.get("context_id"))
        status = one_line(item.get("full_text_status")).upper()
        code = one_line(item.get("exclusion_code")) or None
        recorded_at = one_line(item.get("manual_full_text_adjudication_recorded_at"))
        if not context_id or context_id in adjudications:
            raise ScreeningValidationError(
                f"{track} full_text packet has a duplicate manual adjudication"
            )
        if item.get("manual_full_text_adjudication_source") != (
            FULL_TEXT_MANUAL_ADJUDICATIONS_FILENAME
        ):
            raise ScreeningValidationError(
                f"{track} full_text manual adjudication {context_id} has an invalid source"
            )
        if not recorded_at:
            raise ScreeningValidationError(
                f"{track} full_text manual adjudication {context_id} lacks recorded_at"
            )
        if status not in {"ELIGIBLE_NOT_POOLABLE", "EXCLUDE"}:
            raise ScreeningValidationError(
                f"{track} full_text manual adjudication {context_id} has invalid status"
            )
        if item.get("final_status") != status:
            raise ScreeningValidationError(
                f"{track} full_text manual adjudication {context_id} has inconsistent status"
            )
        if status == "EXCLUDE" and code not in EXCLUSION_CODES:
            raise ScreeningValidationError(
                f"{track} full_text manual adjudication {context_id} has invalid exclusion code"
            )
        if status != "EXCLUDE" and code is not None:
            raise ScreeningValidationError(
                f"{track} full_text manual adjudication {context_id} has an exclusion code"
            )
        adjudications[context_id] = {
            "full_text_status": status,
            "exclusion_code": code,
            "reason": one_sentence(item.get("reason")),
            "recorded_at": recorded_at,
        }
    declared_count = packet.get("manual_full_text_adjudications")
    if (
        isinstance(declared_count, bool)
        or not isinstance(declared_count, int)
        or declared_count != len(adjudications)
    ):
        raise ScreeningValidationError(
            f"{track} full_text manual adjudication count is inconsistent"
        )
    return adjudications


def validate_full_text_packet_lineage(
    second_packet: dict[str, Any],
    full_text_packet: dict[str, Any],
    track: str,
    expected_model: str,
    *,
    manual_adjudications: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Validate a durable full-text packet without refetching its PMC sources."""
    _validate_packet_header(
        full_text_packet,
        stage="full_text",
        track=track,
        expected_model=expected_model,
    )
    expected_contexts = {
        str(item.get("context_id") or ""): item
        for item in second_packet.get("results", [])
        if is_full_text_candidate(item)
    }
    if "" in expected_contexts:
        raise ScreeningValidationError(
            f"{track} second packet has a full-text candidate without context_id"
        )
    _require_exact_context_ids(
        full_text_packet,
        expected_contexts,
        track=track,
        stage="full_text",
    )
    if full_text_packet.get("source_second_model") != second_packet.get("model"):
        raise ScreeningValidationError(
            f"{track} full_text packet is not linked to the current second-screen model"
        )
    if full_text_packet.get("source_second_input_digest") != second_packet.get("input_digest"):
        raise ScreeningValidationError(
            f"{track} full_text packet is not linked to the current second-screen digest"
        )

    manifest = full_text_packet.get("source_manifest")
    if not isinstance(manifest, dict):
        raise ScreeningValidationError(f"{track} full_text source_manifest must be an object")
    expected_pmcids = {
        str(item.get("pmcid") or "") for item in expected_contexts.values()
    }
    if set(manifest) != expected_pmcids:
        raise ScreeningValidationError(
            f"{track} full_text source manifest does not match the expected PMCIDs"
        )
    for pmcid, entry in manifest.items():
        if not isinstance(entry, dict):
            raise ScreeningValidationError(
                f"{track} full_text source manifest entry {pmcid!r} must be an object"
            )
        status = entry.get("status")
        characters = entry.get("characters")
        sha256 = entry.get("sha256")
        if status != "full_text":
            raise ScreeningValidationError(
                f"{track} gated PMCID {pmcid} lacks complete verified full text "
                f"(status={status!r})"
            )
        minimum_characters = 0 if is_pdf_only_r3_source(entry) else 2000
        if isinstance(characters, bool) or not isinstance(characters, int) or characters < minimum_characters:
            raise ScreeningValidationError(
                f"{track} full_text source manifest has invalid character count"
            )
        if not isinstance(sha256, str) or not re.fullmatch(r"[0-9a-f]{64}", sha256):
            raise ScreeningValidationError(
                f"{track} full_text source manifest has invalid SHA-256"
            )
        if not isinstance(entry.get("error"), str):
            raise ScreeningValidationError(
                f"{track} full_text source manifest has invalid error field"
            )
        if entry.get("error"):
            raise ScreeningValidationError(
                f"{track} complete PMC source {pmcid} cannot retain a retrieval error"
            )
    if full_text_packet.get("source_manifest_digest") != stable_json_digest(manifest):
        raise ScreeningValidationError(
            f"{track} full_text source-manifest digest is stale"
        )

    packet_adjudications = _manual_full_text_adjudications_from_packet(
        full_text_packet,
        track=track,
    )
    packet_manual_digest = manual_full_text_adjudications_digest(packet_adjudications)
    if manual_adjudications is not None and (
        manual_full_text_adjudications_digest(manual_adjudications)
        != packet_manual_digest
    ):
        raise ScreeningValidationError(
            f"{track} full_text packet does not match the current manual adjudications"
        )
    digest_field_present = "manual_full_text_adjudications_digest" in full_text_packet
    if not digest_field_present:
        raise ScreeningValidationError(
            f"{track} full_text packet lacks a manual-adjudication digest"
        )
    stored_manual_digest = full_text_packet.get(
        "manual_full_text_adjudications_digest"
    )
    if stored_manual_digest is not None and (
        not isinstance(stored_manual_digest, str)
        or not re.fullmatch(r"[0-9a-f]{64}", stored_manual_digest)
    ):
        raise ScreeningValidationError(
            f"{track} full_text packet has an invalid manual-adjudication digest"
        )
    if stored_manual_digest != packet_manual_digest:
        raise ScreeningValidationError(
            f"{track} full_text packet manual-adjudication digest is inconsistent"
        )
    expected_digest = full_text_input_digest(
        second_packet,
        expected_model,
        manifest,
        packet_adjudications,
    )
    if full_text_packet.get("input_digest") != expected_digest:
        raise ScreeningValidationError(
            f"{track} full_text input_digest does not match its second-screen/source lineage"
        )
    if full_text_packet.get("contexts") != len(expected_contexts):
        raise ScreeningValidationError(f"{track} full_text context count is inconsistent")
    usage = full_text_packet.get("usage")
    model_reviewed_pmcids = {
        str(item.get("pmcid") or "") for item in full_text_packet.get("results", [])
        if item.get("source_format_exclusion_policy") is None
    }
    if expected_contexts and (
        not isinstance(usage, dict)
        or usage.get("model") != expected_model
        or isinstance(usage.get("calls"), bool)
        or not isinstance(usage.get("calls"), int)
        or usage.get("calls", 0) < len(model_reviewed_pmcids)
    ):
        raise ScreeningValidationError(
            f"{track} full_text packet lacks an actual {expected_model} call "
            "for every gated PMCID"
        )
    for item in full_text_packet.get("results", []):
        pmcid = str(item.get("pmcid") or "")
        expected_context = expected_contexts[item["context_id"]]
        if pmcid != str(expected_context.get("pmcid") or ""):
            raise ScreeningValidationError(
                f"{track} full_text result {item['context_id']} changed its gated PMCID"
            )
        source = manifest[pmcid]
        if item.get("source_format_exclusion_policy") is not None:
            _validate_pdf_only_r3_exclusion(item, expected_context, source)
            continue
        if item.get("pmc_source_status") != source["status"]:
            raise ScreeningValidationError(
                f"{track} full_text result {item['context_id']} has inconsistent source status"
            )
        if item.get("pmc_source_sha256") != source["sha256"]:
            raise ScreeningValidationError(
                f"{track} full_text result {item['context_id']} has inconsistent source digest"
            )
        if source["status"] == "full_text" and item.get(
            "full_text_characters_reviewed"
        ) != source["characters"]:
            raise ScreeningValidationError(
                f"{track} full_text result {item['context_id']} has inconsistent source length"
            )
        if (
            item.get("third_round_status") != "COMPLETED"
            or item.get("third_round_model") != expected_model
        ):
            raise ScreeningValidationError(
                f"{track} full_text result {item['context_id']} lacks a completed "
                f"{expected_model} third-round result"
            )
    return {
        "model": full_text_packet["model"],
        "input_digest": full_text_packet["input_digest"],
    }


def validate_track_lineage(
    candidates: dict[str, Any],
    first_packet: dict[str, Any],
    second_packet: dict[str, Any],
    full_text_packet: dict[str, Any],
    track: str,
    expected_models: dict[str, str],
) -> dict[str, Any]:
    """Validate candidate -> first -> second -> full-text lineage before finalization."""
    if set(expected_models) != {"first", "second", "full_text"} or not all(
        isinstance(value, str) and value for value in expected_models.values()
    ):
        raise ScreeningValidationError(f"{track} expected model configuration is incomplete")

    _validate_packet_header(
        first_packet,
        stage="first",
        track=track,
        expected_model=expected_models["first"],
    )
    expected = expected_contexts(candidates)
    _require_exact_context_ids(
        first_packet,
        expected,
        track=track,
        stage="first",
    )
    for item in first_packet.get("results", []):
        if item.get("decision") not in {"PASS", "FAIL"}:
            raise ScreeningValidationError(
                f"{track} first result {item['context_id']} has an invalid decision"
            )
    expected_first_digest = first_input_digest(candidates, expected_models["first"])
    if first_packet.get("input_digest") != expected_first_digest:
        raise ScreeningValidationError(
            f"{track} first input_digest does not match candidates.json"
        )

    _validate_packet_header(
        second_packet,
        stage="second",
        track=track,
        expected_model=expected_models["second"],
    )
    passing = {
        item["context_id"]
        for item in first_packet.get("results", [])
        if item.get("decision") == "PASS"
    }
    _require_exact_context_ids(
        second_packet,
        passing,
        track=track,
        stage="second",
    )
    for item in second_packet.get("results", []):
        if item.get("eligibility") not in {"INCLUDE", "EXCLUDE"}:
            raise ScreeningValidationError(
                f"{track} second result {item['context_id']} has invalid eligibility"
            )
    if second_packet.get("source_first_model") != first_packet.get("model"):
        raise ScreeningValidationError(
            f"{track} second packet is not linked to the current first-screen model"
        )
    if second_packet.get("source_first_input_digest") != first_packet.get("input_digest"):
        raise ScreeningValidationError(
            f"{track} second packet is not linked to the current first-screen digest"
        )
    expected_second_digest = second_input_digest(
        candidates,
        first_packet,
        expected_models["second"],
    )
    if second_packet.get("input_digest") != expected_second_digest:
        raise ScreeningValidationError(
            f"{track} second input_digest does not match candidate/first-screen lineage"
        )

    validate_full_text_packet_lineage(
        second_packet,
        full_text_packet,
        track,
        expected_models["full_text"],
    )
    return {
        "protocol_version": SCREENING_PROTOCOL_VERSION,
        "screening_models": {
            "first": first_packet["model"],
            "second": second_packet["model"],
            "full_text": full_text_packet["model"],
        },
        "screening_input_digests": {
            "first": first_packet["input_digest"],
            "second": second_packet["input_digest"],
            "full_text": full_text_packet["input_digest"],
        },
    }


def finalize_track(
    candidates: dict[str, Any],
    first_packet: dict[str, Any],
    second_packet: dict[str, Any],
    full_text_packet: dict[str, Any],
    track: str,
) -> dict[str, Any]:
    expected = expected_contexts(candidates)
    first = {item["context_id"]: item for item in first_packet.get("results", [])}
    second = {item["context_id"]: item for item in second_packet.get("results", [])}
    full_text = {item["context_id"]: item for item in full_text_packet.get("results", [])}
    articles = _article_lookup(candidates)
    results = []
    for cid, base in expected.items():
        first_item = first.get(cid)
        if not first_item:
            raise ScreeningValidationError(f"{track} finalization lacks first-screen context {cid}")
        if first_item["decision"] == "FAIL":
            final = {
                **{
                    key: value
                    for key, value in base.items()
                    if key != "protocol_exclusion" and not key.startswith("_")
                },
                "final_status": "EXCLUDE",
                "full_text_status": "EXCLUDE",
                "screen_layer": "first",
                "exclusion_code": "S1-NOT-DIRECT",
                "reason": one_sentence(first_item["reason"]),
                "extraction": None,
                "jbi": None,
            }
        else:
            second_item = second.get(cid)
            if not second_item:
                raise ScreeningValidationError(f"{track} finalization lacks second-screen context {cid}")
            if second_item["eligibility"] == "EXCLUDE":
                final = {
                    **second_item,
                    "final_status": "EXCLUDE",
                    "full_text_status": "EXCLUDE",
                    "screen_layer": "second",
                }
            elif cid in full_text:
                final = {**full_text[cid], "screen_layer": "full_text"}
                if isinstance(final.get("extraction"), dict):
                    final["extraction"] = dict(final["extraction"])
                    add_wald_derivations(final["extraction"])
                    final["missing_key_fields"] = missing_key_fields(
                        final["extraction"]
                    )
                    final["invalid_key_fields"] = invalid_key_fields(
                        final["extraction"]
                    )
                    if final.get("final_status") != "EXCLUDE":
                        poolable = is_poolable(final["extraction"], final.get("jbi"))
                        final_status = (
                            "INCLUDE_META" if poolable else "ELIGIBLE_NOT_POOLABLE"
                        )
                        if final_status != final.get("final_status"):
                            final["reason"] = (
                                "Wald-derived uncertainty completed the key evidence, "
                                "and the JBI grade is Moderate or Good."
                                if poolable
                                else final.get("reason")
                            )
                        final["final_status"] = final_status
                        final["full_text_status"] = final_status
            else:
                final_extraction = (
                    dict(second_item["extraction"])
                    if isinstance(second_item.get("extraction"), dict)
                    else second_item.get("extraction")
                )
                add_wald_derivations(final_extraction)
                poolable = is_poolable(final_extraction, second_item.get("jbi"))
                final_status = "INCLUDE_META" if poolable else "ELIGIBLE_NOT_POOLABLE"
                reason = (
                    "The title, abstract, and MeSH extraction contains complete Moderate-or-Good evidence for pooling."
                    if poolable
                    else "The study is relevant, but required evidence remains incomplete or its JBI grade is Fair."
                )
                final = {
                    **second_item,
                    "final_status": final_status,
                    "full_text_status": final_status,
                    "screen_layer": "second",
                    "reason": reason,
                    "missing_key_fields": missing_key_fields(final_extraction),
                    "invalid_key_fields": invalid_key_fields(final_extraction),
                    "extraction": final_extraction,
                }
        protocol_block = protocol_exclusion(articles.get(str(base.get("pmid") or ""), base))
        if protocol_block:
            code, reason = protocol_block
            final.update(
                {
                    "final_status": "EXCLUDE",
                    "full_text_status": "EXCLUDE",
                    "screen_layer": "deterministic_protocol",
                    "exclusion_code": code,
                    "reason": reason,
                    "extraction": None,
                    "jbi": None,
                }
            )
        final = apply_whole_food_subtype_disposition(final)
        from scripts.dietary_only_policy import apply_record
        final = apply_record(final, base.get("exposure"))
        final["track"] = track
        results.append(final)
    results.sort(key=lambda item: item["context_id"])
    moderate_good_missing = [
        item
        for item in results
        if item.get("final_status") == "ELIGIBLE_NOT_POOLABLE"
        and (item.get("jbi") or {}).get("grade") in {"Moderate", "Good"}
        and missing_key_fields(item.get("extraction"))
    ]
    missing_field_contexts = Counter(
        field
        for item in moderate_good_missing
        for field in missing_key_fields(item.get("extraction"))
    )
    missing_field_pmids = {
        field: sorted(
            {
                str(item.get("pmid"))
                for item in moderate_good_missing
                if field in missing_key_fields(item.get("extraction"))
            }
        )
        for field in KEY_EVIDENCE_FIELDS
    }
    return {
        "schema_version": 2,
        "created_at": utc_now(),
        "track": track,
        "publication_date_start": candidates.get("publication_date_start"),
        "publication_date_end": candidates.get("publication_date_end"),
        "counts": dict(Counter(item["final_status"] for item in results)),
        "wald_confidence_intervals_computed": sum(
            (item.get("extraction") or {}).get("ci_method")
            == WALD_CONFIDENCE_INTERVAL_METHOD
            for item in results
            if item.get("final_status") != "EXCLUDE"
        ),
        "wald_confidence_interval_method": WALD_CONFIDENCE_INTERVAL_METHOD,
        "wald_p_values_computed": sum(
            (item.get("extraction") or {}).get("p_value_method")
            == WALD_P_VALUE_METHOD
            for item in results
            if item.get("final_status") != "EXCLUDE"
        ),
        "wald_p_value_method": WALD_P_VALUE_METHOD,
        "moderate_good_missing_key_evidence": {
            "contexts": len(moderate_good_missing),
            "unique_pmids": len(
                {str(item.get("pmid")) for item in moderate_good_missing}
            ),
            "by_field_contexts": {
                field: missing_field_contexts.get(field, 0)
                for field in KEY_EVIDENCE_FIELDS
            },
            "by_field_unique_pmids": {
                field: len(missing_field_pmids[field])
                for field in KEY_EVIDENCE_FIELDS
            },
        },
        "results": results,
    }


def prepare_full_text_sources(
    output_dir: Path,
    second_packets: Iterable[dict[str, Any]],
    fetcher: Callable[[str], bytes],
    parser: Callable[[bytes], str],
    force: bool = False,
    prevalidated_sources: dict[str, dict[str, Any]] | None = None,
    required_prevalidated_pmcids: set[str] | None = None,
) -> tuple[dict[str, dict[str, Any]], int]:
    """Fetch each requested PMC article once; failures become auditable records."""
    second_packets = tuple(second_packets)
    pmcids = {
        str(item.get("pmcid"))
        for packet in second_packets
        for item in packet.get("results", [])
        if is_full_text_candidate(item)
    }
    sources: dict[str, dict[str, Any]] = {
        "": {"status": "no_pmcid", "text": "", "error": ""}
    }
    full_text_dir = output_dir / "full_text"
    full_text_dir.mkdir(parents=True, exist_ok=True)
    requests = 0
    trusted = prevalidated_sources or {}
    required_trusted = {str(value) for value in (required_prevalidated_pmcids or set())}
    if not required_trusted.issubset(pmcids):
        raise ScreeningValidationError(
            "Required prevalidated PMC scope is not an exact subset of gated sources"
        )
    def attach_proof(pmcid, source, supplied=None):
        contexts = [item for packet in second_packets for item in packet.get("results", [])
                    if is_full_text_candidate(item) and str(item.get("pmcid") or "") == pmcid]
        identities = {(str(item.get("pmid") or ""), str(item.get("title") or "")) for item in contexts}
        if len(identities) != 1:
            raise ScreeningValidationError("Official source has ambiguous expected PMID/title identity")
        pmid, title = next(iter(identities))
        supplied = supplied or {}
        proof = supplied.get("pdf_only_proof")
        if proof is not None:
            try:
                pdf_only_source_policy.validate(proof, pmcid=pmcid, pmid=pmid, title=title)
            except ValueError as exc:
                raise ScreeningValidationError(str(exc)) from exc
        else:
            for key, source_format in (("official_source_xml", "xml"), ("official_source_html", "html")):
                if supplied.get(key) is not None:
                    proof = pdf_only_source_policy.prove(supplied[key], source_format,
                        pmcid=pmcid, pmid=pmid, title=title)
                    if proof is not None: break
        if proof is not None:
            source["pdf_only_proof"] = proof
            save_json(full_text_dir / f"{pmcid}.pdf_only_proof.json", proof)
        return source
    for pmcid in sorted(pmcids):
        text_path = full_text_dir / f"{pmcid}.txt"
        if pmcid in required_trusted and pmcid not in trusted:
            raise ScreeningValidationError(
                f"Sealed PMC repair source is required before generic retrieval: {pmcid}"
            )
        try:
            prevalidated = trusted.get(pmcid)
            if prevalidated is not None:
                text = str(prevalidated.get("text") or "").rstrip("\n")
                if len(text) < 2000:
                    raise ScreeningValidationError(
                        f"Prevalidated PMC source is not substantive: {pmcid}"
                    )
                required_provenance = (
                    "source_format",
                    "source_route",
                    "raw_sha256",
                    "validation_digest",
                    "receipt_ledger_sha256",
                )
                if any(
                    not one_line(prevalidated.get(field) or "")
                    for field in required_provenance
                ):
                    raise ScreeningValidationError(
                        f"Prevalidated PMC source provenance is incomplete: {pmcid}"
                    )
                source_format = one_line(prevalidated["source_format"])
                source_route = one_line(prevalidated["source_route"])
                allowed_route_formats = {
                    "efetch": "jats_xml",
                    "oai": "jats_xml",
                    "s3": "jats_xml",
                    "html": "pmc_html",
                    "pdf": "pmc_pdf",
                }
                if allowed_route_formats.get(source_route) != source_format:
                    raise ScreeningValidationError(
                        f"Prevalidated PMC source route/format is invalid: {pmcid}"
                    )
                for field in (
                    "raw_sha256",
                    "validation_digest",
                    "receipt_ledger_sha256",
                ):
                    if not re.fullmatch(
                        r"[0-9a-f]{64}", one_line(prevalidated[field])
                    ):
                        raise ScreeningValidationError(
                            f"Prevalidated PMC source {field} is invalid: {pmcid}"
                        )
                status = "full_text"
                sources[pmcid] = {
                    "status": status,
                    "text": text,
                    "error": "",
                    "prevalidated": True,
                    **{
                        field: one_line(prevalidated[field])
                        for field in required_provenance
                    },
                }
                attach_proof(pmcid, sources[pmcid], prevalidated)
                print(
                    f"PMC source {pmcid}: {status} "
                    f"({len(text):,} characters; prevalidated official receipt)",
                    flush=True,
                )
                continue
            if text_path.exists() and not force:
                text = text_path.read_text(encoding="utf-8").rstrip("\n")
            else:
                proof_path = full_text_dir / f"{pmcid}.pdf_only_proof.json"
                if proof_path.is_file() and not force:
                    source = {"status": "full_text", "text": "", "error": "",
                              "source_format": "pmc_pdf_only_stub", "source_route": "pdf_only_stub"}
                    sources[pmcid] = attach_proof(pmcid, source, {"pdf_only_proof": load_json(proof_path, {})})
                    continue
                requests += 1
                raw = fetcher(pmcid)
                source = {"status": "full_text", "text": "", "error": "",
                          "source_format": "pmc_pdf_only_stub", "source_route": "pdf_only_stub"}
                attach_proof(pmcid, source, {"official_source_xml": raw})
                if source.get("pdf_only_proof"):
                    sources[pmcid] = source
                    continue
                text = parser(raw).rstrip("\n")
                if len(text) >= 2000:
                    text_path.write_text(text + "\n", encoding="utf-8")
            status = "full_text" if len(text) >= 2000 else "partial_record"
            sources[pmcid] = {
                "status": status,
                "text": text,
                "error": "",
                "prevalidated": False,
            }
        except ScreeningValidationError:
            raise
        except Exception as exc:  # network/XML errors must not destroy the monthly run
            sources[pmcid] = {
                "status": "fetch_failed",
                "text": "",
                "error": f"{type(exc).__name__}: {one_line(exc)}"[:500],
            }
        print(
            f"PMC source {pmcid}: {sources[pmcid]['status']} "
            f"({len(sources[pmcid]['text']):,} characters)",
            flush=True,
        )
    source_manifest = full_text_source_manifest(sources, pmcids)
    save_json(
        output_dir / "pmc_source_status.json",
        {
            "schema_version": 1,
            "created_at": utc_now(),
            "ncbi_requests": requests,
            "source_manifest": source_manifest,
            "source_manifest_digest": stable_json_digest(source_manifest),
            "sources": {
                key: {field: value for field, value in source.items() if field != "text"}
                for key, source in sources.items()
                if key
            },
        },
    )
    return sources, requests


def _comparison_view(item: dict[str, Any] | None) -> dict[str, Any] | None:
    if item is None:
        return None
    extraction = item.get("extraction") or {}
    jbi = item.get("jbi") or {}
    view = {
        "final_status": item.get("final_status"),
        "full_text_status": item.get("full_text_status"),
        "screen_layer": item.get("screen_layer"),
        "pmc_source_status": item.get("pmc_source_status"),
        "missing_key_fields": item.get("missing_key_fields") or [],
        "invalid_key_fields": item.get("invalid_key_fields") or [],
        "subtype_review_reasons": item.get("subtype_review_reasons") or [],
        "exclusion_code": item.get("exclusion_code"),
        "reason": item.get("reason"),
        "jbi_grade": jbi.get("grade"),
        "jbi_score_percent": jbi.get("score_percent"),
        "jbi_checklist_type": jbi.get("checklist_type"),
        "jbi_answers": jbi.get("answers") or {},
        "extraction_evidence": extraction.get("evidence") or {},
        "ethnicity": extraction.get("ethnicity"),
        "ethnicity_basis": extraction.get("ethnicity_basis"),
    }
    view.update({field: extraction.get(field) for field in EXTRACTION_FIELDS})
    return view


def compare_tracks(
    chatgpt_packet: dict[str, Any],
    deepseek_packet: dict[str, Any],
) -> dict[str, Any]:
    chatgpt = {item["context_id"]: item for item in chatgpt_packet.get("results", [])}
    deepseek = {item["context_id"]: item for item in deepseek_packet.get("results", [])}
    records = []
    for cid in sorted(set(chatgpt) | set(deepseek)):
        gpt_view = _comparison_view(chatgpt.get(cid))
        deepseek_view = _comparison_view(deepseek.get(cid))
        fields = sorted(
            key
            for key in set(gpt_view or {}) | set(deepseek_view or {})
            if (gpt_view or {}).get(key) != (deepseek_view or {}).get(key)
        )
        if not fields:
            continue
        source = chatgpt.get(cid) or deepseek.get(cid) or {}
        records.append(
            {
                "context_id": cid,
                "pmid": source.get("pmid") or cid.split("|", 1)[0],
                "exposure": source.get("exposure"),
                "cancer": source.get("cancer"),
                "different_fields": fields,
                "chatgpt": gpt_view,
                "deepseek": deepseek_view,
                "canonical_resolution": "chatgpt",
            }
        )
    return {
        "schema_version": 1,
        "created_at": utc_now(),
        "canonical_track": "chatgpt",
        "compared_contexts": len(set(chatgpt) | set(deepseek)),
        "track_final_status_counts": {
            "chatgpt": dict(
                Counter(item.get("final_status") or "MISSING" for item in chatgpt.values())
            ),
            "deepseek": dict(
                Counter(item.get("final_status") or "MISSING" for item in deepseek.values())
            ),
        },
        "discrepancy_count": len(records),
        "records": records,
    }


def pending_validation_comparison(chatgpt_packet: dict[str, Any]) -> dict[str, Any]:
    """Record that comparison is deferred, rather than calling absence agreement."""
    chatgpt = {
        item["context_id"]: item for item in chatgpt_packet.get("results", [])
    }
    return {
        "schema_version": 1,
        "created_at": utc_now(),
        "canonical_track": "chatgpt",
        "validation_track": "deepseek",
        "validation_status": DEEPSEEK_VALIDATION_STATUS,
        "validation_reason": DEEPSEEK_VALIDATION_REASON,
        "compared_contexts": 0,
        "pending_contexts": len(chatgpt),
        "track_final_status_counts": {
            "chatgpt": dict(
                Counter(
                    item.get("final_status") or "MISSING"
                    for item in chatgpt.values()
                )
            ),
            "deepseek": {},
        },
        "discrepancy_count": 0,
        "records": [],
    }


def write_discrepancies(
    output_dir: Path,
    report_dir: Path,
    chatgpt_packet: dict[str, Any],
    deepseek_packet: dict[str, Any] | None,
) -> dict[str, Any]:
    packet = (
        compare_tracks(chatgpt_packet, deepseek_packet)
        if deepseek_packet is not None
        else pending_validation_comparison(chatgpt_packet)
    )
    save_json(output_dir / "discrepancies.json", packet)
    report_dir.mkdir(parents=True, exist_ok=True)
    if deepseek_packet is None:
        lines = [
            "MetaHeart DeepSeek validation status",
            "===================================",
            "Canonical web/cache result: ChatGPT",
            f"Validation status: {packet['validation_status']}",
            f"Pending ChatGPT contexts: {packet['pending_contexts']}",
            f"Reason: {packet['validation_reason']}",
            "No ChatGPT–DeepSeek comparison was performed and no agreement is implied.",
        ]
        (report_dir / "modelDiscrepancies.txt").write_text(
            "\n".join(lines).rstrip() + "\n", encoding="utf-8"
        )
        return packet

    lines = [
        "MetaHeart ChatGPT–DeepSeek screening discrepancies",
        "=================================================",
        f"Compared contexts: {packet['compared_contexts']}",
        f"Contexts with discrepancies: {packet['discrepancy_count']}",
        "ChatGPT final-status counts: "
        + json.dumps(packet["track_final_status_counts"]["chatgpt"], sort_keys=True),
        "DeepSeek final-status counts: "
        + json.dumps(packet["track_final_status_counts"]["deepseek"], sort_keys=True),
        "Canonical web/cache result: ChatGPT",
        "",
    ]
    if not packet["records"]:
        lines.append("No discrepancies were detected.")
    for record in packet["records"]:
        lines.extend(
            [
                f"PMID {record['pmid']} | {record['exposure']} | {record['cancer']}",
                f"Different fields: {', '.join(record['different_fields'])}",
                "ChatGPT: " + json.dumps(record["chatgpt"], ensure_ascii=False, sort_keys=True),
                "DeepSeek: " + json.dumps(record["deepseek"], ensure_ascii=False, sort_keys=True),
                "Resolution: ChatGPT is canonical for the web platform and saved caches.",
                "",
            ]
        )
    (report_dir / "modelDiscrepancies.txt").write_text(
        "\n".join(lines).rstrip() + "\n", encoding="utf-8"
    )
    return packet


def write_canonical_exclusions(output_dir: Path, final_packet: dict[str, Any]) -> dict[str, Any]:
    records = [
        {
            "context_id": item["context_id"],
            "pmid": str(item.get("pmid") or item["context_id"].split("|", 1)[0]),
            "pmcid": item.get("pmcid") or "",
            "exposure": item.get("exposure"),
            "cancer": item.get("cancer"),
            "published_date": item.get("published_date") or "Unknown",
            "screen_layer": item.get("screen_layer"),
            "exclusion_code": item.get("exclusion_code"),
            "reason": one_sentence(item.get("reason")),
        }
        for item in final_packet.get("results", [])
        if item.get("final_status") == "EXCLUDE"
    ]
    packet = {
        "schema_version": 2,
        "created_at": utc_now(),
        "canonical_track": "chatgpt",
        "count": len(records),
        "records": records,
    }
    save_json(output_dir / "exclusions.json", packet)
    return packet
