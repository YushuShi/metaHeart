# MetaHeart

The **Minimum cases** control defaults to **0** (no case-count cutoff). A positive
cutoff uses reported cases, or a labelled estimate of `round(N × selected baseline
risk)` when cases are unreported. Estimates update with the applicable sex,
race/ethnicity, starting-age and observation-period settings. Missing N or an
unavailable baseline leaves the estimate unknown; a cutoff of 0 still passes the
case-count filter. Other study eligibility rules continue to apply. Visitor
estimates do not overwrite reported counts or saved evidence caches.

MetaHeart is a cardiovascular-disease nutrition evidence platform. It searches
and screens human epidemiologic evidence for nutritional exposures, converts
eligible ratio measures to a common relative-risk scale, performs
random-effects meta-analysis, and serves audited saved results through a
multilingual Flask application.

## Disease and exposure scope

The disease registry is [`CVDcombined.csv`](CVDcombined.csv). Its 16 selectable
endpoints, shown in their automatic evidence-roll-up hierarchy, are:

```text
Cardiovascular disease
├── Atherosclerotic cardiovascular disease
├── Coronary heart disease
│   └── Myocardial infarction
│       ├── Non-ST elevation myocardial infarction
│       └── ST-elevation myocardial infarction
├── Stroke
│   ├── Ischemic stroke
│   └── Hemorrhagic stroke
├── Heart failure
│   ├── Heart failure with reduced ejection fraction
│   └── Heart failure with preserved ejection fraction
├── Atrial fibrillation
├── Peripheral artery disease
├── Valvular heart disease (virtual; not selectable or searched)
│   └── Aortic stenosis
└── Venous thromboembolism
```

Evidence accepted for a narrower endpoint is counted transitively in each
explicit ancestor: for example, NSTEMI evidence also counts toward myocardial
infarction, coronary heart disease, and cardiovascular disease. Direct and
inherited copies of the same evidence are deduplicated in a broader scope.
ASCVD is an overlapping composite sibling in the supplied hierarchy, so CHD,
MI, ischemic stroke, and PAD evidence is not inferred into ASCVD. Valvular
heart disease is a conceptual node used only for Aortic-stenosis roll-up; it is
not a seventeenth website endpoint.

Monthly discovery uses an endpoint-specific PubMed query for every registry
row. An import-time invariant prevents the query keys and CSV registry from
drifting apart. The default `combined` exposure catalog is the collision-checked
union of `data/synonyms_cache.json`, `data/additionalExposure.json`, and
`data/additionalExposureV2.json`. Its 446 exposures produce 7,136 directly
searched exposure/disease contexts. Species-level bacterial exposures include
both spaced and compact genus-initial aliases (for example, `A. muciniphila`
and `A.muciniphila`). `Diet pill` and `Diet pills` are explicitly excluded.

## Effect-measure harmonization

The interactive evidence tool uses **Settings** to select sex (overall, male,
female), starting age (30–80), and observation period (5–30 years), in five-year
steps with intervals ending by age 90. Defaults are overall, age 60, and 10 years.
The five primary IHME-backed scopes (CVD, CHD, stroke, ischemic stroke and PAD) use
[`metaHeart_IHME_2023_rate_based_cumulative_incidence.csv`](metaHeart_IHME_2023_rate_based_cumulative_incidence.csv).
The other eleven scopes are matched to
[`metaHeart_additional_11_diseases_age_window_incidence.csv`](metaHeart_additional_11_diseases_age_window_incidence.csv).
Values are cumulative probabilities over the selected interval. The supplied
age-window percentages are used directly, without annualizing or extrapolating.
The overall column is used directly, without averaging male and female values.

**Hemorrhagic stroke** uses the sum of intracerebral and subarachnoid hemorrhage
cumulative-incidence percentages from the IHME table, matched on sex,
starting age and observation period. This overrides the hemorrhagic-stroke rows
in the additional table. Both component values and source rows are retained in
the API response. For men starting at 60 over 10 years, the result is
0.319126% + 0.109863% = **0.428989%**.

Unsupported combinations remain unavailable. Heart failure and VTE have male
and female estimates but no overall estimate. ASCVD, NSTEMI and STEMI have only
overall estimates. HFrEF and HFpEF have only overall estimates beginning at age
65; aortic stenosis has overall and sex-specific estimates beginning at age 65;
atrial fibrillation begins at age 45. Settings explains the selected source and
available combinations. A manual cumulative risk can also be entered.

The additional estimates were derived from published age-specific rates using
piecewise-constant hazards across the observation window. Their source
populations, periods and endpoint definitions differ, and they do not add a
competing-mortality adjustment. The aortic-stenosis source covers severe,
clinically recognized disease requiring hospitalization or intervention.
Source methods and limitations accompany each lookup. The derivation notes and
complete citations are in
[`metaHeart_additional_11_diseases_incidence_sources.tex`](metaHeart_additional_11_diseases_incidence_sources.tex)
and [`metaHeart_incidence_sources.bib`](metaHeart_incidence_sources.bib); API
records also include a citation and a direct publication or data-source URL.

The selected reference population is used for OR/HR/IRR-to-RR conversion and
sample-size planning and missing-case estimation. The optional minimum-case
filter uses those estimates when reported counts are absent. `/analyze` and `/reanalyze` accept
an `analysis_settings` object and recompute from the original study ratios.
**Aortic stenosis uses HR = RR = OR under the rare-event approximation.** Its
point estimates and confidence limits are pooled unchanged, and switching the
pooled display between HR, RR and OR retains the same values. This allows
pooling even when the selected window lacks a baseline. Estimated case counts
and sample-size calculations still require an available baseline; IRR retains
its usual baseline-dependent conversion and is excluded from pooling when the
baseline is missing or zero.

Reported RRs remain eligible without a reference risk. Other conversions
require a matching baseline or the aortic-stenosis exception above. The default
is both sexes, starting at age 60 with ten years of observation. The supplied
cardiovascular incidence tables cover 11 of 16 outcomes for this default.
Settings persist in the browser. `/api/incidence-catalog` exposes the lookup
catalog, `/api/incidence` returns the selected risk and provenance, and
`/api/incidence-source` serves the primary IHME CSV. Use `?source=additional`
for the additional table.

## Selecting estimates

Eligibility and analysis filters apply before cohort selection. Each pool uses
the latest eligible publication per identified cohort. Incomplete or tied
dates use available date information, estimate priority and stable identifiers.
The selection audit identifies these ties. Missing or ambiguous cohort identities
can leave residual overlap. A title or sample size alone cannot establish a match.
Run `python scripts/audit_pooling_cohorts.py --sex all --details` to inspect the
retained and excluded records for the selected release.

For Male and Female, a matching estimate takes precedence over a combined
estimate, followed by an estimate with unspecified sex. The opposite sex is
excluded. Both prefers the reported overall estimate and retains single-sex
studies. When a paper supplies only comparable independent male and female
strata, each represents half the population. Weights are proportional to their
baseline risks, using the study's risks first, then matching interval risks.
Without both risks the estimate is the arithmetic mean on their shared ratio
scale. With both risks, convert to RR within each stratum before weighting.
The 95% CI uses the delta method for independent strata with fixed weights.
Incompatible strata are flagged and withheld from a joint calculation.

Within a population, prefer the direct exposure, the highest versus lowest
eligible categories and the most fully adjusted estimate. Effect magnitude and
statistical significance never determine this preference. Reported confidence
intervals take precedence. When both bounds are missing, an exact two-sided
Wald P value for the same coefficient can supply a labelled 95% CI on the log
ratio scale. A missing sample size alone does not exclude a study. Incomplete
sample totals are left blank. Other eligibility decisions and manual holds
remain in force.

## Provisional review decisions

The 28 December 2026 [review receipt](data/provisional_chatgpt_receipt.json)
accounts for 279 historical manual-review contexts. The [decision list](data/provisional_chatgpt.json)
identifies two ChatGPT estimates for temporary use and one exclusion. The reader
matches the exact review receipt, estimate, quality and previous hold before
applying the decision to a copy. A revised source or new hold invalidates this
match. The website and downloads identify the provisional estimates. Inherited
outcome restrictions and cohort selection still apply.

For the optional reviewed-preprint view, run
`python scripts/verify_preprint_live_release.py`. This checks the reviewed
inputs and their live analysis and verifies the original sealed files as an
archive. The active website renders summaries from the selected evidence.

## Summary across CVDs

`/summary-across-cvds` presents an exposure-by-CVD dot matrix. The disease
Summary page, its PDFs and its workbooks use the same request-time calculations
from the selected evidence view. Historical release assets are preserved.
Both pages offer combined evidence and **Dietary intake or supplement** views.
The latter covers food, beverages, supplements and total intake. Measurements
in human biospecimens are separate. Classification uses the saved evidence for
the measured exposure in each estimate. Unclear measurements remain available
in the combined view.

Each dot requires a directional RR with a valid 95% CI, at least two selected
estimates and a verified contributing study count. Color indicates direction
and whether the interval excludes 1. Dot area scales logarithmically with
distinct PMIDs and is capped at 100 studies. CVD columns require at least three
eligible exposures in the combined matrix. Those columns and the union of
exposure rows stay fixed when switching views. Numeric downloads include
neutral effects and cells omitted from the plot.

The JSON API and CSV/JSON downloads are served from
`/api/summary-across-cvds` and `/summary-across-cvds/downloads/<format>`.
Localized SVG and paginated PDF plot exports are available from
`/summary-across-cvds/plots/<dataset>.<format>`. Every endpoint accepts the same
baseline-setting query fields and serves the same settings-specific snapshot.
JSON and CSV include normalized settings, disease-specific baseline provenance,
source-cache hashes, and exact source-record numbers. The invariant record
selection is cached in memory and invalidated when its manifest, exposure
taxonomy, review exclusions, or corresponding `Subexposure_views/yes` or
`Subexposure_views/no` evidence cache changes.

## Evidence screening

Each immutable PubMed candidate packet is screened by the ChatGPT canonical
track:

| Round | Purpose | Model |
| --- | --- | --- |
| 1 | Lenient, high-recall title/abstract/MeSH screen | `gpt-5.6-luna` |
| 2 | Careful eligibility screen, JBI appraisal, and extraction | `gpt-5.6-sol` |
| 3 | Conditional PMC full-text review | `gpt-5.6-luna` |

Round three runs only for an included context with usable PMCID text when JBI
is Fair or a required quantitative field remains missing or invalid after Wald
completion. Pooling requires total sample size, a ratio effect and its confidence
interval (reported or computed from an exact two-sided p value), and Moderate or
Good JBI. Case counts, units/scale, adjustment model, subgroup/stratum, direct
measurement and exposure classification may be unavailable. Missing cases are
estimated in the live app from total N and the selected cumulative incidence,
labelled as estimated. The supplied table has no race-specific breakdown.
Unstated directions default to higher versus lower or yes versus no and are
labeled as imputed in the app and exports.

Round two records gender as exactly `male`, `female`, `mixed`, or `NA`, and
records ethnicity when the article supplies field-specific evidence. If Sol
cannot find either demographic field, it remains `NA`. Round three preserves
the round-two demographic values and cannot infer or overwrite them.

The pre-full-text report contains preliminary round-one and round-two
exclusions. Finalization replaces it with the canonical Luna-R1, Sol-R2, and
conditional-Luna-R3 exclusion ledger. Every excluded record retains its PMID
and one-sentence reason. Included quantitative fields retain original-article
excerpts, URLs, and source locations. ChatGPT is canonical for saved web
results. DeepSeek validation remains pending until the required Cornell models
are available and never writes the evidence cache.

## Monthly workflow

Run the previous calendar month's end-to-end workflow with:

```bash
python scripts/monthly_evidence_update.py \
  --previous-month \
  --stage all \
  --report-dir data/monthly_reports \
  --monthly-report-subdir
```

The pipeline supports stage-level resumability and a no-lower-date historical
mode. Repeating an all-history run reuses compatible Luna-R1 and Sol-R2
checkpoints and resumes any missing or model-stale conditional Luna-R3 work.
See [MONTHLY_UPDATE.md](MONTHLY_UPDATE.md) and
[docs/monthly-evidence-workflow.md](docs/monthly-evidence-workflow.md) for the
artifact and lineage contracts.

The repository-root `cost.txt` tracks gateway-reported usage and estimated
Luna/Sol public-list-price cost by exposure. Cornell's billed institutional
price may differ.

## Local setup

Requires Python 3.12 or newer.

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python app.py
```

Open `http://127.0.0.1:5005`.

Each meta-analysis repository uses a distinct default local port so multiple apps
can run together. Use the address printed at startup. Setting `PORT` overrides
this default; choose an unused port.

The application loads the reviewed snapshot selected by
`data/local_screening_active.json`, including its precomputed subexposure modes,
plots, and workbooks. Every asset is checked against its saved SHA-256 digest at
startup. The active deployment snapshot contains ordinary Git files and does not
depend on Git LFS. Archived research packets elsewhere in the repository may use
Git LFS; run `git lfs install && git lfs pull` only when those audit artifacts are
needed. With no active selection, the app uses `Cached_results/` and `Plot/`.

The brick-red interface follows the latest metaFemina layout, with language
selection, Analysis settings, forest-plot downloads, study review, and summaries.
The reviewed snapshot remains explicitly incomplete. See
[UI publication notes](docs/ui-publication-2026-09-15.md) for evidence coverage,
published files, and the current monthly-refresh limitation.

For local PubMed discovery and screening, keep the following entries in the
ignored `mykey.env` file. `python-dotenv` reads it directly; do not shell-source
it.

```text
NCBI_API_KEY=
NCBI_EMAIL=
Cornell_API_Key =
API_Base_URI =
```

GitHub Actions uses `NCBI_API_KEY`, `NCBI_EMAIL`, `CORNELL_API_KEY`, and
`CORNELL_API_BASE_URL`.

## Tests

```bash
pip install pytest jsonschema
python -m pytest tests -q
```

## Repository layout

```text
app.py                                  Flask web application
meta_analysis.py                        statistical pooling and plots
effect_measure.py                       registry-backed OR/HR/IRR-to-RR conversion
CVDcombined.csv                         disease hierarchy, aliases, and risk inputs
scripts/dual_screening.py               staged LLM screening and extraction
scripts/monthly_evidence_update.py      PubMed discovery, audit, and cache apply
scripts/build_summary_plots.py          cross-exposure summaries
Cached_results/                         generated cardiovascular evidence caches
Plot/                                   generated workbooks, PDFs, and UI manifest
data/                                   exposure catalogs and audit artifacts
static/ and templates/                  multilingual web interface
tests/                                  unit and regression tests
```

### PDF-only source rule for unfinished R3 (2026-09-06)

The conditional full-text runner in `scripts/dual_screening.py` requires an affirmative PDF-only availability statement from the exact official article before writing terminal `EXCLUDE` with code `R3-PDF-ONLY`. A verified PDF download, PDF link, short body, or failed XML/HTML validation is insufficient. A PDF fallback without positive proof remains unresolved and makes no model call. No publication-age cutoff is inferred.

`scripts/pdf_only_source_policy.py` verifies the expected PMID/PMCID and, when available, title against the official XML or HTML availability stub. The monthly source loader captures matching XML stubs before article extraction. Existing repair callers can supply `official_source_xml`, `official_source_html`, or a replayable `pdf_only_proof` in their prevalidated source. The frozen stub, checksum, identity, and affirmative statement are stored in `full_text/<PMCID>.pdf_only_proof.json` within the run, and retained in its source manifest. The proof is replayed at exclusion creation, checkpoint resume, and final validation. No source retrieval or model client is needed to reuse a valid cached proof.

Policy decisions retain the explicit source-format reason and zero model calls in resumable result shards and the final packet. Completed sealed model reviews are reused unchanged, including earlier reviews that used PDF text. Ordinary source failures remain blocked for retry. The monthly runner does not configure a model client for a policy-only run. Regression coverage is in `tests/test_pdf_only_r3_policy.py` and the existing `tests/test_dual_screening.py` suite.
