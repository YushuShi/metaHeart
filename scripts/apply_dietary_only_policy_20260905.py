#!/usr/bin/env python3
"""Offline saved-effective measurement migration; never edits raw model packets."""
from pathlib import Path
import copy
import hashlib
import json
import shutil
import sys
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from scripts.dietary_only_policy import apply_row, apply_record, AUDIT_FIELDS, ALIASES, config
AUDIT=ROOT/'data/dietary_only_policy_2026-09-05'


def digest(path):return hashlib.sha256(path.read_bytes()).hexdigest()


def without_measurement(value):
    if isinstance(value,list):return [without_measurement(v) for v in value]
    if isinstance(value,dict):return {k:without_measurement(v) for k,v in value.items() if k not in set(AUDIT_FIELDS)|set(ALIASES)}
    return value


def main():
    effective=[]
    protected=[]
    for kind in ('monthly_updates','claude_gemini_screening'):
        for p in (ROOT/'data'/kind).glob('*/*.json'):
            if p.name=='effective_final_screening.json':effective.append(p)
            else:protected.append(p)
    if (ROOT/'combined/final_screening.json').exists():effective.append(ROOT/'combined/final_screening.json')
    before_raw={str(p.relative_to(ROOT)):digest(p) for p in protected}
    changes=[]
    for rel in ('Cached_results','ClaudeGemini_results','combined/Cached_results'):
        for p in (ROOT/rel).glob('*/*.json'):
            packet=json.loads(p.read_text());before=copy.deepcopy(packet)
            exposure=packet.get('exposure') or p.parent.name
            packet['studies']=[apply_row(row,exposure) for row in packet.get('studies',[])]
            if packet!=before:save(p,before,packet,changes,'cache')
    for p in effective:
        packet=json.loads(p.read_text());before=copy.deepcopy(packet)
        packet['results']=[apply_record(row,row.get('exposure')) for row in packet.get('results',[])]
        if packet!=before:save(p,before,packet,changes,'effective_screening')
    assert all(digest(ROOT/p)==value for p,value in before_raw.items())
    report={'policy_id':config()['policy_id'],'approved_names':len(config()['exposures']),
            'changed_files':len(changes),'changes':changes,'protected_raw_files':len(before_raw),
            'raw_hashes_unchanged':True,'raw_sha256':before_raw,'nonmeasurement_fields_unchanged':True,
            'new_screening_results_generated':False}
    AUDIT.mkdir(parents=True,exist_ok=True)
    (AUDIT/'application_report.json').write_text(json.dumps(report,indent=2)+'\n')
    print(json.dumps({k:v for k,v in report.items() if k not in ('changes','raw_sha256')},indent=2))


def save(path,before,after,changes,kind):
    assert without_measurement(before)==without_measurement(after),path
    backup=AUDIT/'originals'/path.relative_to(ROOT)
    if not backup.exists():
        backup.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(path,backup)
    key='studies' if kind=='cache' else 'results'
    count=sum(a!=b for a,b in zip(before.get(key,[]),after.get(key,[])))
    path.write_text(json.dumps(after,ensure_ascii=False,indent=2,allow_nan=False)+'\n')
    changes.append({'path':str(path.relative_to(ROOT)),'kind':kind,'changed_records':count,'before_sha256':digest(backup),'after_sha256':digest(path)})

if __name__=='__main__':main()
