"""Resumable post-screening comparison; API and source retrieval are injected.

This writes derived combined output only. Never edits either source packet. No
model calls occur unless execute=True and a call_model callable is supplied.
"""
from __future__ import annotations
import argparse
import copy
import csv
import hashlib
import fcntl
import importlib
import json
import re
import sys
import threading
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

if __package__ in (None, ''):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import screening_comparison as comparison
from scripts import astra_reconciliation_protocol as protocol

VERSION = protocol.VERSION
MODEL = protocol.MODEL


class IncompleteReconciliation(RuntimeError):
    """Operational work remains; do not apply the provisional combined output."""


def _read(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def _save(path, value):
    comparison._atomic_json(Path(path), value)


def _cid(key, left, right):
    ids = {str(row['context_id']) for row in (left,right) if row and row.get('context_id')}
    if len(ids)>1: raise protocol.ReconciliationValidationError('Source context IDs disagree.')
    return next(iter(ids)) if ids else '|'.join(key)


def _hold(record, reason, *, pending=False):
    record.update(scientific_pooling_eligible=False, combined_numeric_consensus=False,
                  policy_poolable=False, manual_poolable=False, ui_display_only=True,
                  display_only=True, reconciliation_pooling_block=True)
    record['reconciliation_hold_reason'] = reason
    if pending: record['manual_review_pending'] = True
    return record


def _selected(left, right, track, kind, *, decision=None, request=None, resolution=None):
    source = left if track=='chatgpt' else right
    result = copy.deepcopy(source)
    receipt = {'protocol_version':VERSION, 'kind':kind,'selected_track':track,
               'source_pair_sha256':protocol.source_pair_digest(left,right),
               'selected_source_sha256':protocol.digest(source)}
    if resolution:
        result['nonpoolable_status_resolution']=copy.deepcopy(resolution)
        result.update(final_status='ELIGIBLE_NOT_POOLABLE',full_text_status='ELIGIBLE_NOT_POOLABLE',eligibility='INCLUDE')
        receipt['resolution_kind']=resolution.get('resolution_kind','exclude_vs_nonpoolable')
    if decision:
        receipt.update(stage=request['stage'],request_digest=protocol.digest(request),
                       decision_sha256=protocol.digest(decision))
        correction=decision.get('corrected_status')
        if correction:
            receipt.update(status_corrected=True,original_status=comparison._status(source),final_status=correction)
            result.update(final_status=correction,full_text_status=correction,
                          eligibility='EXCLUDE' if correction=='EXCLUDE' else 'INCLUDE')
        result['astra_adjudication']=copy.deepcopy(decision)
    status=comparison._status(result)
    if status not in {'INCLUDE','INCLUDE_META'}:
        _hold(result,'Retained source is not eligible for pooling.')
    result['reconciliation_receipt']=receipt
    return result


class _Journal:
    def __init__(self, directory, call_model, execute, retry_failed, max_calls):
        self.directory=Path(directory); self.directory.mkdir(parents=True,exist_ok=True)
        self.request_directory=self.directory.parent/'astra_requests';self.request_directory.mkdir(exist_ok=True)
        self.call_model=call_model; self.execute=execute; self.retry_failed=retry_failed
        self.max_calls=max_calls; self.calls=0; self.call_gate_closed=False; self.mutex=threading.Lock()
        self.requests={}; self.receipts=[]
        for path in sorted(self.directory.glob('*.json')):
            value=_read(path)
            if (value.get('model')!=MODEL or not re.fullmatch(r'[a-f0-9]{64}',str(value.get('request_digest') or ''))
                or path.name!=f"{value['request_digest']}.{value.get('attempt',0):04d}.json"):
                raise protocol.ReconciliationValidationError('Receipt identity does not match filename/model.')
            self.receipts.append(value)

    def review(self, request):
        sha=protocol.digest(request); pmid=request['input']['pmid']
        request_path=self.request_directory/(sha+'.json')
        if request_path.exists():
            if _read(request_path)!=request:raise protocol.ReconciliationValidationError('Saved request differs from its digest.')
        else:_save(request_path,request)
        with self.mutex:
            self.requests[sha]=request
            attempts=sorted((r for r in self.receipts if r['request_digest']==sha),key=lambda r:r['attempt'])
        for receipt in attempts:
            if receipt['pmid']!=pmid or receipt.get('stage')!=request['stage']:
                raise protocol.ReconciliationValidationError('Receipt does not match request identity.')
            if receipt['status'] in {'complete','response_received'}:
                validated=protocol.validate_response(receipt.get('response',{}).get('result'),request)
                if receipt['status']=='response_received':
                    receipt.update(results=validated,status='complete')
                    _save(self.directory/f"{sha}.{receipt['attempt']:04d}.json",receipt)
                if validated!=receipt.get('results'):raise protocol.ReconciliationValidationError('Saved response differs from validated decisions.')
                return {'status':'complete','request':request,'results':validated}
        if attempts and not self.retry_failed:
            with self.mutex:self.call_gate_closed=True
            return {'status':'pending','reason':'Prior incomplete attempt requires explicit retry_failed.','request':request}
        with self.mutex:
            if self.call_gate_closed or not self.execute or self.call_model is None or self.max_calls is not None and self.calls>=self.max_calls:
                return {'status':'pending','reason':'Astra request is prepared but not executed.','request':request}
            self.calls+=1
            receipt={'schema_version':1,'protocol_version':VERSION,'model':MODEL,'pmid':pmid,
                     'stage':request['stage'],'request_digest':sha,'attempt':len(attempts)+1,
                     'status':'pending','created_at':datetime.now(timezone.utc).isoformat(),'response':{}}
            path=self.directory/f"{sha}.{receipt['attempt']:04d}.json"
            _save(path,receipt); self.receipts.append(receipt)
        try:
            response=self.call_model(copy.deepcopy(request))
            if not isinstance(response,dict):raise protocol.ReconciliationValidationError('Transport must return a receipt object.')
            if response.get('cost_provenance') and not response.get('actual_cost_provenance'):
                response={**response,'actual_cost_provenance':response['cost_provenance']}
            receipt['response']=comparison._durable_response(response)
            receipt['status']='response_received';_save(path,receipt)
            receipt['results']=protocol.validate_response(receipt['response']['result'],request)
            receipt['status']='complete';_save(path,receipt)
            return {'status':'complete','request':request,'results':receipt['results']}
        except Exception as exc:
            with self.mutex:self.call_gate_closed=True
            receipt['status']='invalid_response' if receipt.get('response') else 'transport_error'
            receipt['error_type']=type(exc).__name__;_save(path,receipt)
            return {'status':'pending','reason':'Astra attempt failed; inspect its receipt before explicit retry.','request':request}

    def costs(self):
        grouped=defaultdict(list)
        for receipt in self.receipts:grouped[receipt['pmid']].append(receipt)
        rows=[]
        for pmid,receipts in sorted(grouped.items()):
            entries=[comparison._cost(item,None) for item in receipts]
            row={'PMID':pmid,'model':MODEL,'api_attempts':len(receipts)}
            for name in ('input_tokens','output_tokens','cached_input_tokens','cost_usd'):
                values=[item[name] for item in entries]
                row[name]=sum(values) if all(value is not None for value in values) else None
            known=[item['cost_usd'] for item in entries if item['cost_usd'] is not None]
            row['known_cost_subtotal_usd']=sum(known) if known else None
            row['cost_provenance']='; '.join(sorted({item['price_provenance'] for item in entries if item['price_provenance']}))
            row['stages']=';'.join(sorted({item['stage'] for item in receipts}))
            rows.append(row)
        return rows


def _batch(journal, requests, workers):
    if workers==1:return [journal.review(request) for request in requests]
    with ThreadPoolExecutor(max_workers=workers) as pool:return list(pool.map(journal.review,requests))


def _manual_row(row, reason, abstract=None, full_text=None):
    return {**row,'ReviewID':'metaHeart:'+row['context_id'],'ContextID':row['context_id'],'PMID':row['PMID'],
            'Exposure':row['exposure'],'Disease':row['disease'],'DiscrepancyFields':row['discrepancy_fields'],
            'Reason':reason,'AbstractDecision':json.dumps(abstract,ensure_ascii=False) if abstract else '',
            'FullTextDecision':json.dumps(full_text,ensure_ascii=False) if full_text else '',
            'CanonicalDisplaySource':'chatgpt','HumanDecision':'','HumanNotes':''}


def reconcile(chatgpt_packet, validation_packet, candidates, output_dir, *, call_model=None,
              full_text_sources=None, previous_packet=None, execute=False, retry_failed=False,
              max_calls=None, workers=1, contexts_per_request=8):
    """Reconcile saved source packets and optionally run the two Astra stages.

    `call_model(request)` returns result, usage, response_id, actual_cost_usd and
    actual_cost_provenance. Disable external tools and pin request['model'].
    `full_text_sources` is a checked map or lazy callable(article). It is accessed
    only after a valid unresolved abstract decision. No network happens here.
    Human records in previous_packet are retained; ordinary previous provisional
    rows cannot override current comparison. Incomplete operational work raises
    after writing held output when execute=True; callers MUST NOT apply it.
    """
    if type(workers) is not int or workers<1 or type(contexts_per_request) is not int or contexts_per_request<1 or max_calls is not None and (type(max_calls) is not int or max_calls<0):
        raise ValueError('workers and max_calls must be nonnegative valid limits.')
    output_dir=Path(output_dir);output_dir.mkdir(parents=True,exist_ok=True)
    with (output_dir/'astra_reconciliation.lock').open('a+') as lock:
        try:fcntl.flock(lock.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError as exc:raise IncompleteReconciliation('Another reconciliation process owns this output directory.') from exc
        return _reconcile(chatgpt_packet,validation_packet,candidates,output_dir,call_model=call_model,
                          full_text_sources=full_text_sources,previous_packet=previous_packet,execute=execute,
                          retry_failed=retry_failed,max_calls=max_calls,workers=workers,contexts_per_request=contexts_per_request)


def _reconcile(chatgpt_packet, validation_packet, candidates, output_dir, **options):
    manual_path=output_dir/'astra_manual_review.csv'
    manual_input_sha=hashlib.sha256(manual_path.read_bytes()).hexdigest() if manual_path.exists() else None
    prior_manual_rows=[]
    if manual_path.exists():
        with manual_path.open(encoding='utf-8',newline='') as handle:prior_manual_rows=list(csv.DictReader(handle))
    human_csv_ids={row.get('ContextID') or row.get('context_id') for row in prior_manual_rows
                   if str(row.get('HumanDecision') or '').strip() or str(row.get('HumanNotes') or '').strip()}
    originals=[comparison._records(packet) for packet in (chatgpt_packet,validation_packet)]
    previous=comparison._records(options['previous_packet']) if options['previous_packet'] else {}
    articles={str(article.get('pmid')):article for article in candidates.get('articles',[])}
    if len(articles)!=len(candidates.get('articles',[])):
        raise protocol.ReconciliationValidationError('Duplicate article PMIDs in candidates.')
    indexed=[{},{}];excluded=[]
    for i,index in enumerate(originals):
        for key,row in index.items():
            if protocol.excluded_outcome(row):excluded.append({'track':protocol.TRACKS[i],'context_id':row.get('context_id'),'record_sha256':protocol.digest(row)})
            else:indexed[i][key]=row
    compared=comparison.compare_final_packets(*({'results':list(x.values())} for x in indexed),candidates)
    discrepancies={row['context_id']:row for row in compared['records']}
    finals={};pairs={};keys={};human_ids=[];operational=[];manual=[];decisions=[]
    for key in sorted(originals[0].keys()|originals[1].keys()):
        left,right=(index.get(key) for index in originals);cid=_cid(key,left,right)
        if cid in keys:raise protocol.ReconciliationValidationError('Duplicate context ID.')
        keys[cid]=key;pairs[cid]=(left,right)
        if any(protocol.excluded_outcome(row) for row in (left,right) if row):
            track='chatgpt' if left else 'claude_gemini'
            result=_selected(left,right,track,'outcome_scope')
            result.update(final_status='EXCLUDE',full_text_status='EXCLUDE',eligibility='EXCLUDE')
            _hold(result,'Hypertension is outside the cardiovascular outcome scope.')
            result['reconciliation_receipt'].update(original_status=comparison._status(left if left else right),final_status='EXCLUDE',status_corrected=True)
            finals[cid]=result;continue
        human=previous.get(key) if protocol.is_human(previous.get(key)) else None
        human_sources=[(track,row) for track,row in zip(protocol.TRACKS,(left,right)) if protocol.is_human(row)]
        if human is None and human_sources:
            if len(human_sources)>1 and protocol.digest(left)!=protocol.digest(right):
                raise protocol.ReconciliationValidationError('Conflicting explicit human records require an authoritative previous packet.')
            track,human=human_sources[0]
        else:track='human'
        if human is not None:
            result=copy.deepcopy(human)
            result['reconciliation_receipt']={'protocol_version':VERSION,'kind':'human','selected_track':track,
                'source_pair_sha256':protocol.source_pair_digest(left,right),'selected_source_sha256':protocol.digest(human)}
            finals[cid]=result;human_ids.append(cid);continue
        if cid in human_csv_ids:
            operational.append({'context_id':cid,'reason':'A human-entered review decision/note requires an authoritative previous human record; no model may supersede it.'})
            continue
        resolution=comparison.nonpoolable_status_resolution(left,right)
        if resolution:
            finals[cid]=_selected(left,right,resolution['retained_track'],'nonpoolable_policy',resolution=resolution);continue
        if cid not in discrepancies:
            finals[cid]=_selected(left,right,'chatgpt' if left else 'claude_gemini','agreement');continue
        if not left or not right:
            operational.append({'context_id':cid,'reason':'One pipeline has no final record; finish screening coverage first.'})
    grouped=defaultdict(list)
    blocked={x['context_id'] for x in operational}
    for cid,row in discrepancies.items():
        if cid not in finals and cid not in blocked:grouped[row['PMID']].append(row)
    journal=_Journal(output_dir/'astra_receipts',options['call_model'],options['execute'],options['retry_failed'],options['max_calls'])
    requests=[]
    for pmid,rows in sorted(grouped.items()):
        if pmid not in articles:
            operational.extend({'context_id':row['context_id'],'reason':'Candidate abstract metadata is absent.'} for row in rows);continue
        rows=sorted(rows,key=lambda x:x['context_id'])
        for start in range(0,len(rows),options['contexts_per_request']):
            requests.append(protocol.build_request(articles[pmid],rows[start:start+options['contexts_per_request']],pairs,'abstract'))
    abstract_results=_batch(journal,requests,options['workers']);need_full=defaultdict(list);abstract_by_id={}
    for review in abstract_results:
        request=review['request']
        if review['status']!='complete':
            operational.extend({'context_id':x['context_id'],'reason':review['reason']} for x in request['input']['contexts']);continue
        for result in review['results']:
            cid=result['context_id'];abstract_by_id[cid]=result
            decisions.append({'request_digest':protocol.digest(request),'stage':'abstract',**result})
            if result['verdict'] in protocol.TRACKS:
                finals[cid]=_selected(*pairs[cid],result['verdict'],'astra',decision=result,request=request)
            else:need_full[request['input']['pmid']].append(discrepancies[cid])
    full_requests=[];availability={}
    for pmid,rows in sorted(need_full.items()):
        # Replay an already verified saved text source only through the current
        # loader/map: it binds the full-text request to its current content hash.
        try:status,source=protocol.full_text_source(articles[pmid],options['full_text_sources'])
        except Exception as exc:
            status='pending';source={'reason':'Full-text source validation/retrieval failed.','error_type':type(exc).__name__}
        availability[pmid]={'status':status,**{k:v for k,v in source.items() if k!='text'}}
        if status=='available':
            rows=sorted(rows,key=lambda x:x['context_id'])
            for start in range(0,len(rows),options['contexts_per_request']):
                full_requests.append(protocol.build_request(articles[pmid],rows[start:start+options['contexts_per_request']],pairs,'full_text',source))
        elif status=='unavailable':
            for row in rows:manual.append(_manual_row(row,source['reason'],abstract_by_id[row['context_id']]))
        else:operational.extend({'context_id':row['context_id'],'reason':source['reason']} for row in rows)
    for review in _batch(journal,full_requests,options['workers']):
        request=review['request']
        if review['status']!='complete':
            operational.extend({'context_id':x['context_id'],'reason':review['reason']} for x in request['input']['contexts']);continue
        for result in review['results']:
            cid=result['context_id'];decisions.append({'request_digest':protocol.digest(request),'stage':'full_text',**result})
            if result['verdict'] in protocol.TRACKS:
                finals[cid]=_selected(*pairs[cid],result['verdict'],'astra',decision=result,request=request)
            else:manual.append(_manual_row(discrepancies[cid],'Available full text did not resolve all disputed fields.',abstract_by_id[cid],result))
    pending={item['context_id']:item['reason'] for item in operational}
    manual_reasons={item['ContextID']:item['Reason'] for item in manual}
    for cid in keys:
        if cid in finals:continue
        if cid not in pending and cid not in manual_reasons:raise protocol.ReconciliationValidationError('A context has no terminal or pending state.')
        track='chatgpt' if pairs[cid][0] else 'claude_gemini'
        result=_selected(*pairs[cid],track,'pending')
        _hold(result,pending.get(cid) or manual_reasons[cid],pending=True)
        result['reconciliation_receipt']['pending_kind']='operational' if cid in pending else 'manual'
        finals[cid]=result
    ordered=[finals[cid] for cid in sorted(finals)]
    ledger={'protocol_version':VERSION,'source_packet_sha256':dict(zip(protocol.TRACKS,map(protocol.digest,(chatgpt_packet,validation_packet)))),
            'candidates_sha256':protocol.digest(candidates),'decisions':decisions,
            'nonpoolable_resolutions':[row['reconciliation_receipt'] for row in ordered if row['reconciliation_receipt']['kind']=='nonpoolable_policy'],
            'human_contexts':human_ids,'manual_contexts':sorted(manual_reasons),'operational_pending':operational,
            'full_text_availability':availability}
    adjudication_digest=protocol.digest(ledger)
    packet={'schema_version':1,'protocol_version':VERSION,'results':ordered,
            'adjudication_digest':adjudication_digest,'reconciliation_complete':not operational,
            'source_packet_sha256':ledger['source_packet_sha256']}
    counts=Counter(row['reconciliation_receipt']['kind'] for row in ordered)
    costs=journal.costs()
    summary={'status':'incomplete' if operational else 'complete','model':MODEL,'protocol_version':VERSION,
             'contexts':len(ordered),'articles':len({str(row.get('pmid')) for row in ordered}),
             'comparison_discrepancies':compared['discrepancy_count'],'manual_contexts':len(manual),
             'manual_articles':len({row['PMID'] for row in manual}),'operational_pending':len(operational),
             'excluded_outcome_records':len(excluded),'resolution_counts':dict(counts),
             'new_api_attempts':journal.calls,'historical_api_attempts':len(journal.receipts),
             'adjudication_digest':adjudication_digest,
             'cost_usd':sum(row['cost_usd'] for row in costs) if all(row['cost_usd'] is not None for row in costs) else None,
             'known_cost_subtotal_usd':sum(row['known_cost_subtotal_usd'] or 0 for row in costs),
             'final_packet_path':str(output_dir/'combined_final_screening.json')}
    current_manual_sha=hashlib.sha256(manual_path.read_bytes()).hexdigest() if manual_path.exists() else None
    if current_manual_sha!=manual_input_sha:
        raise IncompleteReconciliation('Manual review input changed during reconciliation; saved responses remain resumable, but output cannot overwrite the new human input.')
    _save(output_dir/'screening_comparison.json',compared)
    _save(output_dir/'astra_adjudications.json',ledger)
    _save(output_dir/'astra_prepared_requests.json',{'requests':list(journal.requests.values())})
    _save(output_dir/'astra_excluded_outcomes.json',{'records':excluded})
    _save(output_dir/'combined_final_screening.json',packet)
    columns=list(dict.fromkeys(['ReviewID','ContextID','PMID','Exposure','Disease','DiscrepancyFields',*comparison.DISCREPANCY_COLUMNS,'CanonicalDisplaySource','Reason','AbstractDecision','FullTextDecision','HumanDecision','HumanNotes']))
    # Never discard a human-entered decision/note from an existing delivery CSV.
    if manual_path.exists():
        old=prior_manual_rows
        by_id={row['ReviewID']:row for row in manual}
        for row in old:
            if row.get('HumanDecision') or row.get('HumanNotes'):
                if row.get('ReviewID') in by_id:
                    by_id[row['ReviewID']].update({key:row.get(key,'') for key in ('HumanDecision','HumanNotes')})
                else:manual.append({key:row.get(key,'') for key in columns})
    comparison._write_csv(manual_path,columns,manual)
    summary['manual_csv_rows']=len(manual)
    summary['preserved_human_csv_rows']=sum(bool(row.get('HumanDecision') or row.get('HumanNotes')) for row in manual)
    cost_columns=['PMID','model','api_attempts','input_tokens','output_tokens','cached_input_tokens','cost_usd','known_cost_subtotal_usd','cost_provenance','stages']
    comparison._write_csv(output_dir/'astra_cost.csv',cost_columns,costs)
    _save(output_dir/'astra_reconciliation_summary.json',summary)
    if operational and options['execute']:
        raise IncompleteReconciliation(f'{len(operational)} contexts have operational work pending; derived output is held and must not be applied.')
    return summary


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--chatgpt-final',type=Path,required=True)
    parser.add_argument('--validation-final',type=Path,required=True)
    parser.add_argument('--candidates',type=Path,required=True)
    parser.add_argument('--output-dir',type=Path,required=True)
    parser.add_argument('--previous-final',type=Path)
    parser.add_argument('--full-text-sources',type=Path)
    parser.add_argument('--execute',action='store_true')
    parser.add_argument('--transport',help='Injected callable as module:function; never credentials.')
    parser.add_argument('--retry-failed',action='store_true')
    parser.add_argument('--max-calls',type=int)
    parser.add_argument('--workers',type=int,default=1)
    parser.add_argument('--contexts-per-request',type=int,default=8)
    args=parser.parse_args()
    transport=None
    if args.transport:
        module,name=args.transport.rsplit(':',1);transport=getattr(importlib.import_module(module),name)
    if args.execute and transport is None:parser.error('--execute requires --transport.')
    result=reconcile(_read(args.chatgpt_final),_read(args.validation_final),_read(args.candidates),args.output_dir,
                     previous_packet=_read(args.previous_final) if args.previous_final else None,
                     full_text_sources=_read(args.full_text_sources) if args.full_text_sources else None,
                     call_model=transport,execute=args.execute,retry_failed=args.retry_failed,
                     max_calls=args.max_calls,workers=args.workers,contexts_per_request=args.contexts_per_request)
    print(json.dumps(result,indent=2))


if __name__=='__main__':main()
