"""Convert eligible ratio measures to a common relative-risk scale.

OR conversion uses the baseline-risk correction described by Zhang and Yu.
HR conversion assumes proportional hazards, while IRR conversion assumes a
constant event rate over the selected risk horizon.  Both assumptions yield
the same cumulative-risk transformation once a baseline risk is supplied.
"""

from __future__ import annotations

import csv
import hashlib
import json
import math
import re
from functools import lru_cache
from pathlib import Path


CARDIOVASCULAR_LIFETIME_RISK_CSV = Path(__file__).with_name(
    "CVDcombined.csv"
)
DEFAULT_CARDIOVASCULAR_DISEASE = "Cardiovascular disease"
PAD_LIFETIME_RISK = 0.20

# CVDcombined has no overall or female estimate for aortic stenosis.  This
# population-based Cardiovascular Health Study estimate is used only to fill
# the otherwise unresolvable overall-risk gap.  Its long follow-up and near-
# complete mortality were described by the authors as approximating lifetime
# prevalence; the table's 3.2% male lifetime-incidence estimate remains the
# preferred value for explicitly male study populations.
_SUPPLEMENTAL_OVERALL_RISKS = {
    "Aortic stenosis": {
        "risk": 0.0369,
        "basis": "supplemental_overall_lifetime_prevalence",
        "source": "https://pmc.ncbi.nlm.nih.gov/articles/PMC9068234/",
    },
}

# These labels are useful in normal searches but are not spelled out in the
# table's alias column. The table remains the source of the disease registry;
# risk exceptions are limited to the protocol PAD override and documented AS
# fallback above.
_EXTRA_DISEASE_ALIASES = {
    "Cardiovascular disease": (
        "Total cardiovascular disease (CVD)",
        "overall cardiovascular disease",
        "overall cardiovascular diseases",
    ),
    "Atherosclerotic cardiovascular disease": (
        "Atherosclerotic cardiovascular disease (ASCVD)",
    ),
}

RATIO_EFFECT_TYPES = {
    "OR", "RR", "IRR", "HR", "ODDS RATIO", "RISK RATIO", "RELATIVE RISK",
    "INCIDENCE RATE RATIO", "HAZARD RATIO",
}


def normalize_effect_type(effect_type):
    """Return the canonical RR, OR, HR, or IRR label, or ``None``.

    Adjustment qualifiers do not change the underlying ratio measure.  The
    review protocol also treats percentage risk statements as RR, percentage
    odds statements as OR, and relative
    risk ratios (RRR) as RR.
    """
    raw_label = str(effect_type or "").upper()
    normalized = re.sub(r"[^A-Z]+", " ", raw_label).strip()
    if normalized in {"ARR", "AOR", "AHR", "AIRR"}:
        return normalized[1:]
    if re.search(r"\b(?:LINEAR REGRESSION (?:COEFFICIENT )?|BETA)\b", normalized):
        return None
    if "%" in raw_label or re.search(r"\b(?:PERCENT|PCT)\b", normalized):
        if re.search(r"\bODDS?\b", normalized):
            return "OR"
        if re.search(r"\bRISK\b", normalized):
            return "RR"
    if normalized == "RRR" or "RELATIVE RISK RATIO" in normalized:
        return "RR"
    aliases = (
        ("IRR", ("IRR", "INCIDENCE RATE RATIO")),
        ("OR", ("OR", "ODDS RATIO")),
        ("HR", ("HR", "HAZARD RATIO")),
        ("RR", ("RR", "RISK RATIO", "RELATIVE RISK")),
    )
    for canonical, labels in aliases:
        if any(re.search(rf"(?:^|\s){re.escape(label)}(?:\s|$)", normalized) for label in labels):
            return canonical
    return None


def is_eligible_effect_type(effect_type):
    """Return whether a ratio estimate can be converted to the RR scale."""
    return normalize_effect_type(effect_type) is not None


def baseline_risk_from_percent(percent) -> float:
    """Convert a lifetime-risk percentage to a validated probability."""
    try:
        probability = float(percent) / 100.0
    except (TypeError, ValueError) as exc:
        raise ValueError("A numeric lifetime-risk percentage is required.") from exc
    if not math.isfinite(probability) or not 0 < probability < 1:
        raise ValueError("Lifetime-risk percentage must be between 0 and 100.")
    return probability


def _normalize_disease_name(disease) -> str:
    """Normalize a disease label without using unsafe fuzzy matching."""
    normalized = re.sub(
        r"[^a-z0-9]+", " ", str(disease or "").casefold()
    ).strip()
    normalized = re.sub(
        r"^(?:lifetime risk of|incidence of|risk of|incident)\s+",
        "",
        normalized,
    )
    normalized = re.sub(
        r"\s+(?:lifetime risk|incidence rate|incidence)$",
        "",
        normalized,
    )
    return re.sub(r"\s+", " ", normalized).strip()


def _optional_risk_percent(value) -> float | None:
    text = str(value or "").strip()
    return baseline_risk_from_percent(text) if text else None


def normalize_study_gender(gender) -> str:
    """Normalize study-population gender for baseline-risk selection."""
    normalized = re.sub(
        r"[^a-z]+", " ", str(gender or "").casefold()
    ).strip()
    if normalized in {"male", "males", "man", "men", "male only", "men only"}:
        return "male"
    if normalized in {
        "female", "females", "woman", "women", "female only", "women only",
    }:
        return "female"
    if normalized in {
        "mixed", "both", "both sexes", "both genders", "men and women",
        "male and female", "males and females",
    }:
        return "mixed"
    return "NA"


def _select_baseline_risk(
    condition: str,
    *,
    overall: float | None,
    male: float | None,
    female: float | None,
    gender: str,
) -> tuple[float, str]:
    """Apply the protocol's sex-specific, overall, then 50:50 hierarchy."""
    if _normalize_disease_name(condition) == "peripheral artery disease":
        return PAD_LIFETIME_RISK, "protocol_pad_override"

    normalized_gender = normalize_study_gender(gender)
    if normalized_gender == "male" and male is not None:
        return male, "reported_male"
    if normalized_gender == "female" and female is not None:
        return female, "reported_female"
    if overall is not None:
        return overall, "reported_overall"
    if male is not None and female is not None:
        return 0.5 * male + 0.5 * female, "equal_weight_male_female"
    raise ValueError(
        f"{condition!r} needs an overall risk or both male and female risks "
        "for this study population."
    )


@lru_cache(maxsize=1)
def _load_disease_registry() -> tuple[
    tuple[dict[str, object], ...], dict[str, int]
]:
    """Load ordered disease records and a normalized alias index from CSV."""
    required_columns = {
        "hierarchy_id",
        "hierarchy_level",
        "disease",
        "scope_type",
        "common_aliases",
        "parent_disease",
        "hierarchy_path",
        "lifetime_risk_overall_percent",
        "lifetime_risk_men_percent",
        "lifetime_risk_women_percent",
        "source_url",
    }
    with CARDIOVASCULAR_LIFETIME_RISK_CSV.open(
        newline="", encoding="utf-8-sig"
    ) as handle:
        reader = csv.DictReader(handle)
        missing_columns = required_columns - set(reader.fieldnames or ())
        if missing_columns:
            missing = ", ".join(sorted(missing_columns))
            raise ValueError(
                f"Cardiovascular lifetime-risk CSV is missing columns: {missing}."
            )
        rows = list(reader)

    records: list[dict[str, object]] = []
    alias_index: dict[str, int] = {}
    for row in rows:
        condition = str(row.get("disease") or "").strip()
        if not condition:
            raise ValueError(
                "Cardiovascular lifetime-risk CSV contains a blank condition."
            )

        overall_risk = _optional_risk_percent(
            row.get("lifetime_risk_overall_percent")
        )
        male_risk = _optional_risk_percent(row.get("lifetime_risk_men_percent"))
        female_risk = _optional_risk_percent(
            row.get("lifetime_risk_women_percent")
        )
        supplemental = _SUPPLEMENTAL_OVERALL_RISKS.get(condition)
        supplemental_source = ""
        if overall_risk is None and supplemental:
            overall_risk = float(supplemental["risk"])
            supplemental_source = str(supplemental["source"])
        risk, risk_basis = _select_baseline_risk(
            condition,
            overall=overall_risk,
            male=male_risk,
            female=female_risk,
            gender="mixed",
        )
        if supplemental and risk_basis == "reported_overall":
            risk_basis = str(supplemental["basis"])
        risk = round(float(risk), 12)

        aliases = {condition}
        parenthetical = re.search(r"\(([^()]+)\)\s*$", condition)
        if parenthetical:
            aliases.add(condition[:parenthetical.start()].strip())
            aliases.add(parenthetical.group(1).strip())
        aliases.update(
            alias.strip()
            for alias in str(row.get("common_aliases") or "").split(";")
            if alias.strip()
        )
        aliases.update(_EXTRA_DISEASE_ALIASES.get(condition, ()))

        record_index = len(records)
        normalized_aliases = []
        seen_alias_keys = set()
        for alias in sorted(aliases, key=str.casefold):
            alias_key = _normalize_disease_name(alias)
            if not alias_key or alias_key in seen_alias_keys:
                continue
            seen_alias_keys.add(alias_key)
            existing_index = alias_index.get(alias_key)
            if existing_index is not None and existing_index != record_index:
                existing = records[existing_index]
            else:
                existing = None
            if existing is not None and existing["canonical_name"] != condition:
                raise ValueError(
                    f"Cardiovascular disease alias {alias!r} maps to both "
                    f"{existing['canonical_name']!r} and {condition!r}."
                )
            alias_index[alias_key] = record_index
            normalized_aliases.append(alias)

        records.append(
            {
                "canonical_name": condition,
                "endpoint_type": str(row.get("scope_type") or "").strip(),
                "aliases": tuple(normalized_aliases),
                "hierarchy_id": str(row.get("hierarchy_id") or "").strip(),
                "hierarchy_level": int(str(row.get("hierarchy_level") or "0")),
                "parent_disease": str(row.get("parent_disease") or "").strip() or None,
                "hierarchy_path": str(row.get("hierarchy_path") or "").strip(),
                "baseline_risk": risk,
                "baseline_risk_percent": round(risk * 100.0, 10),
                "baseline_risk_basis": risk_basis,
                "reported_overall_risk": _optional_risk_percent(
                    row.get("lifetime_risk_overall_percent")
                ),
                "reported_male_risk": male_risk,
                "reported_female_risk": female_risk,
                "effective_overall_risk": overall_risk,
                "supplemental_risk_source": supplemental_source,
                "source": str(row.get("source_url") or "").strip(),
                "source_urls": tuple(
                    source.strip()
                    for source in str(row.get("source_url") or "").split(";")
                    if source.strip()
                ),
                "reported_range_or_subgroup": str(
                    row.get("reported_range_or_subgroup") or ""
                ).strip(),
                "index_age_years": str(row.get("index_age_years") or "").strip(),
                "risk_horizon": str(row.get("risk_horizon") or "").strip(),
                "estimate_type": str(row.get("estimate_type") or "").strip(),
                "population_context": str(row.get("population_context") or "").strip(),
                "definition_notes": str(row.get("definition_notes") or "").strip(),
                "alternative_lifetime_risk_context": str(
                    row.get("alternative_lifetime_risk_context") or ""
                ).strip(),
            }
        )

    if not records:
        raise ValueError("Cardiovascular lifetime-risk CSV contains no diseases.")

    names = {str(record["canonical_name"]) for record in records}
    by_name = {str(record["canonical_name"]): record for record in records}
    for record in records:
        parent = record.get("parent_disease")
        if parent and parent not in names:
            raise ValueError(
                f"Cardiovascular disease parent {parent!r} is not a registered scope."
            )
        child = str(record["canonical_name"])
        visiting = {child}
        while parent:
            parent = str(parent)
            if parent in visiting:
                raise ValueError(
                    f"Cycle in cardiovascular disease hierarchy at {parent!r}."
                )
            visiting.add(parent)
            parent = by_name[parent].get("parent_disease")
    return tuple(records), alias_index


def load_disease_registry() -> tuple[dict[str, object], ...]:
    """Return ordered cardiovascular disease records derived from the CSV."""
    records, _alias_index = _load_disease_registry()
    return tuple(dict(record) for record in records)


def resolve_disease(disease) -> dict[str, object]:
    """Resolve a canonical disease name or explicit alias to its registry row."""
    key = _normalize_disease_name(disease)
    records, alias_index = _load_disease_registry()
    record_index = alias_index.get(key)
    if record_index is not None:
        return dict(records[record_index])
    supported = [str(record["canonical_name"]) for record in records]
    raise ValueError(
        f"Unsupported cardiovascular disease {disease!r}. Supported diseases: "
        + ", ".join(supported)
        + "."
    )


def disease_ancestors(disease) -> tuple[str, ...]:
    """Return explicit transitive parent scopes, nearest parent first."""
    records, _alias_index = _load_disease_registry()
    by_name = {str(record["canonical_name"]): record for record in records}
    canonical = str(resolve_disease(disease)["canonical_name"])
    ancestors: list[str] = []
    visiting = {canonical}
    parent = by_name[canonical].get("parent_disease")
    while parent:
        parent = str(parent)
        if parent in visiting:
            raise ValueError(f"Cycle in cardiovascular disease hierarchy at {parent!r}.")
        visiting.add(parent)
        ancestors.append(parent)
        parent = by_name[parent].get("parent_disease")
    return tuple(ancestors)


def disease_descendants(disease) -> tuple[str, ...]:
    """Return all registered descendants once, in registry order."""
    canonical = str(resolve_disease(disease)["canonical_name"])
    return tuple(
        str(record["canonical_name"])
        for record in load_disease_registry()
        if canonical in disease_ancestors(record["canonical_name"])
    )


def disease_hierarchy_digest() -> str:
    """Return a stable digest for cache materialization provenance."""
    payload = [
        {
            "disease": record["canonical_name"],
            "parent": record.get("parent_disease"),
            "level": record.get("hierarchy_level"),
            "path": record.get("hierarchy_path"),
        }
        for record in load_disease_registry()
    ]
    material = json.dumps(
        payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")
    )
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def baseline_risk_details(disease, gender=None) -> dict[str, object]:
    """Return the risk and provenance selected for a study population."""
    record = resolve_disease(disease)
    normalized_gender = normalize_study_gender(gender)
    risk, basis = _select_baseline_risk(
        str(record["canonical_name"]),
        overall=record.get("effective_overall_risk"),
        male=record.get("reported_male_risk"),
        female=record.get("reported_female_risk"),
        gender=normalized_gender,
    )
    if (
        basis == "reported_overall"
        and record.get("supplemental_risk_source")
    ):
        basis = "supplemental_overall_lifetime_prevalence"
    return {
        "risk": round(float(risk), 12),
        "risk_percent": round(float(risk) * 100.0, 10),
        "basis": basis,
        "gender": normalized_gender,
        "canonical_name": record["canonical_name"],
        "source": (
            "MetaHeart protocol: PAD lifetime risk fixed at 20%"
            if basis == "protocol_pad_override"
            else (
                record.get("supplemental_risk_source")
                if basis == "supplemental_overall_lifetime_prevalence"
                else record.get("source")
            ) or ""
        ),
    }


def baseline_risk_for_disease(disease, gender=None) -> float:
    """Return the protocol risk selected for the study's reported gender.

    A matching sex-specific value is preferred. If it is missing, the reported
    overall value is used. For mixed/unknown populations without an overall
    value, male and female estimates receive equal weight. PAD remains fixed at
    20% for every population under the governing protocol.
    """
    return float(baseline_risk_details(disease, gender)["risk"])


def uses_rare_event_approximation(disease) -> bool:
    """Aortic stenosis uses the requested HR = RR = OR approximation."""
    return resolve_disease(disease)['canonical_name'] == 'Aortic stenosis'


def convert_ratio_to_rr(value, effect_type, baseline_risk: float | None,
                        *, rare_event_approximation=False) -> float:
    """Convert to RR, optionally retaining HR/OR under rare-event equivalence.

    The aortic-stenosis approximation does not require a baseline probability.
    IRRs retain their existing interval-risk transformation.
    """
    try:
        estimate = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("Effect estimate must be numeric.") from exc
    if not math.isfinite(estimate) or estimate <= 0:
        raise ValueError("Effect estimate must be finite and greater than zero.")

    canonical = normalize_effect_type(effect_type)
    if rare_event_approximation and canonical in {'RR', 'OR', 'HR'}:
        return estimate
    try:
        p0 = float(baseline_risk)
    except (TypeError, ValueError) as exc:
        raise ValueError("Baseline risk must be numeric.") from exc
    if not math.isfinite(p0) or not 0 < p0 < 1:
        raise ValueError("Baseline risk must be a probability between zero and one.")

    if canonical == "RR":
        return estimate
    if canonical == "OR":
        return estimate / (1.0 - p0 + p0 * estimate)
    if canonical in {"HR", "IRR"}:
        # Numerically stable form of [1 - (1 - p0)^estimate] / p0.
        return -math.expm1(estimate * math.log1p(-p0)) / p0
    raise ValueError(f"Unsupported ratio effect type: {effect_type!r}.")
