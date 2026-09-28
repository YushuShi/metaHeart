"""Apply audited whole-source reconciliation without changing either source track.

The orchestrator supplies a mandatory validator for BOTH original stage lineages.
This module then verifies source/result digests, replaces complete screened
contexts, and uses the existing study mapper, hierarchy, overlap, and meta backend.
"""
from __future__ import annotations
import copy
import hashlib
import json
import re
from collections import Counter, defaultdict
from pathlib import Path

VERSION = 'metaheart-reconciled-apply-2026-09-08-v1'
TRACKS = ('chatgpt', 'claude_gemini')
_HELD_STATUSES = {'ELIGIBLE_NOT_POOLABLE', 'ELIGIBLE_SUBTYPE_REVIEW'}
_FALSE_HOLDS = ('scientific_pooling_eligible','scientific_poolable','manual_poolable',
                'manual_pooling_eligible','policy_poolable','poolable')
_TRUE_HOLDS = ('requires_key_review','manual_review_pending','full_text_pooling_block',
               'exposure_classification_ambiguous','astra_follow_up_required')


def digest(value):
    hashed=hashlib.sha256()
    for piece in json.JSONEncoder(sort_keys=True,ensure_ascii=False,separators=(',',':'),allow_nan=False).iterencode(value):
        hashed.update(piece.encode('utf-8'))
    return hashed.hexdigest()


def _source_lineage(packet):
    return {'packet_sha256':digest(packet),'protocol_version':packet.get('protocol_version'),
            'screening_models':copy.deepcopy(packet.get('screening_models')),
            'screening_input_digests':copy.deepcopy(packet.get('screening_input_digests'))}


def seal_reconciled_packet(packet, source_packets, adjudication_digest):
    """Bind a freshly reconciled packet to its verified source snapshots/receipt."""
    if packet.get('reconciliation_complete') is not True:
        raise ValueError('Reconciliation still has operationally incomplete work.')
    if set(source_packets)!=set(TRACKS):
        raise ValueError('Reconciliation requires both original source tracks.')
    if not re.fullmatch(r'[0-9a-f]{64}',str(adjudication_digest or '')):
        raise ValueError('An exact adjudication receipt digest is required.')
    result=copy.deepcopy(packet)
    result['canonical_track']='combined'
    manifest={'version':VERSION,'reconciliation_complete':result.get('reconciliation_complete') is True,'sources':{t:_source_lineage(source_packets[t]) for t in TRACKS},
              'results_sha256':digest(result.get('results',[])),
              'adjudication_sha256':adjudication_digest}
    result['reconciliation_manifest']=manifest
    result['reconciliation_manifest_sha256']=digest(manifest)
    return result


def _verify_manifest(packet):
    manifest=packet.get('reconciliation_manifest')
    if packet.get('canonical_track')!='combined' or not isinstance(manifest,dict):
        raise ValueError('A sealed combined reconciliation packet is required.')
    if manifest.get('version')!=VERSION or set(manifest.get('sources',{}))!=set(TRACKS):
        raise ValueError('Reconciliation lineage is incomplete or unsupported.')
    if manifest.get('reconciliation_complete') is not True:
        raise ValueError('Reconciliation still has operationally incomplete work.')
    if digest(manifest)!=packet.get('reconciliation_manifest_sha256'):
        raise ValueError('Reconciliation receipt digest does not match.')
    for source in manifest['sources'].values():
        if not re.fullmatch(r'[0-9a-f]{64}',str(source.get('packet_sha256') or '')):
            raise ValueError('Invalid source packet digest.')
    if not re.fullmatch(r'[0-9a-f]{64}',str(manifest.get('adjudication_sha256') or '')):
        raise ValueError('Invalid adjudication receipt digest.')
    return manifest


def valid_combined_cache(packet):
    """Validate a published cache's sealed receipt and its exact displayed rows."""
    try:
        _verify_manifest(packet)
        return digest(packet.get('studies',[]))==packet.get('reconciled_cache_rows_sha256')
    except (ValueError,TypeError,KeyError):
        return False


def validate_reconciled_packet(packet, source_packets):
    manifest=_verify_manifest(packet)
    if packet.get('reconciliation_complete') is not True:
        raise ValueError('Reconciliation still has operationally incomplete work.')
    if set(source_packets)!=set(TRACKS):
        raise ValueError('Both validated source packets are required.')
    for track in TRACKS:
        if _source_lineage(source_packets[track])!=manifest['sources'][track]:
            raise ValueError('Current source lineage differs: '+track)
    rows=packet.get('results')
    if not isinstance(rows,list) or digest(rows)!=manifest['results_sha256']:
        raise ValueError('Reconciled results differ from the sealed receipt.')
    ids=[r.get('context_id') for r in rows]
    if any(not isinstance(cid,str) or not cid for cid in ids) or len(ids)!=len(set(ids)):
        raise ValueError('Reconciled contexts must be unique and nonempty.')
    expected=[{r['context_id'] for r in source_packets[t].get('results',[])} for t in TRACKS]
    if expected[0]!=expected[1] or set(ids)!=expected[0]:
        raise ValueError('Reconciliation must cover the exact common finalized context set.')
    source_maps={t:{r['context_id']:r for r in source_packets[t].get('results',[])} for t in TRACKS}
    from scripts.outcome_scope_policy import scope_exclusion
    for row in rows:
        receipt=row.get('reconciliation_receipt') or {}
        track=receipt.get('selected_track')
        if track not in TRACKS:
            raise ValueError('Selected source needs explicit original-track authority: '+row['context_id'])
        pair={t:source_maps[t].get(row['context_id']) for t in TRACKS}
        source=pair[track]
        if digest(pair)!=receipt.get('source_pair_sha256') or digest(source)!=receipt.get('selected_source_sha256'):
            raise ValueError('Selected-source reconciliation receipt differs: '+row['context_id'])
        for field in ('extraction','additional_extractions','additional_records','jbi',
                      'pmid','pmcid','exposure','cancer','outcome','title','authors','journal','published_date'):
            if row.get(field)!=source.get(field):
                raise ValueError('Reconciliation must preserve whole-source '+field+': '+row['context_id'])
        status=str(row.get('final_status') or row.get('full_text_status') or '')
        if status not in {'EXCLUDE','INCLUDE_META',*_HELD_STATUSES}:
            raise ValueError('Unsupported reconciled final status for '+row['context_id'])
        if status!='EXCLUDE' and scope_exclusion(row):
            raise ValueError('Hypertension/BP target cannot be materialized: '+row['context_id'])
    return manifest


def _extractions(record):
    primary=record.get('extraction');candidates=[primary] if isinstance(primary,dict) else []
    for parent in (record,primary):
        if not isinstance(parent,dict):continue
        for field in ('additional_extractions','additional_records'):
            candidates.extend(x for x in parent.get(field,[]) or [] if isinstance(x,dict))
    seen=set()
    for candidate in candidates or [{}]:
        extraction=copy.deepcopy(candidate)
        extraction.pop('additional_extractions',None);extraction.pop('additional_records',None)
        signature=digest(extraction)
        if signature not in seen:
            seen.add(signature);yield extraction


def _held(record,extraction):
    from scripts.pmid14717057_adjudication import releases_uncertainty_hold
    return (((record.get('reconciliation_receipt') or {}).get('kind') in {'pending','nonpoolable_policy'}
             and not releases_uncertainty_hold(record, extraction))
            or str(record.get('final_status') or record.get('full_text_status'))!='INCLUDE_META'
            or any(obj.get(k) is False for obj in (record,extraction) for k in _FALSE_HOLDS)
            or any(obj.get(k) is True for obj in (record,extraction) for k in _TRUE_HOLDS))


def display_rows(record, monthly):
    """Map every estimate of one retained source and preserve all scientific holds."""
    from scripts.pmid14717057_adjudication import effective_record, RECEIPT_FIELD
    record = effective_record(record)
    if str(record.get('final_status') or record.get('full_text_status'))=='EXCLUDE':return []
    result=[]
    for index,extraction in enumerate(_extractions(record)):
        item=copy.deepcopy(record);item['extraction']=extraction;item['additional_extractions']=[];item['additional_records']=[]
        item['direct_exposure']=item.get('direct_exposure') or item.get('exposure')
        item['direct_disease']=item.get('direct_disease') or item.get('cancer')
        for projection in monthly.evidence_hierarchy_projections(item):
            row=monthly.study_row(projection)
            # Legacy study_row loses integral float Cases while parsing; preserve
            # the retained source's reported count without manufacturing a count.
            try:
                cases=float(str(extraction.get('cases')).replace(',',''))
                if cases>=0 and cases.is_integer():row['Cases']=int(cases)
            except (TypeError,ValueError,OverflowError):pass
            row.update(context_id=record['context_id'],canonical_track='combined',
                       combined_source=(record.get('reconciliation_receipt') or {}).get('selected_track') or record.get('combined_source') or record.get('selected_track') or
                        (record.get('nonpoolable_status_resolution') or {}).get('retained_track') or record.get('track'),
                       combined_source_estimate_index=index,combined_source_extraction=copy.deepcopy(extraction),
                       final_status=record.get('final_status') or record.get('full_text_status'))
            for field in (*_FALSE_HOLDS,*_TRUE_HOLDS,'nonpoolable_status_resolution','combined_adjudication',
                          'manual_review','decision_authority','astra_adjudication','reconciliation',
                          'independent_population_id','Independent Population ID','subgroup','stratum','reconciliation_receipt', RECEIPT_FIELD):
                if field in extraction or field in record:row[field]=copy.deepcopy(extraction.get(field,record.get(field)))
            row['Effect ID']='combined:'+digest([record['context_id'],index,extraction])[:24]
            row['Screening Record ID']=record['context_id']+'#combined-estimate='+str(index+1)
            held=_held(record,extraction)
            if held:
                reason=record.get('reconciliation_hold_reason') or (record.get('nonpoolable_status_resolution') or {}).get('reason') or record.get('reason') or 'Saved evidence is retained for review and cannot be pooled.'
                row.update(scientific_pooling_eligible=False,policy_poolable=False,manual_poolable=False,
                           manual_pooling_eligible=False,subexposure_pooling_selected=False,display_only=True,
                           pooling_exclusion_reason=reason,display_only_reason=reason)
                row['Primary Estimate']=False
            else:
                # Keep existing numeric, quality, subtype and hierarchy eligibility.
                row['Primary Estimate']=True
            result.append((projection['exposure'],projection['cancer'],row))
    return result


def _row_context(row,exposure,disease):
    return row.get('context_id') or '|'.join([str(row.get('PMID') or ''),
            str(row.get('Direct Exposure') or exposure),str(row.get('Direct Disease') or disease)])


def _slug(value):return re.sub(r'[^a-z0-9]+','_',str(value).lower()).strip('_')


def apply_reconciled_results(output_dir, *, packet_path=None, cache_root=None,
                             validate_sources, expected_adjudication_digest, generate_plots=False, monthly_module=None):
    """Authoritatively replace screened contexts after both source validators pass.

    validate_sources must rerun the current original lineage checks and return
    {chatgpt: packet, claude_gemini: packet}. It executes before any writes. Source
    packets and their original final_screening files are never modified here.
    expected_adjudication_digest must come from the current verified adjudication
    receipt, independently of the saved combined packet being applied.
    """
    if not callable(validate_sources):raise ValueError('Both source lineage validators are required.')
    if monthly_module is None:
        from scripts import monthly_evidence_update as monthly_module
    monthly=monthly_module;output_dir=Path(output_dir)
    packet_path=Path(packet_path or output_dir/'combined_final_screening.json')
    packet=monthly.load_json(packet_path,{})
    sources=validate_sources()
    manifest=validate_reconciled_packet(packet,sources)
    if manifest['adjudication_sha256'] != expected_adjudication_digest:
        raise ValueError('Current adjudication receipt differs from the sealed reconciliation.')
    del sources
    root=Path(cache_root or monthly.CACHE_DIR)
    grouped=defaultdict(list);contexts={r['context_id'] for r in packet['results']}
    for record in packet['results']:
        for exposure,disease,row in display_rows(record,monthly):grouped[(exposure,disease)].append(row)
    # Existing variants can contain stale source estimates whose effect changed.
    # Locate contexts by direct identity, then replace their entire row cluster.
    variants=defaultdict(dict)
    for path in root.glob('*/*_incidence_true_*.json'):
        if not path.name.endswith(('_all.json','_core.json')):continue
        old=monthly.load_json(path,{})
        scope=(old.get('exposure'),old.get('cancer') or old.get('disease'))
        if not all(scope):continue
        if scope in grouped or any(_row_context(r,*scope) in contexts for r in old.get('studies',[])):
            variants[scope][path]=old
    from scripts import subexposure_policy as sub
    import pandas as pd
    writes=[];changes=[]
    for scope in sorted(set(grouped)|set(variants)):
        exposure,disease=scope
        canonical_paths=[root/_slug(exposure)/f'{_slug(disease)}_incidence_true_{suffix}.json' for suffix in ('all','core')]
        known=variants.get(scope,{})
        for path in canonical_paths:
            old=known.get(path,{})
            retained=[r for r in old.get('studies',[]) if _row_context(r,*scope) not in contexts]
            rows=retained+copy.deepcopy(grouped.get(scope,[]))
            # Normal overlap election; original clinical/manual gates remain in rows.
            by_source=defaultdict(list)
            for row in rows:by_source[row.get('Direct Exposure') or exposure].append(row)
            local_hierarchy={name:[exposure] for name in by_source if name!=exposure}
            rows=sub.project_rows(by_source,exposure,local_hierarchy,include=True)
            pool=sub.pooling_rows(rows)
            pool=monthly.meta_analysis.poolable_meta_analysis_rows(pd.DataFrame(pool)) if pool else pd.DataFrame()
            stats={**monthly._default_screening_stats(packet,len(rows)),
                   'pooling_records':len(pool),'canonical_track':'combined'}
            result={'success':True,'headline':None,'plot_url':None,'funnel_plot_url':None,'baujat_plot_url':None,
                    'summary_html':'<p>Saved evidence is displayed; no estimates currently meet the pooling requirements.</p>'}
            if not pool.empty:
                result=monthly.meta_analysis.perform_meta_analysis(pool,disease,exposure,outcome='Incidence',
                        exclude_meta=True,df_all=pd.DataFrame(rows),screening_stats=stats,generate_plots=generate_plots)
                if not result.get('success'):raise RuntimeError('Reconciled meta-analysis failed: '+str(scope))
            cache={**old,**{k:result.get(k) for k in ('success','headline','summary_html','plot_url','funnel_plot_url','baujat_plot_url')},
                   'studies':rows,'exposure':exposure,'cancer':disease,'disease':disease,'outcome':'Incidence',
                   'canonical_track':'combined','screening_stats':stats,
                   'reconciliation_manifest':copy.deepcopy(manifest),
                   'reconciliation_manifest_sha256':packet['reconciliation_manifest_sha256'],
                   'reconciled_cache_rows_sha256':digest(rows)}
            prior_lineage={k:cache.pop(k) for k in ('screening_models','screening_input_digests','screening_protocol_version') if k in cache}
            if prior_lineage:cache['prior_screening_lineage']=prior_lineage
            cache['screening_models_by_track']={t:copy.deepcopy(manifest['sources'][t]['screening_models']) for t in TRACKS}
            cache['screening_input_digests_by_track']={t:copy.deepcopy(manifest['sources'][t]['screening_input_digests']) for t in TRACKS}
            writes.append((path,cache,2,False))
            changes.append({'path':str(path),'display_rows':len(rows),'pooling_rows':len(pool),
                            'replaced_rows':len(old.get('studies',[]))-len(retained)})
    report={'version':VERSION,'canonical_track':'combined','reconciliation_manifest_sha256':packet['reconciliation_manifest_sha256'],
            'contexts':len(contexts),'status_counts':dict(Counter(r['final_status'] for r in packet['results'])),'changes':changes}
    writes.append((output_dir/'combined_applied_changes.json',report,2,False))
    monthly._transactional_json_writes(writes)
    return report
