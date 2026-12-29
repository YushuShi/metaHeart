"""Verify the reviewed journal replacement and historical preprint materials.

The public release has no active preprint replacement for PMID 36100703.
Run without arguments to verify the packaged checkout without Git history.
Run --refresh after installing the signed-off R3 review and sealing its cache
inventory. This updates only the new receipt, never reviewed estimates, old
manifests, archived summaries or seals.
"""
import argparse
import json
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import preprint_ui as native
from scripts.rebind_preprint_summary_code import bound, mapping_sha, replace_digest, sha

REVISION = "c43bc29af2a888b4f3cf1eb5f22025e7921c7273"
MANIFEST = native.preprint_manifest_path(ROOT)
VERIFICATION = MANIFEST.parent / "release_verification"
RECEIPT = VERIFICATION / "journal_replacement_2026-12-29.json"
ARCHIVED_MANIFEST = VERIFICATION / "active_manifest_2026-12-28.json"
ARCHIVED_RECEIPT = VERIFICATION / "live_pooling_2026-12-28.json"
ARCHIVED_RECEIPT_SHA = "c9115bf709c30ee0d73d8e60e8bc0c68da13b4816605235e5418d74e4ed93aa6"
REVIEW = "36100703|Vitamin B6|Stroke"
JOURNAL_ESTIMATE = {"Effect Type": "HR", "Effect Size": .88, "Lower CI": .76,
                    "Upper CI": 1.02, "Sample Size": 115542}
PREVIOUS = VERIFICATION / "sample_size_reader_binding_refresh.json"
PREVIOUS_SHA = "04a06909ca779ab600c65511b3d0abc37c3aec18339881a47e5bf8c7b8a163cf"
PRODUCERS = ("scripts/dual_screening.py", "scripts/relaxed_poolability.py",
             "cohort_identity.py", "meta_analysis.py", "scripts/subexposure_views.py")
LIVE_MODULES = ("scripts/measurement.py", "cohort_pooling.py", "population_selection.py",
                "pooling_inputs.py", "cvd_summary.py", "summary_projection.py",
                "effect_measure.py", "incidence_settings.py", "case_counts.py",
                "scripts/build_summary_plots.py", "preprint_ui.py",
                "scripts/provisional_chatgpt.py", "data/provisional_chatgpt.json")


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def historic(name):
    return subprocess.check_output(["git", "show", f"{REVISION}:{name}"], cwd=ROOT)


def verify_archives(previous, *, check_history=False):
    """The old PDFs retain their original seals, input digest and code version."""
    results = []
    for item in previous["summaries"]:
        folder = ROOT / item["namespace"]
        path = bound(folder, "preprint_view_seal.json", item["seal_sha256_after"])
        seal = json.loads(path.read_bytes())
        require(seal["preprint_manifest_sha256"] == previous["manifest_sha256_after"],
                "Archived manifest binding changed")
        require(mapping_sha(seal["assets"]) == item["asset_inventory_sha256"],
                "Archived asset digests changed")
        files = {str(p.relative_to(folder)) for p in folder.rglob("*") if p.is_file() and p != path}
        require(files == set(seal["assets"]), f"Archive inventory changed in {folder}")
        for name, digest in seal["assets"].items():
            bound(folder, name, digest)
        if check_history:
            require(historic(path.relative_to(ROOT)) == path.read_bytes(), "Seal differs from release")
            for name, digest in seal["producing_code"].items():
                require(sha(historic(name)) == digest, f"Archived producer mismatch for {name}")
        results.append({"namespace": item["namespace"], "assets_verified": len(files),
                        "seal_sha256": item["seal_sha256_after"],
                        "producer_inventory_sha256": mapping_sha(seal["producing_code"])})
    return results


def check_preimage(data, old, previous):
    """Recover the exact original bytes, including every reviewed effect and gate."""
    require(set(old) == set(PRODUCERS), "Unapproved producer list")
    text = data.decode()
    for name, digest in old.items():
        bindings = {c["baseline_files"][name] for c in json.loads(data)["contexts"]}
        require(len(bindings) == 1, "Conflicting producer bindings")
        text = replace_digest(text, name, bindings.pop(), digest)
    require(sha(text.encode()) == previous["manifest_sha256_after"], "Reviewed inputs changed")


def validate_retirement(archived, active):
    """Check every old projection, including both subexposure modes and endpoints."""
    contexts = archived["contexts"]
    require(len(contexts) == 4 and len({c["context_id"] for c in contexts}) == 4,
            "Unexpected archived recovery count")
    require(len(active.get("retirements", [])) == 1 and active.get("contexts") == [],
            "Expected a single reviewed retirement and no active recovery")
    item = active["retirements"][0]
    require(item["previous_manifest"] == str(ARCHIVED_MANIFEST.relative_to(ROOT))
            and item["previous_manifest_sha256"] == sha(ARCHIVED_MANIFEST.read_bytes()),
            "Incorrect prior recovery binding")
    require(item["review_context_id"] == REVIEW and item["pmid"] == "36100703"
            and item["preprint_id"] == "PPR472232"
            and item["reason"] == "reviewed_journal_article_available"
            and item["journal_estimate"] == JOURNAL_ESTIMATE, "Journal retirement changed")
    require(item["retired_context_ids"] == [c["context_id"] for c in contexts],
            "Incomplete retirement of the previous projections")
    for ctx in contexts:
        require(ctx["review_context_id"] == REVIEW and ctx["operation"] == "replace"
                and str(ctx["publication_anchor"]["pmid"]) == item["pmid"]
                and ctx["preprint_source"]["id"] == item["preprint_id"],
                "Unexpected previous journal assignment")
        native._validate_article_gate(ctx, ROOT)
    return item


def source_snapshot():
    """Verify the selected pointer, coverage and inventory before inspecting caches."""
    pointer = ROOT / "data/local_screening_active.json"
    selection = json.loads(pointer.read_bytes())
    base = Path("data/local_screening_views") / selection["view_id"]
    coverage_file = bound(ROOT, base / "screening_coverage.json", selection["coverage_sha256"])
    coverage = json.loads(coverage_file.read_bytes())
    index = bound(ROOT, base / "output_assets.json", coverage["output_assets_sha256"])
    inventory = json.loads(index.read_bytes())
    require(coverage["view_id"] == inventory["view_id"] == selection["view_id"],
            "Inconsistent source view identifiers")
    return {"view_id": selection["view_id"], "pointer_sha256": sha(pointer.read_bytes()),
            "coverage_sha256": selection["coverage_sha256"],
            "output_assets_sha256": coverage["output_assets_sha256"]}, inventory["assets"]


def journal_row(rows):
    matches = [r for r in rows if r.get("context_id") == REVIEW]
    require(len(matches) == 1, "Expected exactly one reviewed vitamin B6 and stroke row")
    row = matches[0]
    require(str(row.get("PMID")) == "36100703" and row.get("Direct Exposure") == "Vitamin B6"
            and row.get("Direct Disease") == "Stroke"
            and all(row.get(k) == v for k, v in JOURNAL_ESTIMATE.items()),
            "Journal estimate is missing or changed")
    require(not native._recovered_row(row), "Expected journal evidence, found preprint")
    return row


def check_selections(contexts, assets):
    """Both switch settings must use the same authoritative journal records."""
    import cvd_summary as cv
    from incidence_settings import normalize_settings, resolve_incidence

    status = native.preprint_status(ROOT)
    require(status["available"] and status["contexts"] == 0 and status["records"] == 0
            and status["retired_reviews"] == 1, "Invalid recovery status")
    checks = []
    for ctx in contexts:
        selector = ctx["selector"]
        disease = selector["disease"]
        for path in ctx["source_cache_paths"]:
            require(path in assets, f"Recovery path is absent from the active inventory: {path}")
            packet = json.loads(bound(ROOT, path, assets[path]).read_bytes())
            row = journal_row(packet["studies"])
            rows = [dict(r, _preprint_base_record_number=i) for i, r in enumerate(packet["studies"], 1)]
            require(not any(native._recovered_row(r) for r in rows), "Saved cache contains preprints")
            before = mapping_sha(rows)
            target = dict(selector, _cache_path=path)
            off, _ = native.compose_preprint_view(rows, ROOT, False, target)
            on, audit = native.compose_preprint_view(rows, ROOT, True, target, allow_additions=True)
            require(on is off is rows and mapping_sha(rows) == before and not any(audit[key] for key in (
                "applied_contexts", "replaced_record_ids", "recovered_record_ids")),
                "A retired preprint changed the selected evidence")
            check = {"source": path, "sha256": assets[path], "retired_context_id": ctx["context_id"],
                     "journal_effect_id": row["Effect ID"], "journal_contrast": row["comparison_type"],
                     "journal_row_sha256": mapping_sha(row), "selections": {}}
            for dataset in cv.MODES:
                records = cv._selected_records(on, dietary=dataset == "dietary")
                direct = disease == "Stroke"
                candidate_ids = [r.get("Effect ID") for r in records]
                require(candidate_ids.count(row["Effect ID"]) == int(direct),
                        f"Unexpected journal eligibility in {path} ({dataset})")
                result = {}
                for sex in ("both", "female", "male"):
                    settings = normalize_settings({"sex": sex, "include_preprints": True})
                    source = {"filename": path, "sha256": assets[path]}
                    estimate = cv._pooled_estimate(records, disease, selector["exposure"],
                                                   resolve_incidence(disease, settings), source)
                    require(estimate is not None and estimate["rr"] is not None, "Pool is unavailable")
                    require(not estimate["preprint_sources"], "Unexpected preprint contribution")
                    ids = estimate["source_effect_ids"]
                    require(ids.count(row["Effect ID"]) <= int(direct),
                            "Journal row counted more than once or under the wrong endpoint")
                    result[sex] = {k: estimate[k] for k in ("rr", "ci_low", "ci_high", "n_evidence",
                                                             "n_studies", "total_n", "total_cases")}
                    result[sex]["journal_in_pool"] = row["Effect ID"] in ids
                check["selections"][dataset] = {"journal_candidate": direct, "estimates": result}
            checks.append(check)
    require(len({c["source"] for c in checks}) == len(checks) == 8,
            "Incomplete recovery-cache replay")
    return checks


def validate(*, refresh=False):
    bound(ROOT, PREVIOUS.relative_to(ROOT), PREVIOUS_SHA)
    previous = json.loads(PREVIOUS.read_bytes())
    archives = verify_archives(previous, check_history=refresh)
    bound(ROOT, ARCHIVED_RECEIPT.relative_to(ROOT), ARCHIVED_RECEIPT_SHA)
    retired = json.loads(ARCHIVED_RECEIPT.read_bytes())
    bound(ROOT, ARCHIVED_MANIFEST.relative_to(ROOT), retired["active_manifest_sha256"])
    archived = ARCHIVED_MANIFEST.read_bytes()
    check_preimage(archived, retired["previous_producers"], previous)
    require(archives == retired["archived_summaries"], "Historical summary receipt changed")
    manifest = json.loads(MANIFEST.read_bytes())
    prior = json.loads(archived)
    retirement = validate_retirement(prior, manifest)
    snapshot, assets = source_snapshot()
    checks = check_selections(prior["contexts"], assets)
    receipt = {
        "schema_version": 1, "release": "journal_replacement_2026-12-29",
        "previous_receipt_sha256": ARCHIVED_RECEIPT_SHA, "retirement": retirement,
        "archived_summaries": archives, "archived_assets_rebuilt": False,
        "active_manifest_sha256": sha(MANIFEST.read_bytes()), "source_snapshot": snapshot,
        "live_selection_modules": {name: sha((ROOT / name).read_bytes())
                                   for name in (*PRODUCERS, *LIVE_MODULES)},
        "validator_sha256": sha(Path(__file__).read_bytes()), "scientific_replay": checks,
        "active_preprint_records": 0, "model_calls": 0,
    }
    if refresh:
        temp = RECEIPT.with_suffix(".json.pending")
        temp.write_text(json.dumps(receipt, indent=2, sort_keys=True, allow_nan=False) + "\n")
        temp.replace(RECEIPT)
    else:
        require(json.loads(RECEIPT.read_bytes()) == receipt, "Live selection differs from the validated release")
    return receipt


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--refresh", action="store_true", help="Seal journal selections for this release")
    result = validate(refresh=parser.parse_args().refresh)
    print("Validated", len(result["scientific_replay"]), "journal source caches and",
          sum(item["assets_verified"] for item in result["archived_summaries"]), "archived assets.")
