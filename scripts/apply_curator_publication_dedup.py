#!/usr/bin/env python3
"""Apply the 2026-09-19 row-scoped curator publication decisions offline.

The saved source/model packets are immutable.  This installer updates only the
active, sealed presentation view, its plots/workbooks, the integrity chain, and
the explicit curator decision/provenance files.  The default is a dry run.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
os.environ.setdefault("MPLCONFIGDIR", "/private/tmp/metaheart-curator-dedup-mpl")
os.chdir(ROOT)
sys.path.insert(0, str(ROOT))

import meta_analysis
from scripts import build_summary_plots
from scripts.reconciled_screening_apply import digest
from scripts.subexposure_views import pooling_candidate, selected_pooling_rows


VERSION = "metaheart-curator-publication-dedup-2026-09-19-v1"
REVISION_DIR = ROOT / "evidence-revisions/2026-09-19-curator-publication-dedup"
MANAGED_RESULT_FIELDS = (
    "success", "headline", "summary_html", "plot_layout_version",
    "plot_url", "funnel_plot_url", "baujat_plot_url",
)
PROVENANCE_FILES = {
    "revision_sha256": "revision.json",
    "prior_release_manifest_sha256": "prior-release-manifest.json",
    "readme_sha256": "README.md",
}
DECISIONS = [
    dict(exposure="Alcohol", disease="Hemorrhagic stroke", sample_size=12372,
         effect_type="RR", effect_size=4.3, retained_pmid="10776682", rejected_pmid="10191615"),
    dict(exposure="Alcohol", disease="Hemorrhagic stroke", sample_size=332,
         effect_type="OR", effect_size=2.1, retained_pmid="10878744", rejected_pmid="16479901"),
    dict(exposure="Alcohol", disease="Cardiovascular disease", sample_size=514,
         effect_type="HR", effect_size=1.87, retained_pmid="17121750", rejected_pmid="17158526"),
    dict(exposure="Alcohol", disease="Coronary heart disease", sample_size=2826,
         effect_type="RR", effect_size=0.2, retained_pmid="8605458", rejected_pmid="9229869"),
    dict(exposure="Fish oil", disease="Atrial fibrillation", sample_size=466169,
         effect_type="HR", effect_size=1.0, retained_pmid="41368832", rejected_pmid="40236445"),
    dict(exposure="Glycine", disease="Heart failure", sample_size=2526,
         effect_type="HR", effect_size=0.84, retained_pmid="38972029", rejected_pmid="37645766"),
    dict(exposure="Non-nutritive sweetener intake", disease="Cardiovascular disease",
         sample_size=105148, effect_type="HR", effect_size=1.03,
         retained_pmid="38185281", rejected_pmid="37162926"),
    dict(exposure="Sugar-sweetened beverage intake", disease="Cardiovascular disease",
         sample_size=105148, effect_type="HR", effect_size=1.21,
         retained_pmid="38185281", rejected_pmid="37162926"),
]
DECISIONS_SHA256 = digest(DECISIONS)


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def json_compatible(value):
    """Convert numpy/pandas scalars emitted by the analysis code to JSON."""
    if isinstance(value, dict):
        return {str(key): json_compatible(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [json_compatible(item) for item in value]
    if hasattr(value, "item"):
        try:
            value = value.item()
        except Exception:
            pass
    if isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):
            return None
    return value


def write_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(
        json.dumps(json_compatible(value), indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    temporary.replace(path)


def provenance_is_complete(journal_path: Path) -> bool:
    if not journal_path.exists():
        return False
    journal = load(journal_path)
    if journal.get("status") != "complete":
        return False
    return all(
        (REVISION_DIR / filename).exists()
        and journal.get(hash_key) == sha(REVISION_DIR / filename)
        for hash_key, filename in PROVENANCE_FILES.items()
    )


def slug(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", value.casefold()).strip("_")


def number(value):
    try:
        return float(str(value).replace(",", ""))
    except (TypeError, ValueError):
        return None


def matches(row: dict, decision: dict, pmid_field: str) -> bool:
    effect = number(row.get("Effect Size"))
    sample = number(row.get("Sample Size"))
    return (
        str(row.get("PMID") or "").strip() == decision[pmid_field]
        and str(row.get("Direct Exposure") or "").strip() == decision["exposure"]
        and str(row.get("Direct Disease") or "").strip() == decision["disease"]
        and str(row.get("Effect Type") or "").strip().upper() == decision["effect_type"]
        and sample == float(decision["sample_size"])
        and effect is not None
        and abs(effect - float(decision["effect_size"])) <= 1e-12
    )


def matching_decisions(row: dict, pmid_field: str = "rejected_pmid") -> list[dict]:
    return [decision for decision in DECISIONS if matches(row, decision, pmid_field)]


def stable_plot_url(value):
    if not value:
        return None
    return str(value).split("?", 1)[0] + "?v=" + DECISIONS_SHA256[:12]


def pooling_rows(rows: list[dict]) -> list[dict]:
    return [row for row in selected_pooling_rows(rows) if pooling_candidate(row)]


def repool(path: Path, plot_namespace: str, regenerated: set[str]) -> dict | None:
    payload = load(path)
    before_rows = payload.get("studies", [])
    removed = [row for row in before_rows if matching_decisions(row)]
    if not removed:
        return None
    rows = [row for row in before_rows if not matching_decisions(row)]
    before_pool = pooling_rows(before_rows)
    pool = pooling_rows(rows)
    pooling_output_unchanged = digest(before_pool) == digest(pool)
    stats = copy.deepcopy(payload.get("screening_stats") or {})
    if "extracted" in stats:
        stats["extracted"] = len(rows)
    stats["pooling_records"] = len(pool)
    if "display_records" in stats:
        stats["display_records"] = len(rows)
    if "unique_display_articles" in stats:
        stats["unique_display_articles"] = len({str(row.get("PMID") or "") for row in rows})
    if "unique_pooling_articles" in stats:
        stats["unique_pooling_articles"] = len({str(row.get("PMID") or "") for row in pool})

    result = {
        "success": True,
        "headline": None,
        "summary_html": "<p>No studies meet the selected pooling criteria.</p>",
        "plot_url": None,
        "funnel_plot_url": None,
        "baujat_plot_url": None,
    }
    if pool and not pooling_output_unchanged:
        calculated = meta_analysis.perform_meta_analysis(
            pd.DataFrame(pool),
            payload.get("disease") or payload.get("cancer"),
            payload["exposure"],
            outcome=payload.get("outcome") or "Incidence",
            exclude_meta=True,
            df_all=pd.DataFrame(rows),
            screening_stats=stats,
            generate_plots=True,
            plot_namespace=plot_namespace,
        )
        if not calculated.get("success"):
            raise RuntimeError(f"Could not repool {path}: {calculated}")
        result = calculated

    if not pooling_output_unchanged:
        for field in ("success", "headline", "summary_html", "plot_layout_version"):
            if field in result:
                payload[field] = result[field]
        for field in ("plot_url", "funnel_plot_url", "baujat_plot_url"):
            payload[field] = stable_plot_url(result.get(field))
            if payload[field]:
                regenerated.add(payload[field].split("?", 1)[0])
    payload["studies"] = rows
    payload["screening_stats"] = stats
    payload["reconciled_cache_rows_sha256"] = digest(rows)
    payload["curator_dedup_version"] = VERSION
    payload["curator_dedup_decisions_sha256"] = DECISIONS_SHA256
    payload["curator_dedup_removed_rows"] = len(removed)
    write_json(path, payload)
    regenerated.add(str(path.relative_to(ROOT)))
    return {
        "path": str(path.relative_to(ROOT)),
        "rows_before": len(before_rows),
        "rows_after": len(rows),
        "pooling_rows_before": len(before_pool),
        "pooling_rows": len(pool),
        "pooling_output_unchanged": pooling_output_unchanged,
        "removed": [
            {
                "pmid": str(row.get("PMID")),
                "direct_exposure": row.get("Direct Exposure"),
                "direct_disease": row.get("Direct Disease"),
                "sample_size": row.get("Sample Size"),
                "effect_type": row.get("Effect Type"),
                "effect_size": row.get("Effect Size"),
            }
            for row in removed
        ],
    }


def summary_artifacts(scope: dict) -> set[str]:
    files = {
        entry["filename"] for entry in scope.get("workbooks", {}).values()
        if entry.get("filename")
    }
    for entry in scope.get("plots", {}).values():
        if entry.get("filename"):
            files.add(entry["filename"])
        files.update(entry.get("locales", {}).values())
    return files


def rebuild_summaries(view: Path, affected_diseases: set[str], regenerated: set[str]) -> list[dict]:
    reports = []
    for mode in ("yes", "no"):
        cache_root = view / "Subexposure_views" / mode / "Cached_results"
        plot_root = view / "Plot" / ("subexposures_" + mode)
        manifest_path = plot_root / "summary_manifest.json"
        prior = load(manifest_path)
        languages = tuple(prior.get("languages") or ("en",))
        with tempfile.TemporaryDirectory(prefix="metaheart-dedup-summary-", dir="/private/tmp") as folder:
            staged = Path(folder) / ("subexposures_" + mode)
            fresh = build_summary_plots.build(
                cache_root,
                staged,
                languages,
                only_scopes={slug(disease) for disease in affected_diseases},
            )
            for scope_key, scope in fresh["scopes"].items():
                old_scope = prior["scopes"].get(scope_key, {})
                old_files = summary_artifacts(old_scope)
                new_files = summary_artifacts(scope)
                for relative in sorted(old_files - new_files):
                    for candidate in (plot_root / relative, (plot_root / relative).with_suffix(".png")):
                        if candidate.exists():
                            candidate.unlink()
                for item in staged.rglob("*"):
                    if not item.is_file() or item.name == "summary_manifest.json":
                        continue
                    relative = item.relative_to(staged)
                    if scope_key not in item.name:
                        continue
                    destination = plot_root / relative
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(item, destination)
                    regenerated.add(str(destination.relative_to(ROOT)))
                prior["scopes"][scope_key] = scope
            prior["generated_at"] = fresh["generated_at"]
            prior["curator_dedup_version"] = VERSION
            prior["curator_dedup_decisions_sha256"] = DECISIONS_SHA256
            write_json(manifest_path, prior)
            regenerated.add(str(manifest_path.relative_to(ROOT)))
            reports.append({
                "mode": mode,
                "scopes": sorted(fresh["scopes"]),
                "manifest": str(manifest_path.relative_to(ROOT)),
            })
    return reports


def asset_inventory(view: Path, static_view: Path, old_manifest: dict, prior_output_sha: str) -> dict:
    coverage = view / "screening_coverage.json"
    output = view / "output_assets.json"
    assets = {}
    for folder in (view, static_view):
        for path in folder.rglob("*"):
            if path.is_file() and path not in {coverage, output}:
                assets[str(path.relative_to(ROOT))] = sha(path)
    result = {key: value for key, value in old_manifest.items() if key != "assets"}
    result.update(
        schema_version=1,
        view_id=view.name,
        prior_output_assets_sha256=prior_output_sha,
        curator_dedup_version=VERSION,
        curator_dedup_decisions_sha256=DECISIONS_SHA256,
        assets=dict(sorted(assets.items())),
    )
    return result


def validate_decisions(cache_root: Path) -> list[dict]:
    checks = []
    for decision in DECISIONS:
        path = cache_root / slug(decision["exposure"]) / (
            slug(decision["disease"]) + "_incidence_true_core.json"
        )
        payload = load(path)
        rejected = [row for row in payload["studies"] if matches(row, decision, "rejected_pmid")]
        retained = [row for row in payload["studies"] if matches(row, decision, "retained_pmid")]
        if len(rejected) != 1 or len(retained) != 1:
            raise ValueError(
                f"Expected one retained and one rejected exact row in {path}; "
                f"found retained={len(retained)}, rejected={len(rejected)}"
            )
        checks.append({
            **decision,
            "cache": str(path.relative_to(ROOT)),
            "retained_row_sha256": digest(retained[0]),
            "rejected_row_sha256": digest(rejected[0]),
        })
    return checks


def remaining_matches(roots: list[Path]) -> list[dict]:
    found = []
    rejected_pmids = {decision["rejected_pmid"] for decision in DECISIONS}
    for root in roots:
        for path in root.glob("*/*_incidence_true_*.json"):
            if not any(pmid in path.read_text(encoding="utf-8") for pmid in rejected_pmids):
                continue
            for row in load(path).get("studies", []):
                for decision in matching_decisions(row):
                    found.append({"path": str(path.relative_to(ROOT)), "decision": decision})
    return found


def plan_cache_changes(roots_and_namespaces: list[tuple[Path, str]]) -> list[dict]:
    """Capture the complete mutation plan before writing the first cache."""
    planned = []
    for cache_root, namespace in roots_and_namespaces:
        for path in sorted(cache_root.glob("*/*_incidence_true_*.json")):
            payload = load(path)
            removed_rows = [
                row for row in payload.get("studies", []) if matching_decisions(row)
            ]
            if not removed_rows:
                continue
            before_pool = pooling_rows(payload.get("studies", []))
            retained_rows = [
                row for row in payload.get("studies", []) if not matching_decisions(row)
            ]
            after_pool = pooling_rows(retained_rows)
            pooling_output_unchanged = digest(before_pool) == digest(after_pool)
            planned.append({
                "path": str(path.relative_to(ROOT)),
                "plot_namespace": namespace,
                "rows_before": len(payload.get("studies", [])),
                "rows_after": len(payload.get("studies", [])) - len(removed_rows),
                "removed": [
                    {
                        "pmid": str(row.get("PMID")),
                        "direct_exposure": row.get("Direct Exposure"),
                        "direct_disease": row.get("Direct Disease"),
                        "sample_size": row.get("Sample Size"),
                        "effect_type": row.get("Effect Type"),
                        "effect_size": row.get("Effect Size"),
                    }
                    for row in removed_rows
                ],
                "removed_rows_sha256": digest(removed_rows),
                "screening_stats_had_extracted": (
                    "extracted" in (payload.get("screening_stats") or {})
                ),
                "prior_plot_assets": sorted({
                    str(payload[field]).split("?", 1)[0]
                    for field in ("plot_url", "funnel_plot_url", "baujat_plot_url")
                    if payload.get(field)
                }),
                "pooling_rows_before": len(before_pool),
                "pooling_rows": len(after_pool),
                "pooling_output_unchanged": pooling_output_unchanged,
                "preserved_result_fields": (
                    {
                        field: copy.deepcopy(payload.get(field))
                        for field in MANAGED_RESULT_FIELDS
                        if field in payload
                    }
                    if pooling_output_unchanged else None
                ),
                "preserved_result_sha256": (
                    digest({
                        field: copy.deepcopy(payload.get(field))
                        for field in MANAGED_RESULT_FIELDS
                        if field in payload
                    })
                    if pooling_output_unchanged else None
                ),
            })
    return planned


def enrich_interrupted_v1_plan_from_head(journal: dict) -> bool:
    """Upgrade the pre-preservation journal made by the interrupted first run."""
    if all(
        "pooling_output_unchanged" in plan
        for plan in journal.get("planned_cache_changes", [])
    ):
        return False
    for plan in journal["planned_cache_changes"]:
        raw = subprocess.check_output(
            ["git", "show", "HEAD:" + plan["path"]], cwd=ROOT
        )
        payload = json.loads(raw)
        before_rows = payload.get("studies", [])
        retained_rows = [row for row in before_rows if not matching_decisions(row)]
        before_pool = pooling_rows(before_rows)
        after_pool = pooling_rows(retained_rows)
        unchanged = digest(before_pool) == digest(after_pool)
        plan.update(
            pooling_rows_before=len(before_pool),
            pooling_rows=len(after_pool),
            pooling_output_unchanged=unchanged,
            preserved_result_fields=(
                {
                    field: copy.deepcopy(payload.get(field))
                    for field in MANAGED_RESULT_FIELDS
                    if field in payload
                }
                if unchanged else None
            ),
        )
        plan["preserved_result_sha256"] = (
            digest(plan["preserved_result_fields"]) if unchanged else None
        )
    journal["plan_schema_version"] = 2
    journal["interrupted_v1_plan_enriched_from_head"] = True
    return True


def ensure_prior_plot_assets(journal: dict) -> bool:
    """Record pre-release plot paths/schema for a resumed old journal."""
    missing = [
        plan for plan in journal.get("planned_cache_changes", [])
        if "prior_plot_assets" not in plan
        or "screening_stats_had_extracted" not in plan
    ]
    if not missing:
        return False
    for plan in missing:
        payload = json.loads(subprocess.check_output(
            ["git", "show", "HEAD:" + plan["path"]], cwd=ROOT
        ))
        plan["prior_plot_assets"] = sorted({
            str(payload[field]).split("?", 1)[0]
            for field in ("plot_url", "funnel_plot_url", "baujat_plot_url")
            if payload.get(field)
        })
        plan["screening_stats_had_extracted"] = (
            "extracted" in (payload.get("screening_stats") or {})
        )
    journal["prior_plot_assets_enriched_from_head"] = True
    return True


def cache_change_report(plan: dict, *, resumed: bool) -> dict:
    report = {
        key: plan[key]
        for key in (
            "path", "rows_before", "rows_after", "pooling_rows_before",
            "pooling_rows", "pooling_output_unchanged", "removed",
        )
    }
    if resumed:
        report["resumed_already_written"] = True
    return report


def restore_preserved_pooling_result(plan: dict, payload: dict, recover_from_head: bool) -> None:
    """Restore exact saved output fields/assets for a non-pooling row removal."""
    preserved = plan.get("preserved_result_fields") or {}
    for field in MANAGED_RESULT_FIELDS:
        if field not in preserved:
            payload.pop(field, None)
    for field, value in preserved.items():
        payload[field] = copy.deepcopy(value)
    current = {
        field: copy.deepcopy(payload[field])
        for field in MANAGED_RESULT_FIELDS if field in payload
    }
    if digest(current) != plan.get(
        "preserved_result_sha256"
    ):
        raise RuntimeError("Could not restore preserved pooling result for " + plan["path"])
    for field in ("plot_url", "funnel_plot_url", "baujat_plot_url"):
        value = preserved.get(field)
        if not value:
            continue
        relative = str(value).split("?", 1)[0]
        asset = ROOT / relative
        expected = subprocess.check_output(
            ["git", "show", "HEAD:" + relative], cwd=ROOT
        ) if recover_from_head else None
        if recover_from_head:
            if asset.read_bytes() != expected:
                asset.write_bytes(expected)
        elif not asset.exists():
            raise RuntimeError("Preserved pooling asset is missing: " + relative)


def remove_obsolete_plot_assets(
    plan: dict,
    payload: dict,
    removed_assets: set[str],
    root: Path = ROOT,
) -> None:
    """Delete a prior plot when the rebuilt cache no longer references it."""
    current = {
        str(payload[field]).split("?", 1)[0]
        for field in ("plot_url", "funnel_plot_url", "baujat_plot_url")
        if payload.get(field)
    }
    for relative in set(plan.get("prior_plot_assets") or ()) - current:
        path = root / relative
        if path.exists():
            path.unlink()
        removed_assets.add(relative)


def validate_resume_decisions(cache_root: Path, checks: list[dict]) -> None:
    """Fail closed if a retained row changed during an interrupted install."""
    for check in checks:
        path = ROOT / check["cache"]
        payload = load(path)
        decision = next(
            item for item in DECISIONS
            if item["rejected_pmid"] == check["rejected_pmid"]
            and item["exposure"] == check["exposure"]
            and item["disease"] == check["disease"]
            and item["effect_size"] == check["effect_size"]
        )
        retained = [
            row for row in payload.get("studies", [])
            if matches(row, decision, "retained_pmid")
        ]
        rejected = [
            row for row in payload.get("studies", [])
            if matches(row, decision, "rejected_pmid")
        ]
        if (
            len(retained) != 1
            or digest(retained[0]) != check["retained_row_sha256"]
            or len(rejected) not in {0, 1}
        ):
            raise RuntimeError(
                "Interrupted-install validation failed for " + str(path)
            )


def apply() -> dict:
    pointer_path = ROOT / "data/local_screening_active.json"
    pointer_before = load(pointer_path)
    view = ROOT / "data/local_screening_views" / pointer_before["view_id"]
    static_view = ROOT / "static/local_screening" / pointer_before["view_id"]
    receipt_path = view / "curator_dedup_receipt.json"
    journal_path = REVISION_DIR / "installation-journal.json"
    if receipt_path.exists():
        receipt = load(receipt_path)
        if receipt.get("version") != VERSION or receipt.get("decisions_sha256") != DECISIONS_SHA256:
            raise ValueError("A different curator-dedup receipt already exists in the active view.")
        try:
            from scripts.local_screening_view import load_view
            load_view(ROOT)
        except Exception:
            # A receipt is written before the output-assets seal. Resume if an
            # interrupted invocation did not finish the integrity chain.
            pass
        else:
            if not provenance_is_complete(journal_path):
                # The sealed release is valid, but the external audit packet
                # was interrupted. Continue idempotently to finish it.
                pass
            else:
                return {**receipt, "already_applied": True}

    coverage_path = view / "screening_coverage.json"
    output_path = view / "output_assets.json"
    old_manifest = load(output_path)
    roots_and_namespaces = [(view / "Cached_results", f"local_screening/{view.name}")]
    for mode in ("yes", "no"):
        roots_and_namespaces.append((
            view / "Subexposure_views" / mode / "Cached_results",
            f"local_screening/{view.name}/subexposure_plots/{mode}",
        ))

    REVISION_DIR.mkdir(parents=True, exist_ok=True)
    if journal_path.exists():
        journal = load(journal_path)
        if (
            journal.get("version") != VERSION
            or journal.get("decisions_sha256") != DECISIONS_SHA256
            or journal.get("view_id") != view.name
        ):
            raise ValueError("The existing installation journal belongs to another release.")
        checks = journal["decision_checks"]
        planned = journal["planned_cache_changes"]
        prior_coverage_sha = journal["prior_coverage_sha256"]
        prior_output_sha = journal["prior_output_assets_sha256"]
        prior_pointer_sha = journal["prior_pointer_sha256"]
        before_target_hashes = journal["before_target_cache_sha256"]
        validate_resume_decisions(view / "Cached_results", checks)
        enriched_now = enrich_interrupted_v1_plan_from_head(journal)
        plot_assets_enriched_now = ensure_prior_plot_assets(journal)
        recover_interrupted_outputs = bool(
            journal.get("interrupted_v1_plan_enriched_from_head")
        )
        if enriched_now or plot_assets_enriched_now:
            write_json(journal_path, journal)
    else:
        prior_coverage_sha = sha(coverage_path)
        prior_output_sha = sha(output_path)
        prior_pointer_sha = sha(pointer_path)
        checks = validate_decisions(view / "Cached_results")
        before_target_hashes = {
            check["cache"]: sha(ROOT / check["cache"]) for check in checks
        }
        planned = plan_cache_changes(roots_and_namespaces)
        journal = {
            "version": VERSION,
            "status": "planned",
            "created_at": datetime.now(timezone.utc).isoformat(),
            "view_id": view.name,
            "decisions_sha256": DECISIONS_SHA256,
            "prior_pointer_sha256": prior_pointer_sha,
            "prior_coverage_sha256": prior_coverage_sha,
            "prior_output_assets_sha256": prior_output_sha,
            "before_target_cache_sha256": before_target_hashes,
            "decision_checks": checks,
            "planned_cache_changes": planned,
            "plan_schema_version": 2,
        }
        # Persist the complete mutation plan before the first cache write so a
        # failed long rebuild can be resumed without reintroducing evidence.
        write_json(journal_path, journal)
        recover_interrupted_outputs = False

    regenerated: set[str] = set()
    removed_assets: set[str] = set()
    cache_changes = []
    meta_analysis.curated_meta_analysis_exclusions.cache_clear()
    for plan in planned:
        path = ROOT / plan["path"]
        payload_before = load(path)
        current_removed = [
            row for row in payload_before.get("studies", []) if matching_decisions(row)
        ]
        if current_removed:
            if digest(current_removed) != plan["removed_rows_sha256"]:
                raise RuntimeError("Planned curator rows changed in " + plan["path"])
            changed = repool(path, plan["plot_namespace"], regenerated)
            if changed is None or changed["rows_after"] != plan["rows_after"]:
                raise RuntimeError("Unexpected curator dedup result for " + plan["path"])
            cache_changes.append(changed)
        else:
            if (
                payload_before.get("curator_dedup_version") != VERSION
                or payload_before.get("curator_dedup_decisions_sha256") != DECISIONS_SHA256
                or len(payload_before.get("studies", [])) != plan["rows_after"]
            ):
                raise RuntimeError(
                    "A planned cache has neither its original rows nor a valid dedup marker: "
                    + plan["path"]
                )
            if plan["pooling_output_unchanged"]:
                restore_preserved_pooling_result(
                    plan, payload_before, recover_interrupted_outputs
                )
                write_json(path, payload_before)
            cache_changes.append(cache_change_report(plan, resumed=True))
            regenerated.add(plan["path"])
            if not plan["pooling_output_unchanged"]:
                for field in ("plot_url", "funnel_plot_url", "baujat_plot_url"):
                    if payload_before.get(field):
                        regenerated.add(str(payload_before[field]).split("?", 1)[0])
        payload_after = load(path)
        stats_after = payload_after.get("screening_stats") or {}
        if (
            not plan.get("screening_stats_had_extracted", False)
            and "extracted" in stats_after
        ):
            stats_after.pop("extracted", None)
            payload_after["screening_stats"] = stats_after
            write_json(path, payload_after)
        remove_obsolete_plot_assets(plan, payload_after, removed_assets)

    leftovers = remaining_matches([root for root, _ in roots_and_namespaces])
    if leftovers:
        raise RuntimeError(f"Curator-excluded exact rows remain: {leftovers[:5]}")

    affected_diseases = {
        load(ROOT / change["path"]).get("disease") or load(ROOT / change["path"]).get("cancer")
        for change in cache_changes
    }
    summary_reports = rebuild_summaries(view, affected_diseases, regenerated)

    retained_after = []
    for check in checks:
        payload = load(ROOT / check["cache"])
        decision = next(item for item in DECISIONS if item["rejected_pmid"] == check["rejected_pmid"]
                        and item["exposure"] == check["exposure"]
                        and item["disease"] == check["disease"]
                        and item["effect_size"] == check["effect_size"])
        retained = [row for row in payload["studies"] if matches(row, decision, "retained_pmid")]
        if len(retained) != 1 or digest(retained[0]) != check["retained_row_sha256"]:
            raise RuntimeError("A retained scientific row changed: " + check["cache"])
        retained_after.append({"pmid": decision["retained_pmid"], "row_sha256": digest(retained[0])})

    receipt = {
        "version": VERSION,
        "applied_at": datetime.now(timezone.utc).isoformat(),
        "decision_authority": "human_curator_dedup",
        "decisions": DECISIONS,
        "decisions_sha256": DECISIONS_SHA256,
        "prior_pointer_sha256": prior_pointer_sha,
        "prior_coverage_sha256": prior_coverage_sha,
        "prior_output_assets_sha256": prior_output_sha,
        "cache_files_changed": len(cache_changes),
        "cache_changes": cache_changes,
        "summary_rebuilds": summary_reports,
        "regenerated_assets": sorted(regenerated),
        "removed_obsolete_assets": sorted(removed_assets),
        "retained_rows_verified_unchanged": retained_after,
        "remaining_exact_rejected_rows": 0,
        "raw_model_and_historical_packets_changed": 0,
    }
    write_json(receipt_path, receipt)

    output = asset_inventory(view, static_view, old_manifest, prior_output_sha)
    write_json(output_path, output)
    coverage = load(coverage_path)
    coverage.update(
        updated_at=datetime.now(timezone.utc).isoformat(),
        original_saved_evidence_unchanged=False,
        pooled_outputs_unchanged=False,
        curator_dedup_original_raw_packets_unchanged=True,
        curator_dedup_version=VERSION,
        curator_dedup_decisions_sha256=DECISIONS_SHA256,
        curator_dedup_receipt_sha256=sha(receipt_path),
        curator_dedup_removed_publications=len({d["rejected_pmid"] for d in DECISIONS}),
        curator_dedup_removed_rows=sum(
            len(change["removed"]) for change in cache_changes
        ),
        output_assets_sha256=sha(output_path),
    )
    write_json(coverage_path, coverage)
    pointer = copy.deepcopy(pointer_before)
    pointer.update(
        coverage_sha256=sha(coverage_path),
        reason="Row-scoped curator publication deduplication; retained estimates and unrelated evidence are unchanged.",
        curator_dedup_version=VERSION,
        curator_dedup_decisions_sha256=DECISIONS_SHA256,
    )
    write_json(pointer_path, pointer)

    from scripts.local_screening_view import load_view
    load_view(ROOT)
    receipt["output_assets_sha256"] = sha(output_path)
    receipt["coverage_sha256"] = sha(coverage_path)
    receipt["active_pointer_sha256"] = sha(pointer_path)
    receipt["active_view_validated"] = True
    receipt["before_target_cache_sha256"] = before_target_hashes

    REVISION_DIR.mkdir(parents=True, exist_ok=True)
    write_json(REVISION_DIR / "revision.json", receipt)
    write_json(REVISION_DIR / "prior-release-manifest.json", {
        "view_id": view.name,
        "pointer_sha256": prior_pointer_sha,
        "coverage_sha256": prior_coverage_sha,
        "output_assets_sha256": prior_output_sha,
        "target_cache_sha256": before_target_hashes,
    })
    table = "\n".join(
        f"| {d['exposure']} | {d['disease']} | {d['sample_size']:,} | {d['effect_type']} {d['effect_size']:g} | {d['retained_pmid']} | {d['rejected_pmid']} |"
        for d in DECISIONS
    )
    (REVISION_DIR / "README.md").write_text(
        "# Curator publication deduplication — 19 September 2026\n\n"
        "These row-scoped decisions remove only the exact duplicate estimate signature and its inherited projections. "
        "Other estimates from the same PMID remain eligible. Raw model packets and prior review evidence are unchanged.\n\n"
        "| Exposure | Disease | N | Effect | Retain PMID | Exclude PMID |\n"
        "|---|---|---:|---|---:|---:|\n" + table + "\n\n"
        "The active cache pairs, both exposure-hierarchy modes, per-analysis figures, cross-exposure workbooks/plots, "
        "and the complete active-view integrity chain were regenerated. See `revision.json` for exact paths and hashes.\n",
        encoding="utf-8",
    )
    journal["status"] = "complete"
    journal["completed_at"] = datetime.now(timezone.utc).isoformat()
    journal["output_assets_sha256"] = receipt["output_assets_sha256"]
    journal["coverage_sha256"] = receipt["coverage_sha256"]
    journal["active_pointer_sha256"] = receipt["active_pointer_sha256"]
    for hash_key, filename in PROVENANCE_FILES.items():
        journal[hash_key] = sha(REVISION_DIR / filename)
    write_json(journal_path, journal)
    return receipt


def dry_run() -> dict:
    pointer = load(ROOT / "data/local_screening_active.json")
    view = ROOT / "data/local_screening_views" / pointer["view_id"]
    receipt_path = view / "curator_dedup_receipt.json"
    if receipt_path.exists():
        receipt = load(receipt_path)
        if receipt.get("version") == VERSION and receipt.get("decisions_sha256") == DECISIONS_SHA256:
            from scripts.local_screening_view import load_view
            load_view(ROOT)
            journal_path = REVISION_DIR / "installation-journal.json"
            if not provenance_is_complete(journal_path):
                return {
                    "version": VERSION,
                    "apply_requested": False,
                    "already_applied": False,
                    "resume_required": True,
                    "active_view": view.name,
                    "decisions_sha256": DECISIONS_SHA256,
                    "matching_cache_rows": 0,
                    "affected_cache_files": receipt["cache_files_changed"],
                }
            return {
                "version": VERSION,
                "apply_requested": False,
                "already_applied": True,
                "active_view": view.name,
                "decisions_sha256": DECISIONS_SHA256,
                "decisions_validated": len(DECISIONS),
                "matching_cache_rows": 0,
                "affected_cache_files": receipt["cache_files_changed"],
            }
    checks = validate_decisions(view / "Cached_results")
    roots = [view / "Cached_results"] + [
        view / "Subexposure_views" / mode / "Cached_results" for mode in ("yes", "no")
    ]
    matches_found = remaining_matches(roots)
    return {
        "version": VERSION,
        "apply_requested": False,
        "active_view": view.name,
        "decisions_sha256": DECISIONS_SHA256,
        "decisions_validated": len(checks),
        "matching_cache_rows": len(matches_found),
        "affected_cache_files": len({item["path"] for item in matches_found}),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    print(json.dumps(json_compatible(apply() if args.apply else dry_run()), indent=2))
