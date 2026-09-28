"""The human p-value decision is exact, reproducible, and population preserving.

These tests read immutable source records and operate only on in-memory copies.
They neither import the application nor rebuild or write release artifacts.
"""
import copy
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts import pmid14717057_adjudication as adjudication
from scripts import reconciled_screening_apply as reconciliation
from scripts import relaxed_poolability
from scripts import subexposure_views
from scripts.p_value_guard import retract_trend_ci, trend_evidence

AA = "Arachidonic acid"
DGLA = "Dihomo-gamma-linolenic acid"
CHD = "Coronary heart disease"
CVD = "Cardiovascular disease"


def _source_results(path):
    """Stream the saved results array without retaining the 178 MB packet."""
    decoder = json.JSONDecoder()
    with path.open(encoding="utf-8") as handle:
        buffer = ""
        while '"results"' not in buffer:
            chunk = handle.read(65536)
            assert chunk, "The canonical source packet has no results array"
            buffer += chunk
        buffer = buffer.split('"results"', 1)[1].split("[", 1)[1]
        while True:
            buffer = buffer.lstrip(" \r\n\t,")
            if buffer.startswith("]"):
                return
            try:
                record, end = decoder.raw_decode(buffer)
            except json.JSONDecodeError:
                chunk = handle.read(65536)
                assert chunk, "The canonical source results array is incomplete"
                buffer += chunk
                continue
            buffer = buffer[end:]
            yield record


@pytest.fixture(scope="module")
def sources():
    pointer = json.loads((ROOT / "data/local_screening_active.json").read_text())
    coverage_path = ROOT / "data/local_screening_views" / pointer["view_id"] / "screening_coverage.json"
    coverage = json.loads(coverage_path.read_text())
    # Historical receipts record an absolute path. Rebase its repository-owned
    # outputs suffix so the fixture works in any checkout, including CI.
    parts = Path(coverage["coverage_ledger"]).parts
    ledger = ROOT.joinpath(*parts[parts.index("outputs"):])
    packet = ledger.parent / "combined_reviewed/combined_final_screening.json"
    wanted = {item["context_id"]: item for item in adjudication.DECISION["selected_sources"]}
    found = {}
    for record in _source_results(packet):
        if record.get("context_id") in wanted:
            expected = wanted[record["context_id"]]
            assert adjudication.digest(record) == expected["record_sha256"]
            assert adjudication.digest(record["extraction"]) == expected["extraction_sha256"]
            found[record["exposure"]] = record
            if len(found) == len(wanted):
                break
    assert set(found) == {AA, DGLA}
    return found


@pytest.fixture
def selection_backend(monkeypatch):
    # The real selection path needs only this pure backend export. Supplying
    # its original function avoids importing plotting/numerical backends and
    # ensures these tests cannot invoke analysis or write generated results.
    from effect_measure import is_eligible_effect_type
    monkeypatch.setitem(sys.modules, "meta_analysis", SimpleNamespace(
        is_eligible_effect_type=is_eligible_effect_type))


def _row(record, displayed_disease=CHD):
    """Materialized fields needed by the real row overlay and selection policy."""
    extraction = record["extraction"]
    held = record["final_status"] != "INCLUDE_META"
    row = {
        "context_id": record["context_id"], "PMID": record["pmid"],
        "Direct Exposure": record["exposure"], "Displayed Exposure": record["exposure"],
        "Direct Disease": CHD, "Displayed Disease": displayed_disease,
        "Effect ID": "test:" + record["context_id"],
        "Effect Type": extraction["effect_type"], "Effect Size": extraction["effect_size"],
        "Lower CI": extraction["ci_lower"], "Upper CI": extraction["ci_upper"],
        "P Value": extraction["p_value"], "SE": extraction.get("standard_error"),
        "Sample Size": extraction["total_n"], "Cases": extraction["cases"],
        "Gender": extraction["gender"], "Quality Score": record["jbi"]["grade"],
        "Primary Estimate": not held, "final_status": record["final_status"],
        "display_only": held, "subexposure_pooling_selected": not held,
        "pool_in_disease_parent_meta_analysis": displayed_disease == CHD,
        "pool_in_exposure_parent_meta_analysis": True,
        "pool_in_parent_meta_analysis": displayed_disease == CHD,
        "combined_source_extraction": copy.deepcopy(extraction),
        "reconciliation_receipt": copy.deepcopy(record["reconciliation_receipt"]),
        "extraction_supporting_text": {
            "effect_size": extraction["evidence"]["effect_size"]["excerpt"],
            "confidence_interval": "",
        },
    }
    if held:
        row.update(scientific_pooling_eligible=False, policy_poolable=False,
                   manual_poolable=False, manual_pooling_eligible=False)
    return row


@pytest.mark.parametrize("exposure,effect,p_value,pair_id,lower,upper,se", [
    (AA, .59, .016, "aa-ce", .38407012022661824, .9063449137740933, .2190333085769343),
    (AA, .65, .024, "aa-pl", .44715474789463916, .9448630524203929, .1908543417018685),
    (DGLA, 1.31, .05, "dgla-ce", 1., 1.7161, .13777147914094334),
    (DGLA, 1.44, .017, "dgla-pl", 1.0673706105888965, 1.9427179083148451, .1527807985528164),
])
def test_four_exact_paired_intervals_and_source_wording(sources, exposure, effect, p_value,
                                                      pair_id, lower, upper, se):
    record = sources[exposure]
    extraction = copy.deepcopy(record["extraction"])
    extraction.update(effect_size=effect, p_value=p_value, ci_lower=None, ci_upper=None)
    evidence = copy.deepcopy(extraction["evidence"])
    reported = extraction["p_value_reported_as"]
    assert adjudication.apply_extraction(extraction, record)
    relaxed_poolability.complete(extraction, direction=False)
    assert (extraction["ci_lower"], extraction["ci_upper"], extraction["standard_error"]) == pytest.approx((lower, upper, se), rel=1e-12)
    assert extraction["ci_imputed"] is True
    assert extraction["ci_source_p_value"] == p_value
    assert adjudication.adjudicated_contrast_p(extraction, record)["pair_id"] == pair_id
    assert extraction["evidence"] == evidence
    assert extraction["p_value_reported_as"] == reported
    assert extraction["evidence"]["effect_size"]["excerpt"] == adjudication.DECISION["original_effect_excerpt"]
    first = copy.deepcopy(extraction)
    assert adjudication.apply_extraction(extraction, record)
    relaxed_poolability.complete(extraction, direction=False)
    assert extraction == first


@pytest.mark.parametrize("where,field,value", [
    ("context", "pmid", "999"), ("context", "cancer", "Stroke"),
    ("context", "exposure", "Linoleic acid"),
    ("extraction", "effect_size", 1.32), ("extraction", "p_value", .017),
    ("extraction", "effect_type", "HR"), ("extraction", "total_n", 3592),
    ("extraction", "needs_inversion", True),
    ("evidence", "excerpt", "Changed source text"),
])
def test_unmatched_estimate_or_source_does_not_acquire_override(sources, where, field, value):
    context = copy.deepcopy(sources[DGLA])
    extraction = copy.deepcopy(context["extraction"])
    extraction["p_value"] = .05
    target = context if where == "context" else extraction["evidence"]["effect_size"] if where == "evidence" else extraction
    target[field] = value
    before = copy.deepcopy(extraction)
    assert not adjudication.apply_extraction(extraction, context)
    assert extraction == before
    assert adjudication.RECEIPT_FIELD not in extraction


@pytest.mark.parametrize("field,value", [
    ("pmid", "999"), ("cancer", "Stroke"), ("effect_size", 1.44),
    ("p_value", .017), ("total_n", 3592), ("needs_inversion", True),
    ("source_excerpt", "Changed source text"), ("decision_sha256", "0" * 64),
    ("pair_id", "dgla-pl"),
])
def test_tampered_receipt_or_current_identity_is_rejected(sources, field, value):
    extraction = copy.deepcopy(sources[DGLA]["extraction"])
    assert adjudication.apply_extraction(extraction, sources[DGLA])
    if field == "source_excerpt":
        extraction["evidence"]["effect_size"]["excerpt"] = value
    elif field in {"decision_sha256", "pair_id"}:
        extraction[adjudication.RECEIPT_FIELD][field] = value
    else:
        extraction[field] = value
    assert adjudication.adjudicated_contrast_p(extraction) is None


def test_original_trend_evidence_and_global_guard_still_apply(sources):
    extraction = copy.deepcopy(sources[DGLA]["extraction"])
    extraction.update(p_value=.05, p_value_is_exact=True, wald_inputs_same_estimate=True)
    assert trend_evidence(extraction)
    relaxed_poolability.complete(extraction, direction=False)
    assert extraction["ci_lower"] is None and extraction["ci_upper"] is None
    assert adjudication.apply_extraction(extraction, sources[DGLA])
    relaxed_poolability.complete(extraction, direction=False)
    assert trend_evidence(extraction), "The quoted publisher wording must remain identifiable"
    assert not retract_trend_ci(extraction)
    assert extraction["ci_lower"] == pytest.approx(1.)
    other = {"effect_type": "RR", "effect_size": 1.5, "p_value": .03,
             "ci_lower": 1.05, "ci_upper": 2.1, "standard_error": .2,
             "ci_imputed": True, "ci_source_p_value": .03,
             "ci_method": "95% Wald CI from effect and two-sided p value on the log scale",
             "evidence": {"effect_size": {"excerpt": "RR 1.5; p for trend=.03"}}}
    relaxed_poolability.complete(other, direction=False)
    assert other["ci_lower"] is None and other["ci_upper"] is None
    assert other["standard_error"] is None
    assert other["p_value_ci_retraction"]


def test_exact_effective_record_releases_only_uncertainty_hold(sources):
    original = sources[DGLA]
    before = copy.deepcopy(original)
    assert reconciliation._held(original, original["extraction"])
    effective = adjudication.effective_record(original)
    assert original == before
    assert effective["final_status"] == "INCLUDE_META"
    assert not reconciliation._held(effective, effective["extraction"])
    assert effective["reconciliation_receipt"] == original["reconciliation_receipt"]
    assert adjudication.effective_record(effective) == effective
    assert len(list(reconciliation._extractions(effective))) == 1
    assert effective["extraction"]["effect_size"] == 1.31
    for restriction in ("requires_key_review", "manual_review_pending", "full_text_pooling_block"):
        held = copy.deepcopy(effective)
        held[restriction] = True
        assert reconciliation._held(held, held["extraction"])


@pytest.mark.parametrize("exposure", [AA, DGLA])
def test_display_mapping_replays_decision_without_adding_pl_records(sources, exposure):
    class Mapper:
        @staticmethod
        def evidence_hierarchy_projections(record):
            yield record

        @staticmethod
        def study_row(record):
            return _row(record)

    source = sources[exposure]
    before = copy.deepcopy(source)
    displayed = reconciliation.display_rows(source, Mapper)
    assert len(displayed) == 1
    selected_exposure, disease, row = displayed[0]
    assert (selected_exposure, disease) == (exposure, CHD)
    assert row["final_status"] == "INCLUDE_META"
    assert row["Primary Estimate"] is True
    assert row["Effect Size"] == source["extraction"]["effect_size"]
    assert row["Lower CI"] is not None and row["Upper CI"] is not None
    assert row["combined_source_estimate_index"] == 0
    assert row[adjudication.RECEIPT_FIELD]
    assert row["reconciliation_receipt"] == source["reconciliation_receipt"]
    assert source == before


@pytest.mark.parametrize("change", ["source", "new_hold", "effect", "pmid"])
def test_changed_source_record_is_not_released(sources, change):
    changed = copy.deepcopy(sources[DGLA])
    if change == "source":
        changed["extraction"]["evidence"]["effect_size"]["excerpt"] += " New evidence."
    elif change == "new_hold":
        changed["manual_review_pending"] = True
    elif change == "effect":
        changed["extraction"]["effect_size"] = 1.44
    else:
        changed["pmid"] = "999"
    assert adjudication.effective_record(changed) == changed
    assert reconciliation._held(changed, changed["extraction"])


def test_saved_rows_are_idempotent_and_keep_ce_only_selection(sources, selection_backend):
    original = [_row(sources[AA]), _row(sources[DGLA])]
    before = copy.deepcopy(original)
    updated = [adjudication.apply_saved_row(row) for row in original]
    assert original == before
    assert [adjudication.apply_saved_row(row) for row in updated] == updated
    assert len(updated) == 2
    assert [row["Effect Size"] for row in updated] == [.59, 1.31]
    assert [row["Sample Size"] for row in updated] == [3591, 3591]
    assert all(row["Primary Estimate"] for row in updated)
    sources_by_exposure = {row["Direct Exposure"]: [row] for row in updated}
    for parent in ("Omega-6 fatty acids", "Polyunsaturated fat (PUFA)"):
        projected = subexposure_views.projection(sources_by_exposure, parent, {AA: [parent], DGLA: [parent]}, True)
        selected = subexposure_views.selected_pooling_rows(projected)
        assert len(projected) == 2
        assert [(row["Direct Exposure"], row["Effect Size"]) for row in selected] == [(AA, .59)]
    direct = subexposure_views.projection({DGLA: [updated[1]]}, DGLA, {}, False)
    assert len(subexposure_views.selected_pooling_rows(direct)) == 1


def test_saved_row_disease_parent_gate_survives_correction_and_projection(sources, selection_backend):
    original = _row(sources[DGLA], CVD)
    updated = adjudication.apply_saved_row(original)
    assert updated["Lower CI"] == pytest.approx(1.)
    assert updated["pool_in_disease_parent_meta_analysis"] is False
    assert updated["pool_in_parent_meta_analysis"] is False
    assert not subexposure_views.pooling_candidate(updated)
    for include in (False, True):
        projected = subexposure_views.projection({DGLA: [updated]}, DGLA, {}, include)
        assert len(projected) == 1
        assert projected[0]["pool_in_disease_parent_meta_analysis"] is False
        assert subexposure_views.selected_pooling_rows(projected) == []


def test_saved_row_changed_source_and_changed_replay_are_untouched(sources):
    for already_applied in (False, True):
        row = _row(sources[DGLA])
        if already_applied:
            row = adjudication.apply_saved_row(row)
        row["combined_source_extraction"]["evidence"]["effect_size"]["excerpt"] += " Different source."
        before = copy.deepcopy(row)
        assert adjudication.apply_saved_row(row) == before
        assert row == before


@pytest.mark.parametrize("hold", ["manual_review_pending", "full_text_pooling_block", "requires_key_review"])
def test_saved_row_new_review_hold_is_not_lifted(sources, hold):
    row = _row(sources[DGLA])
    row[hold] = True
    before = copy.deepcopy(row)
    assert adjudication.apply_saved_row(row) == before
    assert not subexposure_views.pooling_candidate(row)
