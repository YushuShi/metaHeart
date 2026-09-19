"""Validate the reversible, local-only selection of reviewed interim results."""
import hashlib,json,os,re
from pathlib import Path


def _file_sha256(path):
    with path.open('rb') as handle:
        return hashlib.file_digest(handle, 'sha256').hexdigest()


def load_view(base_dir, *, selection=None):
    root=Path(base_dir).resolve();active=root/'data/local_screening_active.json'
    if selection is None:
        if os.environ.get('METAHEART_DISABLE_INTERIM_VIEW')=='1' or not active.exists():return {}
        selection=json.loads(active.read_text())
    view_id=selection.get('view_id','')
    if selection.get('schema_version')!=1 or not re.fullmatch(r'[a-z0-9][a-z0-9_-]*',view_id):raise ValueError('Invalid local interim view selection')
    directory=(root/'data/local_screening_views'/view_id).resolve()
    if not directory.is_relative_to((root/'data/local_screening_views').resolve()):raise ValueError('Local interim view escapes its allowed directory')
    path=directory/'screening_coverage.json';raw=path.read_bytes()
    if hashlib.sha256(raw).hexdigest()!=selection.get('coverage_sha256'):raise ValueError('Local screening coverage receipt changed')
    coverage=json.loads(raw)
    if coverage.get('view_id')!=view_id or coverage.get('status')!='screening_incomplete' or coverage.get('full_campaign_complete') is not False:raise ValueError('Interim coverage must remain explicitly incomplete')
    counts=[coverage.get(key) for key in ('paired_reconciled_contexts','original_r1_pass_contexts','original_r1_contexts')]
    if any(type(value) is not int for value in counts) or not 0<=counts[0]<=counts[1]<=counts[2]:raise ValueError('Invalid interim screening coverage counts')
    for key,name in [('cache_root','Cached_results'),('plot_root','Plot')]:
        resolved=(root/coverage[key]).resolve()
        if resolved!=directory/name or not resolved.is_dir():raise ValueError('Invalid interim results directory')
    manifest_path=directory/'output_assets.json'
    raw_manifest=manifest_path.read_bytes()
    if hashlib.sha256(raw_manifest).hexdigest()!=coverage.get('output_assets_sha256'):raise ValueError('Interim output manifest changed')
    manifest=json.loads(raw_manifest)
    if manifest.get('schema_version')!=1 or manifest.get('view_id')!=view_id or not isinstance(manifest.get('assets'),dict):raise ValueError('Invalid interim output manifest')
    asset_roots=(directory,(root/'static/local_screening'/view_id).resolve())
    excluded={path,manifest_path}
    actual={str(item.relative_to(root)) for folder in asset_roots if folder.exists() for item in folder.rglob('*') if item.is_file() and item not in excluded}
    if actual!=set(manifest['assets']):raise ValueError('Interim output asset inventory changed')
    for relative,digest in manifest['assets'].items():
        asset=(root/relative).resolve()
        if not any(asset.is_relative_to(folder) for folder in asset_roots) or asset in excluded:raise ValueError('Interim asset escapes its allowed directory')
        if _file_sha256(asset)!=digest:
            with asset.open('rb') as handle:prefix=handle.read(43)
            if prefix.startswith(b'version https://git-lfs.github.com/spec/v1'):
                raise ValueError('Interim output asset is an unresolved Git LFS pointer: '+relative)
            raise ValueError('Interim output asset changed: '+relative)
    return {'directory':str(directory),'cache_root':str(directory/'Cached_results'),'plot_root':str(directory/'Plot'),'coverage':coverage}


def public_coverage(view):
    return {key:view.get('coverage',{}).get(key) for key in ('status','title','notice','interim','full_campaign_complete','original_r1_contexts','original_r1_pass_contexts','paired_reconciled_contexts','duplicate_review_holds','updated_at')} if view else None
