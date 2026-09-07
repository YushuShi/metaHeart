#!/usr/bin/env python
"""Build both hierarchy modes and matching summary figures without model calls."""
import argparse
import hashlib
import json
import os
import sys
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from scripts.subexposure_views import build_views, view_root
from scripts.build_summary_plots import build

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--cache-root',type=Path,default=ROOT/'Cached_results')
    parser.add_argument('--plot-root',type=Path,default=ROOT/'Plot')
    parser.add_argument('--languages',nargs='+')
    parser.add_argument('--skip-forest-plots',action='store_true')
    args=parser.parse_args()
    os.chdir(ROOT)
    sources={str(p):hashlib.sha256(p.read_bytes()).hexdigest() for p in args.cache_root.glob('*/*.json')}
    report={'views':build_views(args.cache_root,not args.skip_forest_plots),'summaries':{}}
    for mode in ('yes','no'):
        folder=args.plot_root/('subexposures_'+mode)
        manifest=build(view_root(args.cache_root,mode=='yes'),folder,tuple(args.languages) if args.languages else None)
        manifest['include_subexposures']=mode
        manifest['eligibility_note']='Include subexposures: '+mode+'. '+manifest.get('eligibility_note','')
        (folder/'summary_manifest.json').write_text(json.dumps(manifest,indent=2)+'\n')
        report['summaries'][mode]={'plot_root':str(folder),'scopes':len(manifest['scopes']),
            'plots':sum(bool(p['available']) for scope in manifest['scopes'].values() for p in scope['plots'].values()),
            'exposure_estimates':sum(scope['workbooks']['combined']['exposure_count'] for scope in manifest['scopes'].values())}
    report['source_caches_unchanged']=all(hashlib.sha256(Path(p).read_bytes()).hexdigest()==value for p,value in sources.items())
    assert report['source_caches_unchanged']
    folder=ROOT/'data/subexposure_views_2026-09-05';folder.mkdir(parents=True,exist_ok=True)
    (folder/'application_report.json').write_text(json.dumps(report,indent=2)+'\n')
    print(json.dumps(report,indent=2))

if __name__=='__main__':main()
