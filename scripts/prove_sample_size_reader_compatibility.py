"""Prove the reviewed default-only code transition before reader rebinding.

Run on the pre-rebinding checkout; this writes proof metadata only and never
renders, retrieves, or saves pooled scientific results.
"""
from pathlib import Path
import json,hashlib,subprocess,sys,types,difflib
from copy import deepcopy
root=(Path(sys.argv[1]) if len(sys.argv)>1 else Path(__file__).resolve().parents[1]).resolve();sys.path.insert(0,str(root))
repo=root if root.name!='metaOnco' else root.parent
prefix='metaOnco/' if root.name=='metaOnco' else ''
settings={
 'metaHeart':('ec9c1e073f0f3b72a229d3022d10398afbc0102e',['incidence_settings.py','app.py'],['Plot/preprint_recovery/subexposures_yes/preprints_included','Plot/preprint_recovery/subexposures_no/preprints_included']),
 'metaNeuro':('e5e30eada1824b676a0b0f5494ecf3972c0a9e41',['case_settings.py','app.py'],['static/summary_plots/yes/preprints_included','static/summary_plots/no/preprints_included']),
 'metaOnco':('7eccdaeb3cd3843732195e085c679aefa93dcd7c',['analysis.py','app.py'],['plots/preprints_included']),
}
revision,codes,namespaces=settings[root.name]
def sha(data):return hashlib.sha256(data).hexdigest()
def mapping_sha(value):return sha(json.dumps(value,sort_keys=True,separators=(',',':')).encode())
def old_source(name):return subprocess.check_output(['git','-C',str(repo),'show',revision+':'+prefix+name])
def load(name,source):
 module=types.ModuleType(name);module.__file__=str(root/({'old_reader':'analysis.py','new_reader':'analysis.py'}.get(name,name) if root.name=='metaOnco' else ('incidence_settings.py' if root.name=='metaHeart' else 'case_settings.py')))
 sys.modules[name]=module;exec(compile(source,module.__file__,'exec'),module.__dict__);return module
transitions={}
for name in codes:
 old=old_source(name);new=(root/name).read_bytes()
 transitions[name]={'historical_revision':revision,'historical_path':prefix+name,'old_sha256':sha(old),'new_sha256':sha(new),
                    'reviewed_diff':''.join(difflib.unified_diff(old.decode().splitlines(True),new.decode().splitlines(True),fromfile='historical/'+name,tofile='current/'+name))}
normalizer=codes[0];old=old_source(normalizer);new=(root/normalizer).read_bytes()
if root.name=='metaNeuro':expected=old.replace(b"keep_latest = values.get('keep_latest_cohort', False)",b"keep_latest = values.get('keep_latest_cohort', True)")
else:expected=old.replace(b"'keep_latest_cohort': False",b"'keep_latest_cohort': True")
assert expected==new,'Normalizer changed beyond reviewed default metadata'
oldmodule=load('old_reader',old);newmodule=load('new_reader',new)
cases=[]
if root.name=='metaOnco':
 import preprint_ui
 strict_bound=preprint_ui._bound_file
 def reviewed_code_bound(repo_root,relative,digest):
  if relative=='analysis.py' and digest==transitions['analysis.py']['old_sha256']:
   path=Path(repo_root).resolve()/relative
   assert sha(path.read_bytes())==transitions['analysis.py']['new_sha256']
   return path
  return strict_bound(repo_root,relative,digest)
 preprint_ui._bound_file=reviewed_code_bound
 try:
  for mode in ['yes','no']:
   filename='metaonco.json' if mode=='yes' else 'metaonco_no.json'
   snapshot=json.loads((root/'data'/filename).read_text())
   for latest in [False,True]:
    values={'keep_latest_cohort':latest,'include_preprints':True}
    left=oldmodule.normalize_settings(values,snapshot['baselines']);right=newmodule.normalize_settings(values,snapshot['baselines'])
    left['include_subexposures']=right['include_subexposures']=mode
    assert left==right
    a=oldmodule.project_snapshot(snapshot,left);b=newmodule.project_snapshot(snapshot,right)
    assert a['results']==b['results'] and a['baseline_by_cancer']==b['baseline_by_cancer'] and a['analysis_settings']==b['analysis_settings']
    # Only the intentionally changed default-selection notice is different.
    a['settings_catalog']['defaults']['keep_latest_cohort']=b['settings_catalog']['defaults']['keep_latest_cohort']
    assert a==b
    cases.append({'include_subexposures':mode,'keep_latest_cohort':latest,'include_preprints':True,'pair_count':len(a['results']),
                  'scientific_results_sha256':mapping_sha(a['results']),'baseline_sha256':mapping_sha(a['baseline_by_cancer']),'matched':True})
 finally:preprint_ui._bound_file=strict_bound
elif root.name=='metaHeart':
 for latest in [False,True]:
  for sex in ['both','female','male']:
   values={'keep_latest_cohort':latest,'include_preprints':True,'sex':sex}
   a=oldmodule.normalize_settings(values);b=newmodule.normalize_settings(values);assert a==b
   baselines=[]
   for disease in newmodule.incidence_catalog()['diseases']:
    left=oldmodule.resolve_incidence(disease['label'],a);right=newmodule.resolve_incidence(disease['label'],b);assert left==right
    baselines.append(left)
   cases.append({'keep_latest_cohort':latest,'include_preprints':True,'sex':sex,'normalized_settings_sha256':mapping_sha(a),'baseline_sha256':mapping_sha(baselines),'matched':True})
else:
 for latest in [False,True]:
  for sex in ['both','female','male']:
   for manual in [None,3.0]:
    values={'keep_latest_cohort':latest,'include_preprints':True,'incidenceSex':sex,'baselineRiskPercent':manual}
    a=oldmodule.normalize_settings(values);b=newmodule.normalize_settings(values);assert a==b
    cases.append({'keep_latest_cohort':latest,'include_preprints':True,'sex':sex,'manual_risk_percent':manual,'normalized_settings_sha256':mapping_sha(a),'matched':True})
manifest_path=root/'data/preprint_recovery/active_manifest.json';manifest=json.loads(manifest_path.read_text());noncode={}
manifest_code=['analysis.py'] if root.name=='metaOnco' else []
for source in [manifest,*manifest.get('contexts',[])]:
 for name,digest in (source.get('baseline_files') or {}).items():
  if name not in manifest_code:
   assert sha((root/name).read_bytes())==digest,(name,'baseline drift')
   noncode[name]=digest
 if source.get('native_rows_file'):
  name,digest=source['native_rows_file'],source['native_rows_sha256'];assert sha((root/name).read_bytes())==digest;noncode[name]=digest
proof={'schema_version':1,'metadata_only':True,'repository':root.name,
       'reason':'Earlier app-navigation and default-selection code changes invalidated reader bindings; no saved scientific generation is performed.',
       'code_transitions':transitions,'manifest_code_bindings':manifest_code,'manifest_sha256_before':sha(manifest_path.read_bytes()),
       'noncode_bindings_sha256':mapping_sha(noncode),
       'scientific_equivalence':{'passed':True,'explicit_modes':[False,True],'normalizer_only_reviewed_default_change':True,
         'pooling_and_conversion_implementations_changed':False,'in_memory_only':True,'cases':cases},'namespaces':{}}
for namespace in namespaces:
 path=root/namespace/'preprint_view_seal.json';seal=json.loads(path.read_text())
 for name,transition in transitions.items():assert seal['producing_code'][name]==transition['old_sha256'],(namespace,name,'unexpected prior codebinding')
 proof['namespaces'][namespace]={'seal_sha256_before':sha(path.read_bytes()),'assets_sha256':mapping_sha(seal['assets'])}
out=root/'data/preprint_recovery/release_verification/sample_size_reader_binding_proof.json';out.parent.mkdir(parents=True,exist_ok=True);out.write_text(json.dumps(proof,indent=2)+'\n')
print(root.name,'proof written;',len(cases),'explicit-mode invariance cases',flush=True)
