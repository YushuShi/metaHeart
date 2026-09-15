Edit only human_decision, reviewer and comment in the two CSV working copies. All other cells are protected by the sealed receipt; a refresh rejects changed automated cells and preserves human inputs by context_id.

human_follow_up.csv has 298 distinct contexts: 279 native Astra manual cases, eight Astra response conflicts and 11 separate R3 response conflicts. operational_follow_up.csv has 750 distinct contexts: 722 pre-Astra contexts retaining all 879 track/stage error rows, plus 28 native Astra operational contexts. The Fermented foods/Coronary heart disease context (PMID35886483) appears in both files, for 1,047 distinct contexts across both.

evidence_file and evidence_record_key locate the complete immutable record, including both screening tracks, Astra evidence/receipts, original R3 response versions and source hashes. R3 raw versions are preserved independently of Astra. Invalid alternatives remain unvalidated claims. Per-context API counts repeat shared request units and must not be summed. Blank/unavailable counts are not zero.

CSV edits record review input only. They do not apply a decision, authorize another call, change pooling, or mark screening complete. Existing native decisions remain in the immutable source record; conflicting human aliases are retained for reconciliation.
