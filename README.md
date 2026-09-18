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
Exact cumulative-incidence percentages come from
[`metaHeart_age_sex_cumulative_incidence_updated.csv`](metaHeart_age_sex_cumulative_incidence_updated.csv).
They are interval probabilities, not person-time incidence rates. The overall
column is used directly, without averaging male and female values.

The matching scopes are CVD, CHD (ischemic heart disease), stroke, ischemic
stroke, and PAD (lower-extremity PAD). The other eleven scopes show unavailable;
broader composites, narrower subtypes, and sums of subtype probabilities are
not substituted. An explicit manual cumulative risk can be entered in Settings.
The 16 evidence scopes remain unchanged.

The selected reference population is used for OR/HR/IRR-to-RR conversion and
sample-size planning and missing-case estimation. The optional minimum-case
filter uses those estimates when reported counts are absent. `/analyze` and `/reanalyze` accept
an `analysis_settings` object and recompute from the original study ratios.
Unavailable reference risks suppress converted pooled results while retaining
the study inventory. Settings persist in the browser; source records and saved
evidence are not rewritten. `/api/incidence-catalog`, `/api/incidence`, and
`/api/incidence-source` expose the catalog, exact lookup, and original CSV.

The saved summary plots and offline workflow retain the lifetime-risk protocol
below. Interactive API calls without settings use the default finite interval.

Eligible OR, HR, and IRR estimates are converted to RR using the disease's
lifetime incidence in the CSV registry. A male- or female-only study uses the
matching gender-specific risk when it is available and otherwise uses the
overall risk. A mixed or `NA` study uses the overall risk; if the overall value
is absent, the protocol estimates it with a 50% male / 50% female average.
Peripheral artery disease uses the protocol-specified 20% incidence. For
Aortic stenosis, whose registry row has no overall or female estimate, the
overall fallback is the source-backed
[3.69% approximate lifetime prevalence](https://pmc.ncbi.nlm.nih.gov/articles/PMC9068234/);
the table's 3.2% lifetime incidence remains the male-study value. The same
disease- and gender-specific baseline selection is used when a saved row must
estimate cases from a reported total sample size.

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
git lfs install
git lfs pull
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
startup. Large evidence packets require Git LFS; download them before starting
Flask, including on a hosting provider. With no active selection, the app uses
`Cached_results/` and `Plot/`.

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
