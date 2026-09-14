# Automatic monthly evidence updates

GitHub Actions runs on the 28th of every month (UTC). It queries PubMed from the day after the last successfully published search through the last complete UTC day. The first run uses the explicitly documented conservative baseline in `automation/monthly_config.json`; later partial searches do not advance that baseline.

The existing Luna → Sol → Luna pipeline performs initial screening, detailed extraction/appraisal, and conditional full-text review. Astra (`gpt-6-astra`) reviews substantive discrepancies, with source-bound receipts and an Excel-safe CSV in `data/monthly_reports/<window>/discrepancies_for_human_review.csv`. These are sequential screening rounds, not three independent votes. Uncertain decisions and disputed records remain held for human review; existing evidence and raw screening packets are preserved.

Only a validated update refreshes the active UI caches and plots, commits results and review tables, and advances `data/monthly_automation/state.json`. Failed calls do not advance the search date. An interrupted run restores its GitHub Actions artifact and resumes the same frozen window. The workflow can also be started manually with mode `preflight` or `update`; preflight does not search or screen articles.

For a one-time delayed start, manually run the workflow in `update` mode with `not_before` set to an ISO 8601 UTC timestamp, for example `2026-09-14T04:00:00Z` (Monday, September 14 at midnight in New York). Dispatch it no more than five hours before that time. A separate GitHub runner waits without accessing the model or NCBI credentials; screening starts after the gate opens and the update runner finishes setup. GitHub runner availability can cause a delay. A past timestamp starts immediately. Leaving the field blank starts normally, and this input does not create a weekly schedule or change the monthly 28th schedule. The optional start time is ignored in `preflight` mode.

Required repository secrets: `NCBI_API_KEY`, `NCBI_EMAIL`, `CORNELL_API_KEY`, and `CORNELL_API_BASE_URL`. Model calls use the existing Cornell gateway; no substitute model is used if access or budget is unavailable. GitHub's built-in repository token commits generated results.

Human reviewers can download the CSV from the committed monthly report folder or the workflow artifact. Human annotations are preserved on a rerun of the same window. The table does not silently promote an AI recommendation into a human approval.

References: [GitHub schedule events](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule), [NCBI ESearch date parameters](https://www.ncbi.nlm.nih.gov/books/NBK25499/), [GPT-6 Astra](https://developers.openai.com/api/docs/models/gpt-6-astra).
