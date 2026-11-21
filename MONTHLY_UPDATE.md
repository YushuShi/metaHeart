# MetaHeart monthly evidence update

The scheduled job screens PubMed records after the last completed publication
cutoff for nutritional exposures and incident cardiovascular disease. Discovery
searches all 16 ordered endpoints in
`CVDcombined.csv` and defaults to the
collision-checked 446-exposure `combined` catalog: the union of
`data/synonyms_cache.json`, `data/additionalExposure.json`, and
`data/additionalExposureV2.json`. This produces 7,136 direct exposure/disease
contexts. Bacterial species retain both spaced and compact genus-initial search
aliases, while `Diet pill` and `Diet pills` are excluded.

## Screening contract

R1 screens titles, abstracts and MeSH terms with `gpt-6-luna` at `xhigh`.
For records that pass R1, `gpt-6.1-sol` and `claude-opus-5-5` independently
assess eligibility and extract estimates at `xhigh`. When a track requires
full text and a usable source is available, its R3 reviewer is `gpt-6-luna`
at `xhigh` for the Sol track or `gemini-3.8-flash` at `high` for the Opus
track. These settings also apply to extraction from the full text.

The full-text stage runs when JBI is Fair or a key quantitative field remains
missing or invalid after Wald completion, and only when usable
article text can be retrieved through PMCID. Missing gender or ethnicity never
triggers full text. ChatGPT is the primary and canonical source for web-cache
changes. DeepSeek
never updates caches. Each run explicitly records DeepSeek validation as
pending and does not imply agreement while validation results are unavailable.

The `report` stage writes a preliminary round-one/round-two exclusion ledger
before PMC retrieval. `finalize` replaces it with the canonical Luna-R1,
Sol-R2, and conditional-Luna-R3 ledger, including any full-text exclusions.
Every exclusion retains its PMID plus a one-sentence reason. Included
quantitative fields retain article excerpts and their source locations.
Adjusted and unadjusted OR, RR, IRR, and HR labels are normalized, and eligible
non-RR measures are converted with the endpoint's registry incidence. Saved
study rows retain population, gender, and ethnicity. Gender is exactly `male`,
`female`, `mixed`, or `NA`; either demographic is `NA` when the article does
not provide field-specific evidence. The conditional Luna round preserves round-two
demographics and cannot infer or overwrite them.
For numeric fields, the validator locates the extracted value in the supplied
abstract and saves the most relevant verbatim sentence. It recognizes common
range and thousands-separator typography. When a total sample is not printed
directly, separately reported case/control or study-arm counts may support it
only when their audited sum exactly equals the extracted total.

For ratio effects (OR, RR, IRR, or HR), deterministic post-processing fills a
wholly missing 95% confidence interval from the effect and an invertible
two-sided p-value using a Wald calculation on the log scale. It also fills a
missing two-sided p-value from a coherent effect and 95% confidence interval.
Every computed field retains method provenance; reported values are never
overwritten.

The September 5 protocol requires total sample size, ratio effect and usable CI
(reported or derived from an exact two-sided p value) for quantitative pooling.
Cases, exposure unit/scale, adjustment model, subgroup/stratum and direct
measurement may be NA. Unclear exposure classification and direction do not
trigger R3. Missing cases are estimated separately from total N and the endpoint's
lifetime risk; they are never represented as observed study events. Unstated
directions default to higher versus lower or yes versus no, with an imputation
marker. Good or Moderate JBI remains necessary to pool after R3.

R1 retains protocol version 12 and its original digest so completed work resumes
without being screened again. R2/R3 use version 13 and the same eligibility rules
for both the primary GPT and separate Claude/Gemini pipelines.

## GPT and Claude/Gemini comparison

Resume the requested historical comparison workflow with:

```bash
python scripts/run_screening_validation.py \
  --all-history-through 2026-09-02 --stage all \
  --outputs-dir outputs \
  --report-dir data/monthly_reports/all_history_through_2026-09-02
```

The runner completes GPT R1, Sol R2, Luna R3 and the primary app result, then
shares the exact GPT R1 decisions with Claude Opus 5 R2 and Gemini 3.7 R3.
Claude/Gemini packets are saved separately and never update the app. Their R3
source/checkpoint directory is separate so primary manual choices are not reused.
Every paid stage checks the configured exact model ID against the gateway catalog;
unavailable models are not substituted. `CLAUDE_SECOND_SCREEN_MODEL`,
`GEMINI_FULL_TEXT_MODEL` and `FABLE_MODEL` configure gateway identifiers.

The final comparison checks total sample size, ratio effect/type and CI or p
after Wald completion and direction normalization. It ignores cases, missing
verbal evidence, measurement labels, and representation/rounding differences.
Fable 5.1 receives one article's title, abstract and MeSH plus the disputed numeric
claims; it receives no full text, extraction excerpts, or external tools.
Its choices are audit results and do not overwrite the primary GPT result.

Completed outputs are `chatgpt_claude_gemini_discrepancies.csv`,
`fable51Adjudications.csv` (one-sentence decisions), `fable51Uncertain.csv`
(PMID/exposure/disease and reason), and `fable51Cost.csv` (one row per article,
including charged failed attempts). Costs use the gateway's reported response cost
or explicit token rates with their source; unknown costs remain blank.
`runtime_status.json` records stage completion or a concrete blocker, including
the R1 checkpoint snapshot. Result CSVs are not created for an unrun comparison.

Each stage can be resumed independently with `--stage`; `--stage preflight`
checks access without paid screening calls. Failed Fable responses are retained
before validation, and independent articles continue. Use `--retry-failed-fable`
to retry the unresolved attempts with their earlier costs still retained.

The Wald calculation follows the ratio-scale approach described in the
[Cochrane Handbook, Chapter 6](https://www.cochrane.org/authors/handbooks-and-manuals/handbook/current/chapter-06).

## Run locally

```bash
python scripts/monthly_evidence_update.py \
  --previous-month \
  --stage all \
  --report-dir data/monthly_reports \
  --monthly-report-subdir
```

You can replace `--previous-month` with explicit `--start-date YYYY-MM-DD` and
`--end-date YYYY-MM-DD`. Stage-level resumability is available through
`--stage`; run `--help` for the supported values.

Recoverable Cornell gateway, malformed-response, and strict-validation problems
do not stop the main pass. The affected PMID batch or PMCID is written to
`screening_problem_ledger.json` with its PMID, exposure, and disease scope;
later work in the same stage continues, and deferred locations are revisited
after that stage's main pass. The next dependent stage begins only after every
required context has a validated result. If a deferred location still fails on
the revisit, rerunning the same command resumes only unresolved contexts.

For a one-time search of the complete PubMed history through an inclusive end
date, use `--all-history-through`. This is a true semantic no-lower-limit run:
the candidate packet stores `publication_date_start: null`. PubMed requires an
earliest-date transport sentinel for its upper date bound to take effect, and
every fetched publication date is checked again locally. The historical mode
uses a separate `all_history_through_YYYY-MM-DD` directory and deliberately
rejects `--force`; rerun the same stage command to resume its validated
checkpoints. Compatible Luna-R1 and Sol-R2 responses are reused, while missing
or model-stale conditional Luna-R3 contexts resume from their model-bound
full-text checkpoint.

Use separate stage invocations so the inexpensive first screen and detailed
screen retain their intended batch sizes:

```bash
python scripts/monthly_evidence_update.py \
  --all-history-through 2026-06-30 --stage discover \
  --report-dir data/monthly_reports --monthly-report-subdir
python scripts/monthly_evidence_update.py \
  --all-history-through 2026-06-30 --stage first-screen --batch-size 20 \
  --report-dir data/monthly_reports --monthly-report-subdir
python scripts/monthly_evidence_update.py \
  --all-history-through 2026-06-30 --stage second-screen --batch-size 8 \
  --report-dir data/monthly_reports --monthly-report-subdir
```

Then run `report`, `full-text`, `finalize`, `apply`, and `cost-report` in that
order with the same historical and report arguments. Do not add `--force`.
The equivalent resumable end-to-end runner is:

```bash
scripts/run_historical_backfill.sh 2026-06-30
```

It uses Luna-R1 batches of 20, Sol-R2 batches of 8, conditional Luna-R3 review
by PMCID, and validates the completed historical artifact graph after cache
application.

## Required configuration

- NCBI: `NCBI_API_KEY` and `NCBI_EMAIL`.
- LLM gateway: `CORNELL_API_KEY` and `CORNELL_API_BASE_URL`. ChatGPT uses this
  Cornell LiteLLM gateway; direct-provider keys are not used.
- Local `mykey.env` may use the existing aliases `Cornell_API_Key` and
  `API_Base_URI`; GitHub Actions uses the normalized names above.
- Failure alerts in GitHub Actions: the `SMTP_*` secrets declared in the
  workflow.

The three ChatGPT model slugs are production-pinned in the screening contract.
The matching `CHATGPT_*_MODEL` entries in GitHub Actions are declarative and
are regression-checked against those pinned values.

## Durable outputs

Each bounded run writes `data/monthly_updates/START_END/`; a historical run
writes `data/monthly_updates/all_history_through_END/`. Both contain the shared
candidate packet, all four ChatGPT stage packets, PMCID source status,
the ChatGPT-primary/canonical final packet, exclusions, pending validation status,
subtype-safety review, and applied changes. Human-readable summaries,
exclusions, discrepancies, and a cost report go to the matching
`data/monthly_reports/START_END/` directory. The repository-root `cost.txt` is
refreshed at each completed or resumed ChatGPT stage boundary and by the
`cost-report` command. It lists every configured exposure, including
zero-cost/no-candidate exposures, and allocates actual gateway-reported tokens
by exposure, stage, and Luna/Sol model. Dollar amounts are public-list-price
estimates and may differ from Cornell billing.
`screening_problem_ledger.json` is created after the first recoverable screening
problem and retains both unresolved and successfully revisited locations.
The repository-root `additionalExposureCost.txt` provides the dedicated view
of both additional catalogs and is staged with the combined cost ledger.

If a grouped Sol batch remains unresolved, resume the historical runner with
`SECOND_SCREEN_BATCH_SIZE=1`. This isolates each PMID so one invalid extraction
cannot block the other papers from that batch. Completed individual records
automatically close their older grouped problem entries.

Raw PMC text is transient and is removed after screening. API keys are never
written to an artifact. See
[docs/monthly-evidence-workflow.md](docs/monthly-evidence-workflow.md) for the
field-level contract.
