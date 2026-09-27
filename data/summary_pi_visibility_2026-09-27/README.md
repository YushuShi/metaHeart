# Summary prediction interval visibility

This is a presentation-only refresh of the published summary forest PDFs in all five supported languages (English, Simplified Chinese, Traditional Chinese, Dutch, Korean), covering both currently selectable subexposure modes and their available dietary summaries. Historical offline roots are left unchanged; the shared renderer also supports future generation of those roots.

The planned active inventory is 410 PDFs from two currently selected mode roots and 46 unchanged saved workbooks. No summary PNG assets are declared by these views.

The previous renderer placed a thin prediction interval directly behind the confidence interval and pooled marker. The new renderer gives each estimable saved 95% prediction interval a separate dashed line below the confidence interval, with end caps. Axes account for those bounds within the established 0.05–20 ratio range; arrows identify intervals extending beyond the range. The translated caption explains the line and its availability.

Only saved finite, positive, ordered prediction interval bounds are drawn. Missing, nonfinite, nonpositive, or reversed bounds are omitted; no prediction interval is estimated or substituted. Existing summary forests are ratio/incidence summaries.

`python scripts/refresh_summary_prediction_intervals.py --check` validates the complete planned inventory against unchanged saved workbook rows and declared exposure counts. Running without `--check` redraws only the declared summary forest PDFs, updates display manifests, and verifies workbook hashes. It does not invoke pooling or write workbooks. Heart additionally checks every unrelated sealed-view asset before updating its integrity chain.

`render_audit.json` records the input workbook hashes, per-scope estimable PI counts, before/after output hashes, and publication manifest hashes. `protected_artifacts_before.json` is the starting tracked JSON/CSV/TSV/XLSX hash inventory. `verification.json` records its final comparison, with only presentation/integrity manifests permitted to change. Historical scientific audits remain historical receipts.

A resumed render accepts only complete PDFs with matching PDF checksums, exact row/scope/language/mode specifications, unchanged workbook checksums, and identical renderer/localization code.

Focused regressions cover exact resume identity, corrupted or stale checkpoint rejection, current UI mode coverage, coincident CI/PI visibility, valid and invalid saved bounds, clipped endpoints, axis expansion, unchanged row payloads, and all supported caption translations. Representative English, Chinese, Dutch, and Korean PDFs were rendered and visually checked for interval separation, cap/arrow visibility, and readable labels.

Validation: 12 focused tests and 8 parameterized subtests passed. The final artifact and numerical-preservation checks are recorded in `verification.json`.

The optional `--batch-size 10` export path requires PyMuPDF. It shares font embedding, restores the renderer’s effective PDF settings during finalization, and splits complete pages into the existing single-page files. Actual English and both Chinese forest exports matched standalone output in pixels, text, page dimensions, and font type; see `batch_export_equivalence.json`. Receipts are recorded only after complete batch flushes.
