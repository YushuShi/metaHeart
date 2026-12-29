"""Validate the December live pooling release against the reviewed October inputs.

Run without arguments to verify a packaged checkout (no Git history needed).
Use --refresh only in a release worktree with the original revision available.
Archived plots and their producer seals are never rewritten.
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
RECEIPT = VERIFICATION / "live_pooling_2026-12-28.json"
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


def check_selections():
    """Replay every exact replacement and pool the live combined and intake selections."""
    import cvd_summary as cv
    from incidence_settings import normalize_settings, resolve_incidence

    status = native.preprint_status(ROOT)
    require(status["available"] and status["contexts"] == 4, "Missing recovery contexts")
    checks = []
    for ctx in native.applicable_preprint_contexts(ROOT):
        selector = ctx["selector"]
        require(ctx["operation"] == "replace", "Unexpected recovery operation")
        for path in ctx["source_cache_paths"]:
            studies = json.loads((ROOT / path).read_bytes())["studies"]
            rows = [dict(row, _preprint_base_record_number=i) for i, row in enumerate(studies, 1)]
            target = dict(selector, _cache_path=path)
            off, _ = native.compose_preprint_view(rows, ROOT, False, target)
            require(off is rows, "Disabled recovery changed the source")
            on, audit = native.compose_preprint_view(rows, ROOT, True, target, allow_additions=True)
            require(audit["applied_contexts"] == [ctx["context_id"]], "Wrong recovery context")
            require(audit["replaced_record_ids"] == sorted(ctx["original_record_ids"]),
                    "Wrong source records replaced")
            require(audit["recovered_record_ids"] == [native.record_identity(r) for r in ctx["native_rows"]],
                    "Not all reviewed effects recovered")
            check = {"source": path, "context_id": ctx["context_id"],
                     "recovered": len(audit["recovered_record_ids"]), "selections": {}}
            for dataset in cv.MODES:
                dietary = dataset == "dietary"
                key = "native_candidate_dietary_record_ids" if dietary else "native_candidate_poolable_record_ids"
                records = cv._selected_records(on, dietary=dietary)
                recovered = [native.record_identity(r) for r in records if r.get("preprint_derived")]
                require(recovered == ctx[key], "Reviewed candidate identity changed")
                result = {}
                for sex in ("both", "female", "male"):
                    settings = normalize_settings({"sex": sex, "include_preprints": True})
                    disease = selector["disease"]
                    baseline = resolve_incidence(disease, settings)
                    source = {"filename": path, "sha256": ctx["baseline_files"][path]}
                    estimate = cv._pooled_estimate(records, disease, selector["exposure"], baseline, source)
                    require(estimate is not None and estimate["rr"] is not None, "Pool is unavailable")
                    applied = ["id:" + row["effect_id"] for row in estimate["preprint_sources"]]
                    require(applied == recovered, "Unexpected preprint contribution")
                    if not recovered:
                        original = cv._pooled_estimate(cv._selected_records(off, dietary=dietary),
                                                      disease, selector["exposure"], baseline, source)
                        require(original["source_effect_ids"] == estimate["source_effect_ids"],
                                "Inherited preprint changed the parent pool")
                    result[sex] = {k: estimate[k] for k in ("rr", "ci_low", "ci_high", "n_evidence",
                                                             "n_studies", "total_n", "total_cases")}
                check["selections"][dataset] = {"preprint_ids": recovered, "estimates": result}
            checks.append(check)
    return checks


def check_preimage(data, old, previous):
    """Recover the exact original bytes, including every reviewed effect and gate."""
    require(set(old) == set(PRODUCERS), "Unapproved producer list")
    text = data.decode()
    for name, digest in old.items():
        bindings = {c["baseline_files"][name] for c in json.loads(data)["contexts"]}
        require(len(bindings) == 1, "Conflicting producer bindings")
        text = replace_digest(text, name, bindings.pop(), digest)
    require(sha(text.encode()) == previous["manifest_sha256_after"], "Reviewed inputs changed")


def validate(*, refresh=False):
    bound(ROOT, PREVIOUS.relative_to(ROOT), PREVIOUS_SHA)
    previous = json.loads(PREVIOUS.read_bytes())
    archives = verify_archives(previous, check_history=refresh)
    initial = MANIFEST.read_bytes()
    if refresh:
        original = historic(MANIFEST.relative_to(ROOT))
        require(sha(original) == previous["manifest_sha256_after"], "Historical manifest drift")
        old = {name: sha(historic(name)) for name in PRODUCERS}
        for ctx in json.loads(original)["contexts"]:
            for name, digest in ctx["baseline_files"].items():
                if name.endswith(".py"):
                    require(sha(historic(name)) == digest, f"Invalid archived binding for {name}")
    else:
        saved = json.loads(RECEIPT.read_bytes())
        old = saved["previous_producers"]
    check_preimage(initial, old, previous)
    current = {name: sha((ROOT / name).read_bytes()) for name in PRODUCERS}
    if refresh:
        revised = original.decode()
        for name in PRODUCERS:
            revised = replace_digest(revised, name, old[name], current[name])
        check_preimage(revised.encode(), old, previous)
    try:
        if refresh:
            MANIFEST.write_bytes(revised.encode())
        checks = check_selections()
        receipt = {
            "schema_version": 1, "release": "live_pooling_2026-12-28",
            "historical_revision": REVISION, "historical_manifest_sha256": previous["manifest_sha256_after"],
            "archived_summaries": archives, "previous_producers": old, "current_producers": current,
            "active_manifest_sha256": sha(MANIFEST.read_bytes()),
            "live_selection_modules": {name: sha((ROOT / name).read_bytes()) for name in LIVE_MODULES},
            "validator_sha256": sha(Path(__file__).read_bytes()), "scientific_replay": checks,
            "reviewed_inputs_unchanged": True, "archived_assets_rebuilt": False, "model_calls": 0,
        }
        if refresh:
            RECEIPT.write_text(json.dumps(receipt, indent=2, sort_keys=True, allow_nan=False) + "\n")
        else:
            require(saved == receipt, "Live selection differs from the validated release")
        return receipt
    except BaseException:
        if refresh:
            MANIFEST.write_bytes(initial)
        raise


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--refresh", action="store_true", help="Update validated scientific bindings in staging")
    result = validate(refresh=parser.parse_args().refresh)
    print("Validated", len(result["scientific_replay"]), "source caches and",
          sum(item["assets_verified"] for item in result["archived_summaries"]), "archived assets.")
