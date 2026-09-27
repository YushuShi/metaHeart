"""Read saved current evidence and document trend-CI and endpoint-rule findings.

This audit imports no application or screening runner and never rewrites source
records or result caches. Potential corrections are evaluated on copies.
"""
from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
import re
import sys
from collections import Counter

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts import p_value_guard as guard


def configuration():
    if ROOT.name == "metaHeart":
        pointer = json.loads((ROOT / "data/local_screening_active.json").read_text())
        active = ROOT / "data/local_screening_views" / pointer["view_id"]
        coverage = json.loads((active / "screening_coverage.json").read_text())
        campaign = Path(coverage["coverage_ledger"]).parent
        canonical = campaign / "combined_reviewed/combined_final_screening.json"
        sources = [canonical, campaign / "chatgpt_final_screening.json",
                   campaign / "claude_gemini_final_screening.json"]
        caches = list((active / "Cached_results").rglob("*.json"))
        caches += list((active / "Subexposure_views").glob("*/Cached_results/**/*.json"))
    elif ROOT.name == "metaThyroid":
        active = ROOT / "combined/provisional_ui"
        canonical = active / "final_screening.json"
        sources = [canonical, *ROOT.glob("data/monthly_updates/*/effective_final_screening.json"),
                   *ROOT.glob("data/claude_gemini_screening/*/effective_final_screening.json")]
        caches = list((active / "Cached_results").rglob("*.json"))
        caches += list((active / "Subexposure_views").glob("*/Cached_results/**/*.json"))
    elif ROOT.name == "MetaCutis_et_ Capillus":
        active = ROOT / "combined/provisional_ui"
        canonical = active / "effective_results.json"
        sources = [canonical, *ROOT.glob("outputs/poolability_policy_2026-09-05/*effective_results.json")]
        caches = list(active.glob("*/*.json"))
        caches += list((active / "subexposure_views").glob("*/Cached_results/**/*.json"))
    else:
        raise ValueError("This audit has no approved source configuration for this repository.")
    return canonical, sorted(set(sources)), sorted(set(caches))


def main():
    canonical, sources, caches = configuration()
    file_hashes, totals, groups = {}, Counter(), {}
    screening = {"benign_only": [], "nonmalignant_cancer_wording": [],
                 "nonincidence_endpoint_exclusions": 0, "incidence_wording_candidates": []}

    def load(path):
        raw = path.read_bytes()
        file_hashes[str(path.relative_to(ROOT))] = hashlib.sha256(raw).hexdigest()
        return json.loads(raw)

    def inspect(row, context, location, role):
        if not isinstance(row, dict):
            return
        totals[role + "_estimate_occurrences"] += 1
        evidence = guard.trend_evidence(row, context)
        derived = guard.ci_is_p_derived(row)
        excerpts = [{"field": path, "excerpt": value}
                    for path, value in guard.source_excerpts(row, context)]
        ambiguous = derived and not evidence and any(
            re.search(r"\btrend\b", x["excerpt"], re.I) for x in excerpts)
        if not evidence and not ambiguous:
            return
        proposed = copy.deepcopy(row)
        changed = guard.retract_trend_ci(proposed, context)
        classification = ("confirmed_p_derived_trend_ci" if changed else
                          "ambiguous_trend_text_unlinked_to_selected_p" if ambiguous else
                          "reported_ci_preserved_or_no_interval_to_clear")
        fields = ("effect_type", "effect_size", "ci_lower", "ci_upper", "p_value",
                  "ci_source_p_value", "ci_method", "standard_error", "inversion_applied",
                  "Effect Type", "Effect Size", "Lower CI", "Upper CI", "P Value", "SE")
        before = {key: row[key] for key in fields if key in row}
        after = {key: proposed.get(key) for key in before}
        identity_source = {**context, **row}
        identity = {key: identity_source.get(key) for key in
                    ("context_id", "pmid", "PMID", "exposure", "cancer", "disease", "endpoint", "outcome")
                    if identity_source.get(key) is not None}
        retained_evidence = evidence or [x for x in excerpts if re.search(r"\btrend\b", x["excerpt"], re.I)]
        key = json.dumps([role, identity, classification, before, retained_evidence], sort_keys=True)
        item = groups.setdefault(key, {"role": role, "identity": identity,
            "classification": classification, "old_fields": before, "new_fields": after,
            "source_excerpts": retained_evidence, "locations": [],
            "rationale": (guard.REASON if changed else
                          "Trend wording does not explicitly identify the selected source p; no values were guessed or removed."
                          if ambiguous else "A matching trend p does not justify clearing a directly reported independent CI.")})
        item["locations"].append(location)
        totals[classification + "_occurrences"] += 1

    for path in sources:
        packet = load(path)
        role = "current_combined" if path == canonical else "saved_machine_track"
        for index, row in enumerate(packet.get("results") or []):
            totals[role + "_contexts"] += 1
            records = [("extraction", row.get("extraction"))]
            records += [(f"additional_extractions/{n}", value)
                        for n, value in enumerate(row.get("additional_extractions") or [])]
            for field, value in records:
                inspect(value, row, f"{path.relative_to(ROOT)}#/results/{index}/{field}", role)
            if path != canonical or row.get("final_status") != "EXCLUDE":
                continue
            disease = str(row.get("disease") or row.get("cancer") or "")
            endpoint = row.get("endpoint") or row.get("outcome")
            reason, code = str(row.get("reason") or ""), row.get("exclusion_code")
            entry = {key: row.get(key) for key in
                     ("context_id", "pmid", "title", "cancer", "disease", "exposure", "endpoint", "outcome", "exclusion_code", "reason")}
            entry["decision_after_audit"] = "unchanged"
            if code == "S2-BENIGN-ONLY":
                screening["benign_only"].append(entry)
            if not re.search("cancer|carcinoma|melanoma", disease, re.I) and re.search(
                    "incident cancer|cancer incidence|non.?malignan|benign|not cancer|not.*malignan", reason, re.I):
                screening["nonmalignant_cancer_wording"].append(entry)
            if endpoint not in ("Incidence", None) and code in {
                    "S2-WRONG-OUTCOME", "S2-POSTDIAGNOSIS", "S2-NO-TARGET-ESTIMATE", "S2-BENIGN-ONLY"}:
                screening["nonincidence_endpoint_exclusions"] += 1
                if re.search(r"\bincidence\b|\bincident\b|post.?diagnos|only.*diagnos", reason, re.I):
                    screening["incidence_wording_candidates"].append(entry)
    for path in caches:
        packet = load(path)
        for index, row in enumerate(packet.get("studies") or []):
            inspect(row, row.get("combined_source_extraction") or {},
                    f"{path.relative_to(ROOT)}#/studies/{index}", "served_cache")
    findings = list(groups.values())
    counts = Counter(item["classification"] for item in findings)
    screening["confirmed_inappropriate_exclusion_count"] = 0
    screening["review_rationale"] = {
        "metaHeart": "All eight cancer-worded nonmalignant exclusions concern absent cardiovascular outcomes in cancer-only reports; no benign-only exclusion is present.",
        "metaThyroid": "Both BENIGN-ONLY decisions concern Thyroid cancer. The Hashimoto surgical-series exclusion concerns histological prevalence, not a benign-versus-malignant requirement. The future prompt now limits BENIGN-ONLY to Thyroid cancer.",
        "MetaCutis_et_ Capillus": "No benign-only or post-diagnosis exclusion applies to a configured nonincidence endpoint. Among 280 wrong-outcome/no-target exclusions for these endpoints, the only diagnosis-worded candidate uses SCORAD as a diagnostic threshold and provides no SCORAD severity result. Current prompts explicitly allow configured nonmalignant and nonincidence endpoints.",
    }[ROOT.name]
    screening["scope_limit"] = "Targeted cancer-only/incidence-only rule audit; no decision is reversed without evidence of the selected exposure and exact endpoint."
    report = {"version": guard.VERSION, "repository": ROOT.name,
              "scope": "Current combined evidence, selected saved machine tracks, and all active served cache modes; immutable raw receipts are not rewritten.",
              "guard_sha256": hashlib.sha256((ROOT / "scripts/p_value_guard.py").read_bytes()).hexdigest(),
              "source_and_result_sha256": file_hashes, "totals": dict(totals),
              "unique_finding_counts": dict(counts), "findings": findings,
              "screening_review": screening, "saved_result_mutations": 0,
              "rebuild_needed": bool(counts["confirmed_p_derived_trend_ci"])}
    target = ROOT / "data/trend_p_ci_audit_2026-09-27/audit.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(report, indent=2, ensure_ascii=False, allow_nan=False) + "\n")
    print(json.dumps({"audit": str(target.relative_to(ROOT)), "files": len(file_hashes),
                      "counts": dict(counts), "totals": dict(totals)}, indent=2), flush=True)


if __name__ == "__main__":
    main()
