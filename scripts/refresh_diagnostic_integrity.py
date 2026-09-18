"""Refresh only diagnostic asset hashes in an existing reviewed Heart view."""
from pathlib import Path
import hashlib,json,shutil

def sha(path):return hashlib.sha256(path.read_bytes()).hexdigest()

def refresh(root, audit=None):
    root=Path(root);out=root/'outputs/diagnostic_square_log10_2026-09-17'
    pointer_path=root/'data/local_screening_active.json'
    if not pointer_path.exists():return
    pointer=json.loads(pointer_path.read_text())
    view=root/'data/local_screening_views'/pointer['view_id']
    assets_path=view/'output_assets.json';coverage_path=view/'screening_coverage.json'
    assets=json.loads(assets_path.read_text());coverage=json.loads(coverage_path.read_text())
    audit=audit or json.loads((out/'render_audit.json').read_text())
    changed={}
    for relative,entry in audit['outputs'].items():
        path=root/relative
        if not path.is_relative_to(view):continue
        for item,key in [(path,'pdf_sha256'),(path.with_suffix('.png'),'png_sha256')]:
            actual=sha(item)
            if actual!=entry[key]:raise ValueError('Diagnostic output changed after rendering')
            name=str(item.relative_to(root))
            if assets['assets'].get(name)!=actual:changed[name]=actual
    if changed:
        for path in [pointer_path,assets_path,coverage_path]:
            backup=out/'before_integrity'/path.relative_to(root)
            if not backup.exists():backup.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(path,backup)
        assets['assets'].update(changed)
        assets_path.write_text(json.dumps(assets,indent=2)+'\n')
        coverage['output_assets_sha256']=sha(assets_path)
        coverage_path.write_text(json.dumps(coverage,indent=2)+'\n')
        pointer['coverage_sha256']=sha(coverage_path)
        pointer_path.write_text(json.dumps(pointer,indent=2)+'\n')
    from scripts.local_screening_view import load_view
    load_view(root)
    print(f'Heart: verified active view; {len(changed)} diagnostic asset checksums refreshed.',flush=True)

if __name__=='__main__':
    import sys
    root=Path(__file__).resolve().parents[1];sys.path.insert(0,str(root));refresh(root)
