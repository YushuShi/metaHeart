import copy
import json
from pathlib import Path

import pytest

from automation.monthly_ui import (
    UIRefreshError, _accepted_delta, _bound, _profiles, append_rows, refresh_ui,
)


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value))


def study(pmid, **updates):
    return {"PMID": str(pmid), "Effect ID": f"effect-{pmid}", "Direct Exposure": "Fiber",
            "Effect Type": "RR", "Effect Size": 0.8, "Lower CI": 0.7, "Upper CI": 0.9,
            "Sample Size": 1000, "Cases": 100, "Quality Score": "Good", **updates}


def test_append_retains_pending_history_and_deduplicates_replays():
    pending = study(1, manual_review_pending=True, policy_poolable=False,
                    human_decision={"status": "pending", "reason": "Original adjudication"})
    original = copy.deepcopy(pending)
    result, added = append_rows([pending], [study(2), study(2)])
    assert result == [original, study(2)]
    assert pending == original
    assert added == [study(2)]
    replay, added = append_rows(result, [study(2)])
    assert replay == result and not added


def test_conflicting_stable_id_is_never_silently_replaced():
    original = study(1)
    with pytest.raises(UIRefreshError, match="changed estimate"):
        append_rows([original], [study(1, **{"Effect Size": 0.85})])
    assert original["Effect Size"] == 0.8


def test_legacy_id_upgrade_cannot_duplicate_evidence():
    old = study(1)
    del old["Effect ID"]
    rows, added = append_rows([old], [study(1)])
    assert rows == [old] and added == []
    with pytest.raises(UIRefreshError, match="Legacy"):
        append_rows([old], [study(1, **{"Effect Size": 0.9})])


def fixture(tmp_path):
    repo = tmp_path / "repo"
    run = repo / "data/monthly_updates/2026-09"
    run.mkdir(parents=True)
    save(repo / "automation/monthly_config.json", {"ui_refresh": {
        "cache_roots": ["combined/Cached_results"],
        "summary_pairs": [{"cache_root": "combined/Cached_results", "plot_root": "combined/Plot"}],
    }})
    (repo / "app.py").write_text("# Synthetic saved UI\n")
    (repo / "meta_analysis.py").write_text('''
def perform_meta_analysis(frame, disease, exposure, **kwargs):
    return {"success": True, "headline": {"n_studies": len(frame)},
            "summary_html": "Updated from the exact accepted study rows"}
''')
    (repo / "scripts").mkdir()
    (repo / "scripts/__init__.py").write_text("")
    (repo / "scripts/build_summary_plots.py").write_text('''
import json
def build(cache, plot):
    plot.mkdir(parents=True, exist_ok=True)
    rows = sum(len(json.loads(path.read_text())["studies"]) for path in cache.glob("*/*_true_all.json"))
    result = {"scopes": {"Cancer": {"studies": rows}}}
    (plot / "summary_manifest.json").write_text(json.dumps(result))
    return result
''')
    payload = {"exposure": "Fiber", "cancer": "Cancer", "outcome": "Incidence",
               "canonical_track": "combined", "combined_projection": {"build_id": "saved-history"},
               "studies": [study(1, manual_review_pending=True, policy_poolable=False)]}
    for suffix in ("all", "core"):
        save(repo / f"combined/Cached_results/fiber/cancer_incidence_true_{suffix}.json", payload)
    save(repo / "Cached_results/fiber/cancer_incidence_true_all.json",
         {**payload, "canonical_track": "chatgpt", "studies": [study(2), study(3)]})
    save(run / "final_screening.json", {"results": [
        {"pmid": str(pmid), "exposure": "Fiber", "cancer": "Cancer",
         "context_id": f"{pmid}|Fiber|Cancer", "final_status": "INCLUDE_META"} for pmid in (2, 3)]})
    save(run / "applied_changes.json", {"changes": [{"exposure": "Fiber", "cancer": "Cancer",
         "status": "updated", "added_pmids": ["2", "3"]}]})
    return repo, run


def test_only_native_applied_unblocked_contexts_enter_delta(tmp_path):
    repo, run = fixture(tmp_path)
    before = (run / "final_screening.json").read_bytes()
    delta = _accepted_delta(repo, run, {"3|Fiber|Cancer"})
    assert [row["PMID"] for rows in delta.values() for row in rows] == ["2"]
    assert (run / "final_screening.json").read_bytes() == before


def test_public_refresh_updates_served_cache_and_summary_not_screening(tmp_path):
    repo, run = fixture(tmp_path)
    screen_before = (run / "final_screening.json").read_bytes()
    source_before = (repo / "Cached_results/fiber/cancer_incidence_true_all.json").read_bytes()
    report = refresh_ui(repo, run, ["3|Fiber|Cancer"])
    cache = json.loads((repo / "combined/Cached_results/fiber/cancer_incidence_true_all.json").read_text())
    assert [row["PMID"] for row in cache["studies"]] == ["1", "2"]
    assert cache["studies"][0]["manual_review_pending"] is True
    assert cache["studies"][0]["policy_poolable"] is False
    assert cache["combined_projection"]["build_id"] == "saved-history"
    assert "combined/Plot/summary_manifest.json" in report["changed_paths"]
    assert report["status"] == "refreshed"
    assert json.loads((repo / "combined/Plot/summary_manifest.json").read_text())["scopes"]["Cancer"]["studies"] == 2
    assert (run / "final_screening.json").read_bytes() == screen_before
    assert (repo / "Cached_results/fiber/cancer_incidence_true_all.json").read_bytes() == source_before
    assert refresh_ui(repo, run, ["3|Fiber|Cancer"])["status"] == "already_current"


def test_changed_historical_estimate_blocks_publication(tmp_path):
    repo, run = fixture(tmp_path)
    path = repo / "combined/Cached_results/fiber/cancer_incidence_true_all.json"
    payload = json.loads(path.read_text())
    payload["studies"].append(study(2, **{"Effect Size": 0.95}))
    save(path, payload)
    before = path.read_bytes()
    with pytest.raises(UIRefreshError, match="do not publish"):
        refresh_ui(repo, run, ["3|Fiber|Cancer"])
    assert path.read_bytes() == before
    assert json.loads((run / "ui_refresh_manifest.json").read_text())["status"] == "failed"


def test_config_cannot_target_immutable_snapshots_or_escape_repository(tmp_path):
    for target in ("../outside", "sources/metaPee/Cached_results", "combined/_history/old"):
        with pytest.raises(UIRefreshError):
            _bound(tmp_path, target)


def test_specialized_survival_layout_never_uses_incidence_fallback(tmp_path):
    (tmp_path / "survival_app.py").write_text("# Saved survival viewer")
    with pytest.raises(UIRefreshError, match="Survival UI"):
        _profiles(tmp_path)


def test_failed_refresh_restores_selected_view_and_pointer(tmp_path, monkeypatch):
    from types import SimpleNamespace
    import automation.monthly_ui as ui
    repo = tmp_path / 'repo'
    run = repo / 'data/monthly_updates/current'
    run.mkdir(parents=True)
    selected = repo / 'data/local_screening_views/test-view'
    selected.mkdir(parents=True)
    source = selected / 'saved.json'
    source.write_text('original source bytes')
    pointer = repo / 'data/local_screening_active.json'
    pointer.write_text(json.dumps({'schema_version': 1, 'view_id': 'test-view'}))
    original_pointer = pointer.read_bytes()
    def fail(*args, **kwargs):
        source.write_text('unfinished refresh')
        (selected / 'partial.pdf').write_bytes(b'partial')
        pointer.write_text('{}')
        return SimpleNamespace(returncode=1, stdout='', stderr='forced rendering failure')
    monkeypatch.setattr(ui.subprocess, 'run', fail)
    with pytest.raises(UIRefreshError, match='do not publish'):
        ui.refresh_ui(repo, run, [])
    assert source.read_text() == 'original source bytes'
    assert not (selected / 'partial.pdf').exists()
    assert pointer.read_bytes() == original_pointer
