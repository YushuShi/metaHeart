# MetaHeart

MetaHeart is a cardiovascular-disease nutrition evidence platform. It searches
and screens human epidemiologic evidence for nutritional exposures, converts
eligible ratio measures to a common relative-risk scale, performs
random-effects meta-analysis, and serves audited saved results through a
multilingual Flask application.

## Disease and exposure scope

The disease registry is
[`common_cardiovascular_diseases_lifetime_risk.csv`](common_cardiovascular_diseases_lifetime_risk.csv).
Its ordered endpoints are:

- Total cardiovascular disease (CVD)
- Atherosclerotic cardiovascular disease (ASCVD)
- Coronary heart disease
- Myocardial infarction
- Atrial fibrillation
- Heart failure
- Stroke
- Peripheral artery disease
- Venous thromboembolism

Monthly discovery uses an endpoint-specific PubMed query for every registry
row. An import-time invariant prevents the query keys and CSV registry from
drifting apart. The default `combined` exposure catalog is the collision-checked
union of `static/exposures.json` and `data/additionalExposure.json`; it currently
contains 417 exposures. The 29-entry V2 diet-pattern catalog brings the UI/cost
union to 446 exposures, but is intentionally excluded from MetaHeart PubMed
discovery and LLM screening.

## Effect-measure harmonization

Eligible OR, HR, and IRR estimates are converted to RR using the disease's
lifetime incidence in the CSV registry. If an overall incidence is absent, the
protocol uses a 50% male / 50% female estimate from the two sex-specific values.
Peripheral artery disease uses the protocol-specified 20% incidence. The same
disease-specific baseline risk is used when a saved row must estimate cases
from a reported total sample size.

## Evidence screening

Each immutable PubMed candidate packet is screened by the ChatGPT canonical
track:

| Round | Purpose | Model |
| --- | --- | --- |
| 1 | Lenient, high-recall title/abstract/MeSH screen | `gpt-5.6-luna` |
| 2 | Careful eligibility screen, JBI appraisal, and extraction | `gpt-5.6-sol` |
| 3 | Conditional PMC full-text review | `gpt-5.6-sol` |

Round three runs only for an included context with usable PMCID text when JBI
is Fair, a required quantitative field is missing or invalid, or exposure
classification remains ambiguous. It is not triggered by missing gender or
ethnicity.

Round two records gender as exactly `male`, `female`, `mixed`, or `NA`, and
records ethnicity when the article supplies field-specific evidence. If Sol
cannot find either demographic field, it remains `NA`. Round three preserves
the round-two demographic values and cannot infer or overwrite them.

Excluded records retain their PMID and one-sentence reason. Included
quantitative fields retain original-article excerpts, URLs, and source
locations. ChatGPT is canonical for saved web results. DeepSeek validation
remains pending until the required Cornell models are available and never
writes the evidence cache.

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
mode. See [MONTHLY_UPDATE.md](MONTHLY_UPDATE.md) and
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

Open `http://127.0.0.1:5000`. The public application reads saved analyses from
`Cached_results/`; new evidence reaches it only through the audited monthly
workflow.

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
python -m unittest discover -s tests -p 'test_*.py'
```

## Repository layout

```text
app.py                                  Flask web application
meta_analysis.py                        statistical pooling and plots
effect_measure.py                       registry-backed OR/HR/IRR-to-RR conversion
common_cardiovascular_diseases_lifetime_risk.csv
                                        disease registry and incidence inputs
scripts/dual_screening.py               staged LLM screening and extraction
scripts/monthly_evidence_update.py      PubMed discovery, audit, and cache apply
scripts/build_summary_plots.py          cross-exposure summaries
Cached_results/                         generated cardiovascular evidence caches
Plot/                                   generated workbooks, PDFs, and UI manifest
data/                                   exposure catalogs and audit artifacts
static/ and templates/                  multilingual web interface
tests/                                  unit and regression tests
```
