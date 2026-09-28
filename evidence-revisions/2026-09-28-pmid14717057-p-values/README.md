# PMID 14717057: human adjudication of p-value semantics

The user adjudicated all four reported p values as exact two-sided tests of the paired highest-versus-lowest quintile contrast. The user considers the DGLA trend wording a typographical error. This is an explicit study-specific human decision, not an independently verified publisher correction.

The [PubMed abstract](https://pubmed.ncbi.nlm.nih.gov/14717057/) still labels the DGLA values .05/.017 as **p for trend**, and labels the AA values .016/.024 as **p** without a test type. The saved verbatim effect excerpt remains unchanged in the source records, effective extractions, and decision registry. Publisher [full text](https://www.sciencedirect.com/science/article/pii/S0939475303800297) and [PDF](https://www.nmcd-journal.com/article/S0939-4753%2803%2980029-7/pdf) requests returned HTTP 403 on 28 September 2026. No full text was inspected.

| Exposure | Fraction | Reported RR | Paired p | Role in current release |
|---|---|---:|---:|---|
| Arachidonic acid | CE | 0.59 | .016 | Existing selected estimate; CI unchanged |
| Arachidonic acid | PL | 0.65 | .024 | Recorded alternative from the same cohort |
| Dihomo-gamma-linolenic acid | CE | 1.31 | .05 | Existing selected estimate; uncertainty hold resolved |
| Dihomo-gamma-linolenic acid | PL | 1.44 | .017 | Recorded alternative from the same cohort |

The selected CE DGLA standard error is `abs(log(1.31)) / Phi^-1(1-.05/2) = 0.13777147914094334`; its imputed 95% Wald interval is **1.0000–1.7161**. It is explicitly derived under the human decision, not a directly reported CI. AA retains RR .59 and CI .38407012022661824–.9063449137740933. Existing N=3,591, cases=282, quality, effect values and study/source identities are preserved.

Only the two exact preexisting selected source contexts and their materialized copies can receive the override. Changed source records, conflicting pairs, other PMIDs, new review holds and inverted bundles fail closed. The ordinary trend guard remains active and still detects the published DGLA wording. It exempts only a validated receipt bound to the decision file and actual effect, p, disease, exposure, sample size and source excerpt.

The source screening packets and historical reconciliation receipts remain unchanged. The effective-record overlay is replayed after source validation, before pooling holds; saved-row projection replays the same decision before existing population election. CE remains the selected fraction, PL is not added as another study, and AA remains the selected source in omega-6/PUFA parent analyses. Existing disease-ancestor exclusions remain in force.

## Release scope

- 40 authoritative active cache files contain 56 affected row copies. Only the six canonical/No/Yes, all/core DGLA–CHD variants gain a numerical result, with exactly one eligible study.
- Two combined CHD summary workbooks gain one DGLA row. All 160 unrelated result rows, other tabs, styles and panes are preserved. Only the data sheet and its workbook-level filter range change; eight other OOXML parts per workbook remain byte-identical. All 1,804 final cells pass verification.
- Summary forests require two studies, effect diagnostics three and Egger diagnostics ten. The new single-study result changes none of their plotted inputs. All existing multilingual summary figures, including the recent prediction-interval presentation, are retained byte-for-byte.
- The existing per-analysis renderer creates the DGLA forest/funnel PNGs in the canonical, No and Yes namespaces. No prediction interval is manufactured for a single study.
- PRISMA reads the updated selected cache. Screening remains explicitly incomplete; the change concerns quantitative eligibility, not retrieval or screening counts.
- The output asset inventory, screening coverage and active pointer are resealed after exact workbook content and asset allowlist checks.

## Reproduction and evidence

`data/curator_p_value_adjudications.json` is the operational authority. `selected_source_records_before.json` preserves the two selected contexts from each saved track; `artifacts_before.json` binds the original 12,120 tracked result/data/figure artifacts. `plan.json` records every before/after row and the targeted numerical scope. `cache_refresh.json`, `workbook_payload.json`, the workbook verification/preservation receipts, `seal_verification.json` and the final verification report bind the released outputs.

Run `scripts/apply_pmid14717057_adjudication.py --phase plan` against the original valid release, then `--phase caches` and `--phase summary-payload`. Use `scripts/update_pmid14717057_workbooks.mjs` with the approved Artifact Tool runtime to preview and author the two workbooks in local staging. `scripts/preserve_pmid14717057_workbooks.py` preserves all unrelated native package features while publishing those authored values. Finally run the installer with `--phase seal` and the focused tests. No model calls or re-screening are used.

## Final verification

The release verifier passed 71 served-output checks (eight analyses, two workbook downloads, 60 PDF downloads across five languages and both exposure modes, and the selection page). PRISMA records 51 initially screened, 19 passing initial screening, two saved reports, one pooled and one retained but unpooled; detailed screening remains explicitly incomplete.

Of 12,120 protected preexisting artifacts, 12,073 retain identical bytes; the 47 changed existing artifacts are the 40 targeted caches, two workbooks, two summary manifests and three integrity-chain files. All 720 preexisting summary figures, including 410 forest PDFs, remain byte-identical. Six new analysis PNGs and one view receipt are included.

All 53 directly relevant tests passed, including 36 new adjudication tests. An additional broader run had 64 passes and two preexisting stale assertions (first-screen digest fixture and an old server-rendered summary-link expectation); unchanged baseline inputs and details are recorded in `test_verification.json`. Independent review verified all 40 caches, all three source packet hashes, and both native workbook packages.
