# MetaHeart screening continuation — 8 September 2026

This workflow supersedes the earlier pending DeepSeek / abstract-only Fable validation plan for this campaign. Hypertension and blood-pressure endpoints are outside the outcome scope. Hypertension as a population characteristic or covariate does not exclude an otherwise eligible stroke, myocardial infarction, or other configured cardiovascular incidence result.

## Pipeline

1. Resume the saved Luna R1 decisions for `all_history_through_2026-09-02`; preserve the candidate packet, R1 protocol 12, and digest-bound shards.
2. Primary R2: `gpt-5.6-sol`. Primary R3: `gpt-5.6-luna`.
3. Share complete R1 decisions without extra model calls. Independent validation R2: `claude-opus-5`. Validation R3: `gemini-3.7-flash` (the gateway's available Gemini 3.7 identifier).
4. Compare the complete final packets. EXCLUDE versus ELIGIBLE_NOT_POOLABLE retains the nonpoolable record. Two ELIGIBLE_NOT_POOLABLE records retain the more informative intact source; equal information retains ChatGPT. These records stay visible and cannot enter pooling.
5. Other inclusion, pooling, total sample size, effect measure/size, or CI/p discrepancies go to `gpt-6-astra`. Astra receives title/abstract first. Only unresolved cases retrieve verified available full text, including a verifiable official PMC PDF when XML/HTML is unavailable. No full text is fetched for an abstract-resolved case.
6. Scientific uncertainty after available full text, or missing usable full text, becomes a human-review CSV row showing both pipeline results. Operational failures remain pending and block application instead of being mislabeled as human-review cases.
7. Apply the sealed combined packet only after validating both original source lineages. Preserve source packets. Replace prior records for each authoritative context so a changed chosen estimate cannot leave an older duplicate in pooling. Unresolved cases remain held out of pooling.

R2/R3 protocol 15 adds the explicit hypertension outcome restriction; saved R1 decisions remain reusable. Exact gateway models are checked before paid stages. Checkpoints and billed response receipts support resumption; the workflow does not change gateway budgets.

## Running and monitoring

Run from the repository using a Python environment with its installed dependencies and existing local gateway configuration:

```sh
FIRST_SCREEN_CONCURRENCY=4 SECOND_SCREEN_CONCURRENCY=4 python scripts/run_screening_validation.py --all-history-through 2026-09-02 --stage all
```

For a separately running R1 job, one follow-on process may wait for its lock, then run all remaining stages:

```sh
SECOND_SCREEN_CONCURRENCY=4 python scripts/run_screening_validation.py --all-history-through 2026-09-02 --stage after-r1 --wait-for-r1
```

The follow-on process stops if R1 ends incomplete; it does not automatically retry a budget failure. Resume using the saved checkpoints after restoring the external dependency. An incomplete Astra request needs explicit `--retry-failed-astra`; completed request digests are replayed without new calls.

Monitor `data/monthly_updates/all_history_through_2026-09-02/chatgpt_first_screen_progress.json` for the current R1 count and `outputs/runtime_status.json` for later-stage status. `outputs/screening_continuation_process.json` records the scheduled follow-on process and log. Reconciled evidence, Astra receipts, human-review CSV, and aggregate review counts are written under `outputs/` after the paired results exist. A missing final manual-review CSV while screening is running does not mean zero articles require review.

## 9 September: defer unresolved R1 and proceed with completed passes

The user requested that R1 errors be recorded, R2 and R3 proceed now, and the
remaining R1 work be revisited after R2. Use `scripts/run_completed_r1.py` for
this explicitly partial continuation. It validates the original immutable
candidate digest, checkpoint seal, all durable result shards and per-context
inputs before creating a separate pass-only campaign. Original FAIL decisions
and unresolved decisions remain in the original campaign; no pending context
is converted into a PASS or a FAIL.

The prepared campaign is
`data/monthly_updates/completed_r1_through_2026-09-02_2026-09-09/`.
Its `completed_r1_manifest.json` records the source hashes and exact coverage;
`r1_deferred_errors.json` and `r1_deferred_contexts.csv` record the outstanding
batches and contexts. Error exports contain safe failure categories; original
provider messages remain in the unchanged source checkpoint/problem ledger.

```sh
SECOND_SCREEN_CONCURRENCY=4 FULL_TEXT_CONCURRENCY=2 python scripts/run_completed_r1.py
```

The stage order is Sol R2, Claude Opus 5 R2, Luna R3, Gemini 3.7 Flash R3.
An R3 stage runs only after its own R2 is complete and retains the existing
quantitative/quality gate. A failure in one track does not prevent available
independent work in the other. Existing input-bound R2/R3 checkpoints are reused.
The root `outputs/runtime_status.json` shows partial campaign coverage and the
original unresolved R1 count. The process and log are recorded in
`outputs/completed_r1_continuation_process.json` and
`outputs/completed_r1_continuation_2026-09-09.log`.

The pass projection retains original R1 usage only as historical provenance;
its cost report excludes those already-accounted calls and records new ChatGPT
R2/R3 usage locally in the continuation directory. Validation reuses the exact
verified R1 source with zero new R1 calls.

This runner stops after both R3 stages. It does not retry original R1,
adjudicate, or apply a partial campaign to the website. When returning to R1,
resume the original `all_history_through_2026-09-02` checkpoint; preserve this
continuation and process only newly passing contexts as a separate delta.
Reconcile the disjoint campaigns explicitly before full-campaign finalization
so completed extraction is not repeated and deferred R1 is not counted as a
scientific exclusion.

### R2 resume with errors deferred — 9 September

The user subsequently requested both R2 tracks resume, recording failures and
moving on until the remaining R2 work has been attempted. Resume with:

```sh
SECOND_SCREEN_CONCURRENCY=4 FULL_TEXT_CONCURRENCY=2 python scripts/run_completed_r1.py --defer-r2-errors
```

This opt-in mode uses the same saved-input digests, prompts and scientific
validation. It skips already completed and previously deferred contexts,
attempts each new request once, and records failures without opening the usual
three-error circuit breaker or performing immediate/end-of-pass retries.
Requests contain at most eight contexts; a failed request does not prevent later
requests from the same article from being attempted. Returned rows rejected by
the durable extraction audit are retained separately under each track's
`*_second_screen_rejected_results/` directory for later diagnosis, without
becoming accepted screening or pooling results.

When all untouched work is attempted, each track writes
`*_second_screen_pass_report.json`, showing completed and deferred counts,
zero untouched contexts, and recorded errors. A pass with held errors is labeled
`main_pass_complete_with_deferred`; it is not a complete R2 evidence packet.
The controller then proceeds to the other R2 track. R3 for a track remains
pending until its R2 packet is complete; the errors can be revisited after both
main passes. R1 remains deferred. Local checkpoint-integrity and persistence
failures still propagate, since proceeding would not preserve the audit trail.

### 10 September: retry R2 errors once, then continue with accepted coverage

The user requested a retry of the remaining operational errors and continuation
with any residual failures recorded. The recovery runner uses the original
candidate and R1 input digests and the existing accepted R2 shards. Each missing
R2 context is requested once in bounded request units; the ordinary three-error
circuit and end-of-stage retry are bypassed only in this explicit recovery mode.
Validation remains strict. Already accepted contexts are never billed again.

```sh
SECOND_SCREEN_CONCURRENCY=2 FULL_TEXT_CONCURRENCY=2 .venv/bin/python -u scripts/retry_r2_then_r3.py
```

The command records completed retry passes in
`data/monthly_updates/r2_retry_then_r3_2026-09-10/recovery_status.json`. A finished
retry pass is skipped on resume. An interrupted pass resumes its saved successes;
remaining failed units may be attempted again on an explicit process restart.
Local integrity or persistence failures leave an unfinished, blocked retry and
propagate, so they cannot be mistaken for a finished retry pass.

After both retries, each track gets its own immutable `*_accepted_r2/` projection
with the complete set of its accepted R2 INCLUDE and EXCLUDE decisions, all source
rows unchanged. Its `completed_r2_manifest.json` seals candidate/R1/R2 files,
source state and accepted-row hashes, original denominator, accepted coverage,
and outstanding error coverage. `r2_remaining_errors.json` and
`r2_remaining_contexts.csv` retain unresolved operational errors with no scientific
disposition. Historical reused R1/R2 usage stays bound to its source campaign and
is excluded from projected campaign cost totals.

The unchanged full-text and quantitative/quality gates then run R3 independently
on each track's projection. Original incomplete R2 checkpoints remain resumable.
The two tracks may cover different contexts, so this command stops after R3 and
marks `full_campaign_complete=false`; final comparison/publication must explicitly
reconcile unequal coverage and original R1/delta campaigns first. R3 source or
request errors remain recorded and block that track's R3 completion without
preventing the other independent R3 track from running.
