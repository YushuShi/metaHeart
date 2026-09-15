# Reviewed evidence and UI publication

## Interface and data

The interface follows metaFemina revision `119a329f`: centered masthead,
language and Settings controls, exposure/disease selection, stacked analysis
cards, forest-plot download, study table, and cross-exposure summary. The primary
color is brick red (`#a44336`). Cardiovascular disease definitions and baseline
risks remain those in metaHeart's registry.

The selected snapshot is `historical_reviewed_2026-09-14_70482729fe22`. It combines
the historical and recovered-delta campaigns: 74,863 of 75,621 first-round-pass
study–exposure–disease contexts have completed paired review. Screening remains
incomplete, and unresolved discrepancies are not pooled. Coverage notices appear
on the evidence, summary, and About pages.

The app reads both saved subexposure modes directly. Requests cannot regenerate
the sealed snapshot. The displayed update date comes from the coverage receipt,
so checking out the repository does not make old evidence appear newly reviewed.

## GitHub contents

The repository includes application code, the complete selected asset inventory,
earlier saved local views, summary plots and workbooks, final combined screening
packets, coverage receipts, cost ledgers, and the final human-review package.
Oversized JSON packets use Git LFS. Run `git lfs install` and `git lfs pull` after
cloning and before importing the app. GitHub Actions retrieves LFS objects during
checkout. A source ZIP containing LFS pointers alone cannot run the selected view.

Credentials, downloaded article full text, duplicated discovery candidates,
per-article worker archives, retry progress, and rollback copies remain ignored.
They are retained locally. The human-review package includes its sealed source
JSON for reading the evidence; replaying all upstream model operations also needs
the local execution archives. Existing absolute paths in sealed receipts are
provenance metadata: map the suffix after `metaHeart/` into your checkout when
locating bundled files. They are not used for serving the app.

## Monthly-refresh limitation

The generic monthly UI refresher does not yet support publishing into a sealed
active snapshot. It rejects this layout instead of overwriting reviewed assets.
Future monthly results need a new validated snapshot and an atomic update of
`data/local_screening_active.json`; pointing the refresher at the current sealed
directories is not sufficient. This UI publication does not run paid screening
or claim that remaining historical screening is complete.
