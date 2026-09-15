import sys, json, hashlib, copy
from pathlib import Path
from collections import Counter

ROOT = Path('/Users/yushushi/Library/CloudStorage/OneDrive-WeillCornellMedicine/metaHeart')
sys.path.insert(0, str(ROOT))
from scripts import dual_screening as s
from scripts import screening_comparison as cmp
from scripts import astra_reconciliation_protocol as protocol

campaign = ROOT/'data/monthly_updates/completed_r1_through_2026-09-02_2026-09-09'
def read(p): return json.loads(p.read_text())
def sha(p): return hashlib.sha256(p.read_bytes()).hexdigest()
proof = {}
def source(name):
    p = campaign/name
    proof[name] = sha(p)
    return read(p)
def count_ids(ids):
    return {'contexts':len(ids), 'unique_pmids':len({x.split('|',1)[0] for x in ids})}

candidates = source('candidates.json')
first = source('chatgpt_first_screen.json')
expected_all = s.expected_contexts(candidates)
s._validated_completed_screening_output(first, track='chatgpt', stage='first', model=s.CHATGPT_FIRST_MODEL,
    input_digest=s.first_input_digest(candidates,s.CHATGPT_FIRST_MODEL), expected=expected_all,candidates=candidates)
print('Verified candidates and native R1', flush=True)
expected = {r['context_id']:expected_all[r['context_id']] for r in first['results'] if r['decision']=='PASS'}
tracks = {}
summary = {'scope':'Stationary accepted durable baseline R2 only; no R3 results included',
    'campaign':str(campaign), 'expected_r2':count_ids(set(expected)), 'tracks':{}}
for track, model in [('chatgpt',s.CHATGPT_SECOND_MODEL),('claude_gemini',s.CLAUDE_SECOND_MODEL)]:
    track_first=first
    if track!='chatgpt':
        track_first=source('claude_gemini_first_screen.json')
        s._validate_packet_header(track_first,stage='first',track=track,expected_model=s.CHATGPT_FIRST_MODEL)
        assert track_first.get('source_packet_sha256')==first.get('packet_sha256')
        assert track_first['results']==first['results'] and track_first['input_digest']==first['input_digest']
        assert track_first['usage']==s.empty_usage(s.CHATGPT_FIRST_MODEL)
    digest = s.second_input_digest(candidates,track_first,model)
    checkpoint=source(f'{track}_second_screen_progress.json')
    claimed=s._validated_sharded_progress_state(checkpoint,track=track,stage='second',model=model,input_digest=digest,expected_contexts=len(expected))
    rows=s._load_screening_result_shards(campaign,track=track,stage='second',model=model,input_digest=digest,expected=expected)
    assert len(rows)==claimed
    s._validated_screening_usage(checkpoint['usage'],model=model,label='read-only R2 workload audit')
    held=set(expected)-set(rows)
    recorded={cid for x in checkpoint['deferred_screening_problems'] for cid in x.get('context_ids',[])}
    assert not(recorded-set(expected) or held-recorded)
    tracks[track]=rows
    summary['tracks'][track]={'model':model,'input_digest':digest,'accepted':count_ids(set(rows)),
        'held':count_ids(held), 'raw_eligibility_counts':dict(Counter(x['eligibility'] for x in rows.values())),
        'accepted_results_sha256':s.stable_json_digest(sorted(rows.values(),key=lambda r:r['context_id']))}
    print(f'Verified {track}: {len(rows)} accepted; {len(held)} held', flush=True)

paired=set(tracks['chatgpt'])&set(tracks['claude_gemini'])
summary['paired_accepted']=count_ids(paired)
summary['not_paired']=count_ids(set(expected)-paired)
summary['raw_eligibility_disagreements']=count_ids({cid for cid in paired if tracks['chatgpt'][cid]['eligibility']!=tracks['claude_gemini'][cid]['eligibility']})
articles=[]
for article in candidates['articles']:
    contexts=[c for c in article.get('candidate_contexts',[]) if s.context_id(str(article.get('pmid') or ''),c['exposure'],c['cancer']) in paired]
    if contexts: articles.append({**article,'candidate_contexts':contexts})
subset={**candidates,'articles':articles}
subset_first={'results':[r for r in first['results'] if r['context_id'] in paired]}
final={}
for track, rows in tracks.items():
    final[track]=s.finalize_track(subset,subset_first,{'results':[rows[cid] for cid in sorted(paired)]},{'results':[]},track)
    summary['tracks'][track]['r2_derived_classifications']=final[track]['counts']
    print(f'Computed native R2-only final classifications: {track}', flush=True)

all_maps={t:{x['context_id']:x for x in p['results']} for t,p in final.items()}
excluded={cid for cid in paired if any(protocol.excluded_outcome(m[cid]) for m in all_maps.values())}
manual={cid for cid in paired if any(protocol.is_human(m[cid]) for m in all_maps.values())}
for packet in final.values():packet['results']=[x for x in packet['results'] if x['context_id'] not in excluded]
comparison=cmp.compare_final_packets(final['chatgpt'],final['claude_gemini'],subset)
records={r['context_id']:r for r in comparison['records']}
likely={cid:r for cid,r in records.items() if cid not in manual}
classification={cid for cid in paired-excluded if cmp._status(all_maps['chatgpt'][cid])!=cmp._status(all_maps['claude_gemini'][cid])}
class_astra={cid for cid,r in likely.items() if set(r['discrepancy_fields'].split(';'))&{'inclusion','poolability'}}
numeric_only=set(likely)-class_astra
nonpool={r['context_id'] for r in comparison['nonpoolable_status_resolutions']}
summary.update(protocol_excluded_outcomes=count_ids(excluded),human_authoritative_contexts=count_ids(manual),
    all_derived_classification_disagreements=count_ids(classification),
    deterministic_nonpoolable_classification_disagreements=count_ids(nonpool&classification),
    native_astra_classification_disagreements=count_ids(class_astra),
    native_astra_numeric_only_disagreements=count_ids(numeric_only),
    native_astra_all_disagreements=count_ids(set(likely)),
    native_astra_disputed_fields=dict(Counter(f for r in likely.values() for f in r['discrepancy_fields'].split(';'))),
    native_astra_primary_abstract_batches_8=sum((n+7)//8 for n in Counter(cid.split('|',1)[0] for cid in likely).values()))

# Descriptive cross-track quantitative and quality differences, distinct from
# the native dispatch policy (which skips agreed nonpoolable display records).
quant=set(); jbi_grade=set(); jbi_score=set(); jbi_checklist=set(); both_include=set()
for cid in paired-excluded:
    a,b=all_maps['chatgpt'][cid],all_maps['claude_gemini'][cid]
    if not (cmp._included(cmp._status(a)) and cmp._included(cmp._status(b))):continue
    both_include.add(cid)
    va,vb=cmp._values(a),cmp._values(b)
    if (not cmp.numeric_equal(va['total_n'],vb['total_n'],integer=True)
        or str(va['effect_type'] or '').upper()!=str(vb['effect_type'] or '').upper()
        or not cmp.numeric_equal(va['effect_size'],vb['effect_size']) or not cmp._uncertainty_equal(va,vb)):
        quant.add(cid)
    ja,jb=a.get('jbi') or {},b.get('jbi') or {}
    if ja.get('grade')!=jb.get('grade'):jbi_grade.add(cid)
    if ja.get('score_percent')!=jb.get('score_percent'):jbi_score.add(cid)
    # Key names are retained explicitly in the output for interpretation.
    if ja.get('answers')!=jb.get('answers'):jbi_checklist.add(cid)
same=(paired-excluded)-classification
summary['descriptive_differences']={
    'both_included_contexts':count_ids(both_include),
    'quantitative_native_tolerances':count_ids(quant),
    'quantitative_same_classification':count_ids(quant&same),
    'jbi_grade':count_ids(jbi_grade),'jbi_score_percent':count_ids(jbi_score),
    'jbi_grade_or_score_same_classification':count_ids((jbi_grade|jbi_score)&same),
    'jbi_grade_or_score_alone_outside_native_disputes':count_ids((jbi_grade|jbi_score)-set(records)),
    'jbi_answer_differences':count_ids(jbi_checklist),
    'jbi_example_keys':sorted(next((r['jbi'].keys() for r in tracks['chatgpt'].values() if r.get('jbi')),[])),
    'note':'Descriptive categories overlap; JBI grades/scores alone do not dispatch Astra.'}
gated={cid for cid in paired if any(s.is_full_text_candidate(rows[cid]) for rows in tracks.values())}
summary['paired_r2_full_text_gated']=count_ids(gated)
summary['likely_astra_contexts_r3_gated_either_track']=count_ids(gated&set(likely))
summary['classification_pair_counts']=dict(Counter(cmp._status(all_maps['chatgpt'][cid])+' / '+cmp._status(all_maps['claude_gemini'][cid]) for cid in paired-excluded))
summary['source_sha256']=proof
summary['source_checkpoints_unchanged']=all(sha(campaign/name)==digest for name,digest in proof.items())
assert summary['source_checkpoints_unchanged']
summary['caveats']=['R2-only estimate; R3 may alter classifications and quantitative values.',
    'Only paired accepted rows counted; held or rejected rows are not scientific exclusions.',
    'Native Heart contract adjudicates numeric-only disputes; JBI-only differences do not independently trigger Astra.',
    'Deterministic nonpoolable retention and explicit human authority do not dispatch Astra.',
    'Article count is not final billed call count: batching, retries and full-text escalation can add calls.']
print(json.dumps(summary,indent=2),flush=True)
