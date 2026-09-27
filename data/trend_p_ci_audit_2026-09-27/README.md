# Trend-p CI and screening-scope audit — 2026-09-27

No confirmed p-for-trend-derived CI required correction in the audited current evidence or served result modes. Directly reported CIs remain intact. No saved screening decision was reversed, and no pooled result was rebuilt. Source and result hashes remain unchanged.

One ambiguous publication, PMID 14717057, remains unchanged. Its excerpt labels p=0.05 and p=0.017 as trend tests for dihomo-gamma-linolenic acid, but labels the selected arachidonic-acid p=0.016 only as ‘p’. The audit does not infer that these are the same test. All eight cancer-worded cardiovascular exclusions concern cancer-only results without a cardiovascular outcome.

`audit.json` records the exact source/result inventory and hashes, linked source excerpts, old/new fields, preserved and ambiguous findings, and screening rationale. `nested_projection_check.json` independently tests projected effect and CI copies against their saved extraction, with no confirmed additional hit. `validation.json` records focused tests, source preservation and implementation hashes. Heart's older first-stage digest fixture failure is recorded separately and predates these changes.

The future-completion guard reads saved effect/p/uncertainty excerpts before existing-CI or inverted-record shortcuts. It blocks trend-based inversion while retaining independent reported intervals and the original effect/p values. The audit can be regenerated offline with `python scripts/audit_trend_ci_sources.py`; it writes only this audit report and imports no application runner.
