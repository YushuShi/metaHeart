"""Convert eligible ratio measures to a common relative-risk scale.

OR conversion uses the baseline-risk correction described by Zhang and Yu.
HR conversion assumes proportional hazards, while IRR conversion assumes a
constant event rate over the selected risk horizon.  Both assumptions yield
the same cumulative-risk transformation once a baseline risk is supplied.
"""

from __future__ import annotations

import csv
import math
import re
from functools import lru_cache
from pathlib import Path


CARDIOVASCULAR_LIFETIME_RISK_CSV = Path(__file__).with_name(
    "common_cardiovascular_diseases_lifetime_risk.csv"
)
DEFAULT_CARDIOVASCULAR_DISEASE = "Total cardiovascular disease (CVD)"
PAD_LIFETIME_RISK = 0.20

# These labels are useful in normal searches but are not spelled out in the
# table's alias column.  The table remains the source of the disease registry
# and of every baseline risk other than the protocol-specified PAD override.
_EXTRA_DISEASE_ALIASES = {
    "Total cardiovascular disease (CVD)": (
        "cardiovascular disease",
        "cardiovascular diseases",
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
    odds statements and linear-regression beta estimates as OR, and relative
    risk ratios (RRR) as RR.
    """
    raw_label = str(effect_type or "").upper()
    normalized = re.sub(r"[^A-Z]+", " ", raw_label).strip()
    if re.search(r"\b(?:LINEAR REGRESSION (?:COEFFICIENT )?|BETA)\b", normalized):
        return "OR"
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


@lru_cache(maxsize=1)
def _load_disease_registry() -> tuple[
    tuple[dict[str, object], ...], dict[str, int]
]:
    """Load ordered disease records and a normalized alias index from CSV."""
    required_columns = {
        "condition",
        "common_aliases",
        "lifetime_risk_overall_percent",
        "lifetime_risk_men_percent",
        "lifetime_risk_women_percent",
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
        condition = str(row.get("condition") or "").strip()
        if not condition:
            raise ValueError(
                "Cardiovascular lifetime-risk CSV contains a blank condition."
            )

        condition_key = _normalize_disease_name(condition)
        if condition_key == "peripheral artery disease":
            risk = PAD_LIFETIME_RISK
            risk_basis = "protocol_pad_override"
        else:
            risk = _optional_risk_percent(
                row.get("lifetime_risk_overall_percent")
            )
            if risk is not None:
                risk_basis = "reported_overall"
            else:
                male_risk = _optional_risk_percent(
                    row.get("lifetime_risk_men_percent")
                )
                female_risk = _optional_risk_percent(
                    row.get("lifetime_risk_women_percent")
                )
                if male_risk is None or female_risk is None:
                    raise ValueError(
                        f"{condition!r} needs an overall lifetime risk or both "
                        "male and female lifetime risks."
                    )
                risk = 0.5 * male_risk + 0.5 * female_risk
                risk_basis = "equal_weight_male_female"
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
                "endpoint_type": str(row.get("endpoint_type") or "").strip(),
                "aliases": tuple(normalized_aliases),
                "baseline_risk": risk,
                "baseline_risk_percent": round(risk * 100.0, 10),
                "baseline_risk_basis": risk_basis,
                "source": str(row.get("source") or "").strip(),
            }
        )

    if not records:
        raise ValueError("Cardiovascular lifetime-risk CSV contains no diseases.")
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


def baseline_risk_for_disease(disease) -> float:
    """Return the configured combined cardiovascular lifetime incidence.

    A reported overall value takes precedence.  When it is absent, the value is
    the equally weighted mean of the male and female risks.  PAD is fixed at
    20% by protocol.  Study gender and ethnicity are descriptive metadata and
    do not change this combined baseline.
    """
    return float(resolve_disease(disease)["baseline_risk"])


def convert_ratio_to_rr(value, effect_type, baseline_risk: float) -> float:
    """Convert an RR/OR/HR/IRR estimate to cumulative relative risk."""
    try:
        estimate = float(value)
        p0 = float(baseline_risk)
    except (TypeError, ValueError) as exc:
        raise ValueError("Effect estimate and baseline risk must be numeric.") from exc
    if not math.isfinite(estimate) or estimate <= 0:
        raise ValueError("Effect estimate must be finite and greater than zero.")
    if not math.isfinite(p0) or not 0 < p0 < 1:
        raise ValueError("Baseline risk must be a probability between zero and one.")

    canonical = normalize_effect_type(effect_type)
    if canonical == "RR":
        return estimate
    if canonical == "OR":
        return estimate / (1.0 - p0 + p0 * estimate)
    if canonical in {"HR", "IRR"}:
        # Numerically stable form of [1 - (1 - p0)^estimate] / p0.
        return -math.expm1(estimate * math.log1p(-p0)) / p0
    raise ValueError(f"Unsupported ratio effect type: {effect_type!r}.")
