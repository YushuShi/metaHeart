"""Redraw summary forests from saved workbooks without re-pooling or editing them."""
from __future__ import annotations
import argparse
import hashlib
import json
import os
import shutil
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

# These render-only jobs use tiny affine matrices. Large BLAS thread pools
# otherwise contend when several repositories export their figures together.
for _thread_setting in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS",
                        "VECLIB_MAXIMUM_THREADS", "NUMEXPR_NUM_THREADS"):
    os.environ[_thread_setting] = "1"
from openpyxl import load_workbook

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts import build_summary_plots as plots

STYLE = "summary-prediction-interval-below-ci-v1"


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def render_signature():
    return {name: sha(ROOT / name) for name in
            ("scripts/build_summary_plots.py", "scripts/plot_localization.py")}


def job_identity(job):
    return hashlib.sha256(json.dumps({k: v for k, v in job.items() if k != "target"},
                                     sort_keys=True).encode()).hexdigest()


def load_checkpoint(path, inputs):
    if path is None:
        return {}
    receipt = json.loads(path.read_text())
    if receipt["source_workbook_sha256"] != inputs or receipt["renderer_sha256"] != render_signature():
        raise ValueError("Checkpoint source or renderer changed")
    for entry in receipt["renders"].values():
        pdf = Path(entry["path"])
        payload = pdf.read_bytes()
        if sha(pdf) != entry["sha256"] or not payload.startswith(b"%PDF-") or not payload.rstrip().endswith(b"%%EOF"):
            raise ValueError("Incomplete or changed checkpoint PDF")
    return receipt["renders"]


def manifest_paths():
    pointer = ROOT / "data/local_screening_active.json"
    # Match app.py's current_summary_root; offline historical roots are not served.
    plot_root = ROOT / "data/local_screening_views" / json.loads(pointer.read_text())["view_id"] / "Plot" if pointer.exists() else ROOT / "Plot"
    paths = []
    for mode in ("no", "yes"):
        path = plot_root / ("subexposures_" + mode) / "summary_manifest.json"
        if not path.is_file():
            path = plot_root / "summary_manifest.json"
        if path not in paths:
            paths.append(path)
    return paths


def read_rows(path):
    book = load_workbook(path, read_only=True, data_only=True)
    try:
        iterator = book.active.iter_rows(values_only=True)
        headers = next(iterator)
        rows = []
        for values in iterator:
            row = dict(zip(headers, values))
            if not isinstance(row.get("number studies", row.get("number estimates")), (int, float)):
                continue
            row["category"] = plots.exposure_category(plots.safe_component(row["Exposure"]))
            rows.append(row)
        return rows
    finally:
        book.close()


def mode_for(path, manifest):
    if manifest.get("include_subexposures") in ("yes", "no"):
        return manifest["include_subexposures"]
    for part in path.parts:
        if part in ("yes", "no"):
            return part
        if part in ("subexposures_yes", "subexposures_no"):
            return part.rsplit("_", 1)[-1]
    return None


def plan():
    jobs, inputs, manifests = [], {}, {}
    for path in manifest_paths():
        manifest = json.loads(path.read_text())
        mode = mode_for(path, manifest)
        planned = []
        for key, scope in manifest["scopes"].items():
            datasets = {}
            for name, entry in scope["plots"].items():
                if not name.startswith("forest-") or not entry.get("available"):
                    continue
                dietary = name.endswith("-dietary")
                dataset = "dietary" if dietary else "combined"
                source = path.parent / scope["workbooks"][dataset]["filename"]
                if dataset not in datasets:
                    inputs[str(source.relative_to(ROOT))] = sha(source)
                    datasets[dataset] = read_rows(source)
                rows = datasets[dataset]
                direction = "protective" if "protective" in name else "harmful"
                selected = plots._ordered_plot_rows(rows, direction)
                if len(selected) != entry["exposure_count"]:
                    raise ValueError(f"Saved plot count differs: {path}/{key}/{name}")
                locales = entry.get("locales", {})
                if set(locales) != set(plots.supported_languages(ROOT)):
                    raise ValueError(f"Missing supported summary languages: {path}/{key}/{name}")
                for locale, filename in locales.items():
                    target = path.parent / filename
                    if not target.is_file():
                        raise ValueError(f"Missing published summary plot: {target}")
                    jobs.append(dict(target=target, rows=rows, disease=scope["label"],
                                     direction=direction, dietary=dietary, locale=locale,
                                     mode=mode, count=len(selected)))
                planned.append({"scope": key, "plot": name, "exposure_count": len(selected),
                                "saved_estimable_pi_count": sum(plots.prediction_interval_bounds(row) is not None for row in selected),
                                "source_workbook": str(source.relative_to(ROOT))})
        if planned:
            manifests[path] = (manifest, planned)
    return jobs, inputs, manifests


def seal_active_view(changed):
    pointer_path = ROOT / "data/local_screening_active.json"
    if not pointer_path.exists():
        return []
    pointer = json.loads(pointer_path.read_text())
    view = ROOT / "data/local_screening_views" / pointer["view_id"]
    assets_path, coverage_path = view / "output_assets.json", view / "screening_coverage.json"
    assets, coverage = json.loads(assets_path.read_text()), json.loads(coverage_path.read_text())
    expected = {name: digest for name, digest in changed.items() if (ROOT / name).is_relative_to(view)}
    roots = (view, ROOT / "static/local_screening" / pointer["view_id"])
    actual = {str(p.relative_to(ROOT)): p for folder in roots if folder.exists()
              for p in folder.rglob("*") if p.is_file() and p not in {assets_path, coverage_path}}
    if set(actual) != set(assets["assets"]):
        raise ValueError("Unexpected active-view inventory change")
    for name, path in actual.items():
        if sha(path) != expected.get(name, assets["assets"][name]):
            raise ValueError("Unrelated active-view artifact changed: " + name)
    assets["assets"].update(expected)
    assets_path.write_text(json.dumps(assets, indent=2, sort_keys=True) + "\n")
    coverage["output_assets_sha256"] = sha(assets_path)
    coverage_path.write_text(json.dumps(coverage, indent=2, sort_keys=True) + "\n")
    pointer["coverage_sha256"] = sha(coverage_path)
    pointer_path.write_text(json.dumps(pointer, indent=2, sort_keys=True) + "\n")
    from scripts.local_screening_view import load_view
    load_view(ROOT)
    return [str(p.relative_to(ROOT)) for p in (assets_path, coverage_path, pointer_path)]


def refresh(check=False, checkpoint=None, batch_size=1):
    if batch_size < 1:
        raise ValueError("Batch size must be positive")
    # A redraw must not silently repair a previously invalid release chain.
    if (ROOT / "data/local_screening_active.json").exists():
        from scripts.local_screening_view import load_view
        load_view(ROOT)
    jobs, inputs, manifests = plan()
    renderer_signature = render_signature()
    print(json.dumps({"forest_pdfs": len(jobs), "summary_roots": len(manifests),
                      "source_workbooks": len(inputs), "check_only": check}), flush=True)
    if check:
        return
    audit_root = ROOT / "data/summary_pi_visibility_2026-09-27"
    audit_root.mkdir(parents=True, exist_ok=True)
    before = {str(job["target"].relative_to(ROOT)): sha(job["target"]) for job in jobs}
    before.update({str(path.relative_to(ROOT)): sha(path) for path in manifests})
    outputs, reused = {}, {}
    checkpoint_renders = load_checkpoint(checkpoint, inputs)
    resumed = 0
    with tempfile.TemporaryDirectory(prefix="summary-pi-") as temporary:
        temporary = Path(temporary)
        batch = None
        if batch_size > 1:
            from matplotlib.figure import Figure
            from unittest.mock import patch
            from scripts.shared_pdf_batch import SharedPdfBatch
            batch = SharedPdfBatch(Figure.savefig)
        def flush_batch():
            if batch is not None:
                for completed in batch.flush():
                    outputs[str(completed.relative_to(temporary))] = sha(completed)
        for index, job in enumerate(jobs, 1):
            target = job["target"]
            staged = temporary / target.relative_to(ROOT)
            staged.parent.mkdir(parents=True, exist_ok=True)
            identity = job_identity(job)
            if identity in reused:
                if not reused[identity].is_file():
                    flush_batch()
                shutil.copy2(reused[identity], staged)
            elif identity in checkpoint_renders:
                shutil.copy2(checkpoint_renders[identity]["path"], staged)
                reused[identity] = staged
                resumed += 1
            else:
                if hasattr(plots, "SUBEXPOSURE_MODE"):
                    plots.SUBEXPOSURE_MODE = job["mode"]
                if batch is None:
                    count = plots.forest_plot(staged, job["rows"], job["disease"], job["direction"],
                                              job["dietary"], job["locale"])
                else:
                    pending_before = batch.pending_count
                    with patch.object(Figure, "savefig", lambda fig, path, *a, **kw: batch.add_page(fig, path, *a, **kw)):
                        count = plots.forest_plot(staged, job["rows"], job["disease"], job["direction"],
                                                  job["dietary"], job["locale"])
                    if batch.pending_count != pending_before + 1:
                        raise ValueError("Renderer did not emit exactly one PDF page")
                if count != job["count"] or (batch is None and not staged.is_file()):
                    raise ValueError("Plot membership changed while rendering")
                reused[identity] = staged
                if batch is not None and batch.pending_count >= batch_size:
                    flush_batch()
            if staged.is_file():
                outputs[str(target.relative_to(ROOT))] = sha(staged)
            if index % 50 == 0:
                print(f"{ROOT.name}: {len(outputs)}/{len(jobs)} complete summary PDFs", flush=True)
        flush_batch()
        if set(outputs) != {str(job["target"].relative_to(ROOT)) for job in jobs}:
            raise ValueError("Incomplete PDF export batch")
        if render_signature() != renderer_signature:
            raise ValueError("Renderer changed during export")
        if any(sha(ROOT / name) != digest for name, digest in inputs.items()):
            raise ValueError("Saved numerical source changed")
        for name in outputs:
            os.replace(temporary / name, ROOT / name)
    for path, (manifest, details) in manifests.items():
        manifest["forest_rendering"] = {
            "style": STYLE, "rendered_at": datetime.now(timezone.utc).isoformat(),
            "numerical_source": "unchanged saved summary workbooks",
            "prediction_interval": "saved finite positive ordered bounds; dashed line below CI; capped axes use truncation arrows",
            "artifact_sha256": {
                filename: outputs[str((path.parent / filename).relative_to(ROOT))]
                for scope in manifest["scopes"].values()
                for name, entry in scope["plots"].items()
                if name.startswith("forest-") and entry.get("available")
                for filename in entry["locales"].values()
            },
        }
        path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n")
    changed = {**outputs, **{str(path.relative_to(ROOT)): sha(path) for path in manifests}}
    integrity_paths = seal_active_view(changed)
    audit = {
        "style": STYLE, "source_workbook_sha256": inputs,
        "scientific_inputs_unchanged": all(sha(ROOT / name) == digest for name, digest in inputs.items()),
        "repooling_performed": False, "workbook_writes": False,
        "forest_pdfs": len(jobs), "unique_renders": len(reused),
        "resumed_complete_renders": resumed,
        "checkpoint_sha256": sha(checkpoint) if checkpoint else None,
        "renderer_sha256": renderer_signature,
        "pdf_batch_size": batch_size,
        "batch_helper_sha256": sha(ROOT / "scripts/shared_pdf_batch.py") if batch_size > 1 else None,
        "summary_roots": {str(path.relative_to(ROOT)): details for path, (_, details) in manifests.items()},
        "before_sha256": before, "after_sha256": {**changed, **{name: sha(ROOT / name) for name in integrity_paths}},
    }
    (audit_root / "render_audit.json").write_text(json.dumps(audit, indent=2, ensure_ascii=False) + "\n")
    print(f"{ROOT.name}: finished {len(jobs)} summary PDFs; source workbooks unchanged.", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--checkpoint", type=Path, help="Resume only hash-verified PDFs with identical saved rows and renderer")
    parser.add_argument("--batch-size", type=int, default=1, help="Optional shared-font PDF batch size; requires PyMuPDF")
    args = parser.parse_args()
    refresh(args.check, args.checkpoint, args.batch_size)
