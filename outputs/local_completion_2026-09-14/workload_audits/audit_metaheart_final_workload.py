import json,sys,hashlib
from pathlib import Path
from collections import Counter
ROOT=Path('/Users/yushushi/Library/CloudStorage/OneDrive-WeillCornellMedicine/metaHeart');sys.path.insert(0,str(ROOT))
from scripts import screening_comparison as cmp
from scripts import astra_reconciliation_protocol as protocol

NAME='completed_r1_through_2026-09-02_2026-09-09'
OUT=ROOT/'outputs/local_completion_2026-09-14'/NAME
pointer=OUT/'paired_final_latest.json'
def sha(path):return hashlib.sha256(path.read_bytes()).hexdigest()
def read(path):return json.loads(path.read_text())
def count(ids):return {'contexts':len(ids),'unique_pmids':len({cid.split('|',1)[0] for cid in ids})}
if not pointer.exists():
 print(json.dumps({'status':'baseline_final_projection_not_yet_present','expected_path':str(pointer)}));sys.exit(0)
pointer_sha=sha(pointer);latest=read(pointer);dest=Path(latest['directory'])
assert dest.is_relative_to(OUT/'paired_final') and dest.parent==OUT/'paired_final'
ledger=read(dest/'paired_coverage_ledger.json');assert ledger==latest['coverage']
assert ledger['source_manifest']['campaign']==str(ROOT/'data/monthly_updates'/NAME)
packets={};proof={str(pointer):pointer_sha,str(dest/'paired_coverage_ledger.json'):sha(dest/'paired_coverage_ledger.json')}
for track in ('chatgpt','claude_gemini'):
 path=Path(ledger['final_paths'][track]);assert path.parent==dest
 assert sha(path)==ledger['source_final_sha256'][track]
 proof[str(path)]=sha(path);packets[track]=read(path)
maps={t:{r['context_id']:r for r in packet['results']} for t,packet in packets.items()}
assert all(len(maps[t])==len(packets[t]['results']) for t in maps)
assert set(maps['chatgpt'])==set(maps['claude_gemini'])
ids=set(maps['chatgpt']);assert len(ids)==ledger['paired_finalized_contexts']
excluded={cid for cid in ids if any(protocol.excluded_outcome(m[cid]) for m in maps.values())}
manual={cid for cid in ids if any(protocol.is_human(m[cid]) for m in maps.values())}
filtered={t:{**packet,'results':[r for r in packet['results'] if r['context_id'] not in excluded]} for t,packet in packets.items()}
comp=cmp.compare_final_packets(filtered['chatgpt'],filtered['claude_gemini'])
records={r['context_id']:r for r in comp['records']};paid={cid:r for cid,r in records.items() if cid not in manual}
class_ids={cid for cid,r in paid.items() if set(r['discrepancy_fields'].split(';'))&{'inclusion','poolability'}}
numeric=set(paid)-class_ids
allclass={cid for cid in ids-excluded if cmp._status(maps['chatgpt'][cid])!=cmp._status(maps['claude_gemini'][cid])}
auto={r['context_id'] for r in comp['nonpoolable_status_resolutions']}
both_excluded={cid for cid in ids-excluded if all(cmp._status(m[cid])=='EXCLUDE' for m in maps.values())}
report={'status':'exact_native_post_r3_workload','campaign':NAME,'projection_directory':str(dest),
 'campaign_contexts':ledger['campaign_contexts'],'paired_finalized':count(ids),'uncovered_contexts':ledger['uncovered_contexts'],
 'all_classification_disagreements':count(allclass),'native_paid_classification_disagreements':count(class_ids),
 'native_paid_numeric_only_disagreements':count(numeric),'native_paid_all_disagreements':count(set(paid)),
 'initial_native_abstract_requests_max_8_contexts_per_article':sum((n+7)//8 for n in Counter(cid.split('|',1)[0] for cid in paid).values()),
 'deterministic_nonpoolable_bypasses_total':count(auto),'deterministic_nonpoolable_status_disagreement_bypasses':count(auto&allclass),
 'both_excluded_bypasses':count(both_excluded),'human_authority_bypasses':count(manual),'outcome_scope_bypasses':count(excluded),
 'other_native_agreements':count((ids-excluded)-auto-both_excluded-manual-set(paid)),
 'disputed_fields':dict(Counter(f for r in paid.values() for f in r['discrepancy_fields'].split(';'))),
 'source_file_sha256':proof,'network_calls':0,'model_calls':0,
 'caveat':'This is the fixed post-R3 native dispatch workload before receipt reuse, retries or full-text Astra escalation. Article count is not a claim about final billed calls.'}
assert all(sha(Path(p))==wanted for p,wanted in proof.items())
report['source_files_unchanged']=True
print(json.dumps(report,indent=2))
