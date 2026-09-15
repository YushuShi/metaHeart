"""Keep eligible Fair evidence visible without making it a pooling input."""
import math


def is_eligible_fair(item):
    status = str(item.get("final_status") or item.get("full_text_status") or "").upper()
    eligibility = item.get("eligibility")
    if isinstance(eligibility, dict):
        eligibility = eligibility.get("decision")
    return (
        str((item.get("jbi") or {}).get("grade") or "").strip().lower() == "fair"
        and status in {"INCLUDE_META", "ELIGIBLE_NOT_POOLABLE", "ELIGIBLE_SUBTYPE_REVIEW"}
        and str(eligibility or "INCLUDE").upper() == "INCLUDE"
    )


def is_displayable(item):
    if str(item.get("final_status") or "").upper() == "EXCLUDE":
        return False
    return (item.get("full_text_status") or item.get("final_status")) == "INCLUDE_META" or is_eligible_fair(item)


def finite_number(value):
    try:
        number = float(str(value).replace(",", ""))
        return number if math.isfinite(number) else None
    except (TypeError, ValueError):
        return None


def mark_display_row(row):
    if str(row.get("Quality Score") or "").strip().lower() == "fair":
        row["display_only"] = True
        row["pooling_exclusion_reason"] = "Fair JBI: displayed for review; not included in pooled estimates."
    return row


def exclude_fair_from_pooling(frame):
    if frame is None or "Quality Score" not in frame:
        return frame
    fair = frame["Quality Score"].fillna("").astype(str).str.strip().str.lower().eq("fair")
    opted_in = frame["fair_quality_opted_in"].eq(True) if "fair_quality_opted_in" in frame else False
    return frame.loc[~fair | opted_in].copy()
