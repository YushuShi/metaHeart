# metaHeart repository instructions

## Saved results are release artifacts

The authoritative deployed snapshot is selected by
`data/local_screening_active.json` and stored in `data/local_screening_views/`;
both the pointer and the complete selected view are release artifacts. Other
published result roots are `Cached_results/`, `ClaudeGemini_results/` when
present, `combined/`, `Subexposure_results/` and `Subexposure_views/` when
present, `data/subexposure_views/` when present, `Plot/`, and generated plot
assets below `static/`. The active-run contents of `data/monthly_updates/`,
`data/monthly_reports/`, and `data/monthly_automation/` are durable release
evidence too.

If a task changes, adds, or deletes any published cache, result JSON, manifest,
plot, workbook, snapshot receipt, or release-evidence file, include every
corresponding artifact in the same commit and push as the producing code.
Before pushing, inspect both staged and unstaged changes. Force-add an ignored
file only after confirming it is the authoritative release copy. For
presentation-only work, verify relevant result payloads or hashes remain
unchanged.

Scratch artifacts include `.monthly-checkpoint/`, `tmp/`, bytecode and test
caches, logs, resumable progress files, interactive previews, retrieval caches,
and ad hoc untracked `outputs/` runs. Do not publish those wholesale. A tracked
`outputs/` audit with an explicit README or manifest is not scratch and must be
assessed on its own.
