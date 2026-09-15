# Saved two-pipeline reconciliation

`astra_screening_adjudication.reconcile` consumes saved ChatGPT and Claude/Gemini final packets plus the matching candidates. It writes derived combined output only. The root orchestrator validates both source lineages, supplies its pinned GPT-6 Astra transport and lazy source loader, then seals and applies a completed packet with `reconciled_screening_apply`.

The exact EXCLUDE/ELIGIBLE_NOT_POOLABLE policy and both-ELIGIBLE_NOT_POOLABLE richer-source policy use the existing comparator/shared selector. They require no Astra call and remain nonpoolable. Human source records take precedence. Agreed records retain ChatGPT. Explicit out-of-scope hypertension/BP contexts remain in the final context set as EXCLUDE, preserving original source hashes.

Remaining discrepancies go to Astra with title, abstract and MeSH only. A supported decision selects a whole existing record, including its extraction, additional extraction bundles and JBI. Astra may make an evidenced status-only correction to EXCLUDE or ELIGIBLE_NOT_POOLABLE, never a pooling promotion or a new/mixed numeric bundle. Unsupported numbers, both-incorrect and uncertain decisions advance to verified available full text, including available verified PDF. Only checked unavailable text or unresolved full-text scientific decisions produce manual-review entries. Unprepared sources and API/validation failures are operational pending states that block application.

Requests are deterministically sorted and split into at most eight contexts per PMID by default. `workers` controls bounded concurrency; a failure closes the shared new-call gate while already in-flight calls save their receipts. Changing chunk size changes request identities, so retain the same value when resuming.

## Calling contract

```python
summary = reconcile(primary, validation, candidates, output_dir,
    call_model=transport, full_text_sources=lazy_loader,
    previous_packet=previous_combined, execute=True,
    retry_failed=False, workers=2, contexts_per_request=8)
```

Transport receives `model`, `stage`, `system`, `input`, `response_schema`, and `protocol_version`. It must pin `gpt-6-astra` and disable tools. Return `result`, usage (`input_tokens`, `output_tokens`, `cached_input_tokens`), and optional `response_id`, `actual_cost_usd`, `actual_cost_provenance`. Only the documented receipt fields are stored; exception strings, credentials and transport configuration are not saved.

The full-text loader is called only after unresolved abstract review. It returns exact PMID/PMCID, `status='full_text'`, `text`, UTF-8 text `sha256`, `identity_verified=True`, `source_format` (`jats_xml`, `pmc_html`, `pmc_pdf`), route and receipt. Checked unavailable returns identity plus `status='unavailable'` and reason. Missing unchecked availability blocks completion.

## Resume and output

Each exact request is saved before its API call at `astra_requests/<digest>.json`. Its receipt is saved pending, then response-received, then validated complete at `astra_receipts/<digest>.<attempt>.json`. A valid saved response is recovered without another call. Indeterminate/failed attempts require explicit `retry_failed=True`; all attempt usage/costs remain visible. Unknown cost is null, with a separate known subtotal.

`combined_final_screening.json` contains `results`, `reconciliation_complete`, source-packet hashes and `adjudication_digest`. Every result retains a chosen source receipt and whole numeric/JBI bundle; nonpoolable and pending records have explicit false pooling gates. The digest binds `astra_adjudications.json`. `astra_reconciliation_summary.json` reports statuses/counts; `astra_cost.csv` reports per-article attempts and actual usage/costs. `astra_manual_review.csv` contains the side-by-side original discrepancy fields and both Astra-stage decisions.

With `execute=True`, operational pending work writes held output and raises `IncompleteReconciliation`; it must not be applied. Human-entered manual CSV decisions/notes are preserved and block machine replacement until an explicit authoritative human record is supplied. A concurrent manual CSV edit aborts publication while retaining saved model receipts. Human rows outside the current machine queue remain in the delivered CSV.

The CLI defaults to prepare/replay only. Execution additionally requires `--execute --transport module:function`; no credentials are accepted as CLI options. Neither this module nor its tests make source-repository changes or independent model/source calls.
