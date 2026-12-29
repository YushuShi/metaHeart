"""Build audited direct-only and transitive exposure views from saved evidence.

The source caches remain immutable. Views are refreshed when their source files or
hierarchy change and are the common inputs for the UI and summary figures.
"""
from __future__ import annotations
import copy
import hashlib
import io
import json
import math
import os
import re
import threading
import warnings
from contextlib import redirect_stdout
from pathlib import Path
from scripts.subexposure_policy import descendants, direct_rows, project_rows, include_mode, key, eligible_for_selection

ROOT = Path(__file__).resolve().parents[1]
VERSION = 'subexposure-views-2026-09-05-v1'
_BUILD_LOCK = threading.RLock()


def selected_pooling_rows(rows):
    return [row for row in rows if row.get('subexposure_pooling_selected') is not False]


def pooling_candidate(row):
    if not eligible_for_selection(row):
        return False
    try:
        effect, lower, upper = [float(row.get(k)) for k in ('Effect Size','Lower CI','Upper CI')]
        if not all(math.isfinite(v) for v in (effect,lower,upper)) or not (effect>0 and 0<lower<upper):
            return False
    except (TypeError,ValueError):
        return False
    import meta_analysis
    if not meta_analysis.is_eligible_effect_type(row.get('Effect Type')):
        return False
    # A separate disease-ancestor restriction is never lifted by this control.
    if row.get('pool_in_disease_parent_meta_analysis') is False:
        return False
    return True


def view_root(cache_root, include=True):
    cache_root=Path(cache_root)
    return cache_root.parent/'Subexposure_views'/('yes' if include_mode(include) else 'no')/cache_root.name


def hierarchy_for(cache_root):
    path=ROOT/'data/exposure_hierarchy.json'
    return json.loads(path.read_text()) if path.exists() else {}


def projection(sources, target, hierarchy, include=True):
    from scripts.pmid14717057_adjudication import apply_saved_row
    sources = {name: [apply_saved_row(row) for row in rows] for name, rows in sources.items()}
    rows=project_rows(sources,target,hierarchy,include,eligible=pooling_candidate)
    from scripts.dietary_only_policy import apply_row
    rows=[apply_row(row,target) for row in rows]
    for row in rows:
        inherited=row['subexposure_inherited']
        if inherited and include_mode(include):
            row['original_exposure_pooling_gate']=row.get('pool_in_exposure_parent_meta_analysis', row.get('pool_in_parent_meta_analysis'))
            row['pool_in_exposure_parent_meta_analysis']=True
            row['pool_in_parent_meta_analysis']=row.get('pool_in_disease_parent_meta_analysis') is not False
        row['Hierarchy Inherited']=inherited
        if row.get('SE') is None and pooling_candidate(row):
            row['SE']=(math.log(float(row['Upper CI']))-math.log(float(row['Lower CI'])))/(2*1.959963984540054)
    return rows


def source_paths(cache_root, disease, exposure, hierarchy, include=True):
    names=[exposure]+(descendants(exposure,hierarchy) if include_mode(include) else [])
    paths={}
    for name in names:
        folder=Path(cache_root)/key(name)
        # Synonym-search all/core are not hierarchy modes. Use one authoritative
        # variant per source, with core preferred as in the current app.
        candidates=[folder/f'{key(disease)}_incidence_true_{suffix}.json' for suffix in ('core','all')]
        path=next((p for p in candidates if p.exists()),None)
        if path is not None:paths[name]=path
    return paths


def canonical_json(value):
    from scripts.monthly_evidence_update import json_compatible
    return json.dumps(json_compatible(value),ensure_ascii=False,sort_keys=True,allow_nan=False)


def cache_path(cache_root, disease, exposure, include=True, use_downstream=False):
    return view_root(cache_root,include)/key(exposure)/f'{key(disease)}_incidence_true_{"all" if use_downstream else "core"}.json'


def ensure_cache(cache_root, disease, exposure, include=True, use_downstream=False, generate_plots=True):
    import meta_analysis
    import pandas as pd
    include=include_mode(include)
    with _BUILD_LOCK:
        hierarchy=hierarchy_for(cache_root)
        paths=source_paths(cache_root,disease,exposure,hierarchy,include)
        target=cache_path(cache_root,disease,exposure,include,use_downstream)
        signature=hashlib.sha256(canonical_json({'version':VERSION,'code_sha256':hashlib.sha256(Path(__file__).read_bytes()+(ROOT/'scripts/subexposure_policy.py').read_bytes()+(ROOT/'meta_analysis.py').read_bytes()+(ROOT/'scripts/dietary_only_policy.py').read_bytes()+(ROOT/'scripts/measurement.py').read_bytes()+(ROOT/'data/dietary_only_exposures.json').read_bytes()+(ROOT/'scripts/pmid14717057_adjudication.py').read_bytes()+(ROOT/'data/curator_p_value_adjudications.json').read_bytes()).hexdigest(),'hierarchy':hierarchy,'include':include,
            'files':{str(p):(p.stat().st_mtime_ns,p.stat().st_size) for p in paths.values()}}).encode()).hexdigest()
        if target.exists():
            prior=json.loads(target.read_text())
            if prior.get('subexposure_source_signature')==signature and (prior.get('subexposure_plots_generated') or not generate_plots):
                return target
        if not paths:
            if any(cache_path(cache_root,disease,exposure,include,flag).exists() for flag in (False,True)):
                empty={'success':True,'canonical_track':'chatgpt','studies':[], 'exposure':exposure,'cancer':disease,'outcome':'Incidence','headline':None,'plot_url':None,'funnel_plot_url':None,'baujat_plot_url':None,'include_subexposures':'yes' if include else 'no','subexposure_source_signature':signature,'subexposure_plots_generated':generate_plots,'summary_html':'<p>No saved evidence remains for this view.</p>'}
                for flag in (False,True):
                    stale=cache_path(cache_root,disease,exposure,include,flag)
                    stale.parent.mkdir(parents=True,exist_ok=True)
                    stale.write_text(canonical_json(empty)+'\n')
            return target
        packets={name:json.loads(path.read_text()) for name,path in paths.items()}
        combined=[packet for packet in packets.values() if packet.get('canonical_track')=='combined']
        if combined:
            from scripts.reconciled_screening_apply import valid_combined_cache
            if len(combined)!=len(packets) or not all(valid_combined_cache(packet) for packet in combined):
                raise ValueError('Subexposure sources contain unverified or mixed reconciliation lineages.')
            if len({packet['reconciliation_manifest_sha256'] for packet in combined})!=1:
                raise ValueError('Subexposure sources use different reconciliation snapshots.')
        sources={name:packet.get('studies',[]) for name,packet in packets.items()}
        rows=projection(sources,exposure,hierarchy,include)
        pool=selected_pooling_rows(rows)
        pool=[r for r in pool if pooling_candidate(r)]
        result={'success':True,'headline':None,'plot_url':None,'funnel_plot_url':None,'baujat_plot_url':None,
                'summary_html':'<p>Evidence is listed for review. No estimates meet the pooling criteria for this view.</p>'}
        if pool:
            with warnings.catch_warnings(),redirect_stdout(io.StringIO()):
                warnings.simplefilter('ignore')
                calculated=meta_analysis.perform_meta_analysis(pd.DataFrame(pool),disease,exposure,outcome='Incidence',
                    exclude_meta=True,df_all=pd.DataFrame(rows),generate_plots=generate_plots,
                    plot_namespace='subexposure_plots/'+('yes' if include else 'no'))
            if calculated.get('success'):
                result=calculated
            else:
                result['pooling_unavailable_reason']=calculated.get('error') or 'No eligible estimates'
        first=next(iter(packets.values()))
        result.update(studies=rows,exposure=exposure,cancer=disease,disease=disease,outcome='Incidence',
            canonical_track=first.get('canonical_track','chatgpt'),include_subexposures='yes' if include else 'no',
            subexposure_source_signature=signature,subexposure_policy_version=VERSION,
            subexposure_plots_generated=generate_plots,source_cache_files=[str(p.relative_to(ROOT)) if p.is_relative_to(ROOT) else str(p) for p in paths.values()],
            screening_stats={'display_records':len(rows),'pooling_records':len(pool),
                'unique_display_articles':len({r.get('PMID') for r in rows}),
                'unique_pooling_articles':len({r.get('PMID') for r in pool})})
        if first.get('canonical_track')=='combined':
            from scripts.reconciled_screening_apply import digest
            result['reconciliation_manifest']=first['reconciliation_manifest']
            result['reconciliation_manifest_sha256']=first['reconciliation_manifest_sha256']
            result['reconciled_cache_rows_sha256']=digest(rows)
        for suffix in ('core','all'):
            destination=cache_path(cache_root,disease,exposure,include,suffix=='all')
            destination.parent.mkdir(parents=True,exist_ok=True)
            temporary=destination.with_suffix('.tmp')
            temporary.write_text(canonical_json(result)+'\n');temporary.replace(destination)
        return target


def build_views(cache_root, generate_plots=True):
    cache_root=Path(cache_root)
    hierarchy=hierarchy_for(cache_root)
    contexts=set()
    for path in cache_root.glob('*/*_incidence_true_core.json'):
        packet=json.loads(path.read_text());disease=packet.get('cancer') or packet.get('disease')
        exposure=packet.get('exposure') or path.parent.name
        if disease:contexts.add((disease,exposure))
    # Child-only scopes also create their ancestor views.
    for disease,exposure in list(contexts):
        for parent in {p for values in hierarchy.values() for p in values}:
            if key(exposure) in {key(c) for c in descendants(parent,hierarchy)}:
                contexts.add((disease,parent))
    # Revisit old derived contexts too, so source deletions cannot leave stale evidence.
    for mode in (False,True):
        for path in view_root(cache_root,mode).glob('*/*_incidence_true_core.json'):
            old=json.loads(path.read_text())
            if old.get('cancer') and old.get('exposure'):contexts.add((old['cancer'],old['exposure']))
    report={}
    for include in (False,True):
        mode='yes' if include else 'no'
        built=[]
        for disease,exposure in sorted(contexts):
            path=ensure_cache(cache_root,disease,exposure,include,generate_plots=generate_plots)
            if path.exists():built.append(str(path))
        report[mode]={'contexts':len(built),'cache_root':str(view_root(cache_root,include))}
    return report
