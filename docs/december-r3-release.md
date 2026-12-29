# December 2026 journal review

The December 28 review is applied to the evidence snapshot from commit
`121d588e`. The directory keeps its historical name because other release
receipts reference it. The active pointer, coverage timestamp, asset hashes,
review ledger and default estimates identify the new release.

## Coverage

One context identifies a PMID, an exposure and an outcome. The 1,503 contexts
with paired Haiku and Luna reviews cover 959 papers. The earlier review
contains 228 contexts, with 51 also in the December set. Each of the 1,680
distinct contexts has one disposition in `r3_2026-12-28.json`, covering 1,074
papers. The 134 R3 contexts without a review pair are outside the paired set.
Some had an earlier decision. This release leaves the original R1 campaign
counts intact and continues to report incomplete screening.

| Decision before population and cohort selection | Contexts |
| --- | ---: |
| Eligible estimate available | 939 |
| Excluded | 457 |
| Display only | 228 |
| Evidence or operational hold | 53 |
| Original provisional ChatGPT decisions | 3 |

Two of the three original provisional decisions supply candidate estimates.
The third excludes the caffeine and heart failure comparison. The original
September evidence receipt remains in `pre_r3_screening_coverage.json`.

Of 46 contexts with internal reporting conflicts, nine needed a provisional
choice. These use the latest available ChatGPT result, with Luna for the four
paired contexts and the retained ChatGPT decision for five earlier ones.
Six contribute to the default analysis. PMID 18593800 is displaced by
40373540 from the ATTICA cohort. PMID 35886483 lacks an eligible numerical
estimate for dairy. The coefficient for PMID 23606784 concerns coronary heart
disease and cannot be used for total cardiovascular disease. The ledger keeps
conflict notes even for excluded articles.

## Calculation and verification

The ledger stores each estimate in its reported orientation. The mapper
inverts a reversed comparison once and exchanges the interval limits. The
review includes verified male and female estimates from comparable models.
The overall estimate has priority for Both. Matched male and female strata
use equal population shares and available sex-specific baseline risks, with
an arithmetic mean when risks are unavailable. Male and Female requests
exclude the opposite sex. Named cohort overlap is checked again after each
selection. Unidentified cohorts can still overlap.

An unknown analysis N can remain blank. The review revisited earlier
denominator restrictions separately from clinical and source restrictions.
Reported uncertainty has priority. A reconstructed interval requires an
exact, matching two-sided Wald test. A previously inferred test without
that support does not supply a confidence interval.

The two `r3_2026-12-28_pooled_*.json` files record the default Both analysis,
beginning at age 60 for ten years, with and without related exposures. They
include single-study results. Each result is traceable to its source cache
hash, row numbers, effect IDs and cohort selection. Interactive figures and
workbooks use the same current records. Historical plots remain archived.
The reviewed journal report for PMID 36100703 supersedes its preprint.

To replay, use a clean checkout of the base evidence with this release's
analysis code. Supply the published ledger as a separate input. Pass the UTC
timestamp from the published coverage to reproduce the receipt.

```sh
python scripts/publish_december_r3.py /path/to/r3_2026-12-28.json --timestamp 2026-12-29T05:17:27.399844+00:00
python scripts/verify_preprint_live_release.py --refresh
python sample_size_defaults.py --force
python -m pytest tests/test_december_r3_release.py tests/test_provisional_chatgpt.py tests/test_study_selection.py
python scripts/audit_pooling_cohorts.py --sex all
```

Run the cohort audit for both measurement settings and both hierarchy modes.
The sample-size source revision must identify the staged release tree excluding
the default bundle itself. The Git commit trailer records the final bundle hash.
Raw reviewer packets, article files, account data and browser material stay local.
