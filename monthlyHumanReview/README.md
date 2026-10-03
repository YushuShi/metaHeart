# Monthly human review

Each monthly run writes `<start-date>_<end-date>.csv` here. Each row identifies the PMID, disease, exposure, outcome, source link and disputed fields. The two pipeline columns show the actual model, review stage, decision, rationale, effect estimate, confidence interval and quality assessment side by side. Shared initial screening is identified in the run receipt; sequential-stage disagreements are labelled separately from independent pipeline disagreements.

Use `human_decision`, `reviewer` and `comment` to record a review. Existing annotations are preserved on retries. These annotations do not automatically approve or pool an estimate: disputed contexts remain held until an explicit reviewed application is made.

The CSV is published with the validated evidence release. Interrupted runs preserve the queue in the GitHub Actions recovery artifact so unfinished work and comments are recoverable. Historical reports under `data/monthly_reports` remain unchanged.
