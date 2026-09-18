"""Check square exports, requested plot coordinates and live Flask plot routes."""
from pathlib import Path
from unittest.mock import patch
import hashlib,json,math,re,subprocess,sys
ROOT=Path(__file__).resolve().parents[2];sys.path.insert(0,str(ROOT))
OUT=ROOT/'outputs/diagnostic_square_log10_2026-09-17'
import numpy as np
from PIL import Image

def sha(path):return hashlib.sha256(path.read_bytes()).hexdigest()
def square(pdf):
    match=re.search(rb'/MediaBox\s*\[\s*([-\d.]+)\s+([-\d.]+)\s+([-\d.]+)\s+([-\d.]+)\s*\]',pdf.read_bytes())
    assert match,'Missing PDF page dimensions: '+str(pdf)
    x0,y0,x1,y1=map(float,match.groups());assert abs((x1-x0)-(y1-y0))<.01,str(pdf)
    with Image.open(pdf.with_suffix('.png')) as image: assert image.width==image.height,str(pdf)

def active(path):
    name=str(path.relative_to(ROOT))
    if ROOT.name=='MetaVir':return name.startswith(('Plot/subexposures/yes/','Plot/subexposures/no/'))
    if ROOT.name=='metaHeart':return 'local_screening_views/' in name
    return 'combined/provisional_ui/' in name or '/nonmalignant_extension_' in name

def main():
    report={};pdfs=[];samples={}
    if ROOT.name=='metaFemina':
        for base in ['combined/Plot','data/subexposure_views/yes/Plot','data/subexposure_views/no/Plot']:
            manifest=json.loads((ROOT/base/'parent_summary_manifest.json').read_text())
            for scope in manifest['scopes'].values():
                for name in ['effect-heterogeneity','egger-heterogeneity']:
                    entry=scope['plots'][name]
                    if entry.get('available'):
                        for filename in entry['locales'].values():pdfs.append(ROOT/base/filename)
                        samples.setdefault(name,ROOT/base/entry['locales']['en'])
        report['ui']='Verified by tests/test_summary_diagnostics.py'
    elif ROOT.name=='metaNeuro':
        audit=json.loads((OUT/'render_audit.json').read_text())
        pdfs=[(ROOT/p).with_suffix('.pdf') for p in audit['outputs']]
        import app as web
        client=web.app.test_client();checks=0
        for mode in ['yes','no']:
            response=client.get('/api/summary-plots',query_string={'include_subexposures':mode})
            assert response.status_code==200
            for path in pdfs:
                if '/'+mode+'/' not in str(path):continue
                png=path.with_suffix('.png');url='/static/'+str(png.relative_to(ROOT/'static'))
                reply=client.get(url);assert reply.status_code==200 and reply.data==png.read_bytes(),url;reply.close();checks+=1
            response.close()
        report['ui_checks']=checks
        for pdf in pdfs:
            kind='egger-heterogeneity' if '_eggers_' in pdf.name else 'effect-heterogeneity'
            samples.setdefault(kind,pdf)
    else:
        from scripts import rebuild_summary_diagnostics as rebuild, build_summary_plots as plots, diagnostic_style as style
        jobs,inputs,mismatches=rebuild.plan();assert not mismatches
        audit=json.loads((OUT/'render_audit.json').read_text());assert audit['inputs_before']==audit['inputs_after']
        for name,digest in audit['inputs_after'].items():assert sha(ROOT/name)==digest
        pdfs=[ROOT/name for name in audit['outputs']]
        largest={}
        for job in jobs:
            key=(job['kind'],job['locale'])
            if key not in largest or job['count']>largest[key]['count']:largest[key]=job
            samples.setdefault('egger-heterogeneity' if job['kind']=='egger' else 'effect-heterogeneity',job['path'])
        geometry=0
        for job in largest.values():
            eligible=plots.heterogeneity_rows(job['rows'],job['kind'])
            expected=np.array([[math.log10(float(row['eggers p-value'])) if job['kind']=='egger' else float(row['Pooled RR']),float(row['I^2 (%)'])] for row in eligible])
            def check(fig,path):
                nonlocal geometry
                width,height=fig.get_size_inches();assert abs(width-height)<1e-9
                fig.canvas.draw();ax=fig.axes[0];renderer=fig.canvas.get_renderer()
                np.testing.assert_allclose(np.concatenate([item.get_offsets() for item in ax.collections]),expected)
                panel=ax.get_window_extent(renderer);assert abs(panel.width-panel.height)<.01
                labels=ax.texts;assert len(labels)==len(eligible)
                boxes=[label.get_window_extent(renderer) for label in labels]
                for i,(label,box) in enumerate(zip(labels,boxes)):
                    assert label.get_fontsize()==10.5 and label.get_fontweight()=='bold'
                    assert panel.contains(box.x0,box.y0) and panel.contains(box.x1,box.y1)
                    assert not any(box.overlaps(other) for other in boxes[i+1:]),label.get_text()
                reference=math.log10(.05) if job['kind']=='egger' else 1
                dashed=[line for line in ax.lines if line.is_dashed()]
                assert len(dashed)==1
                np.testing.assert_allclose(dashed[0].get_xdata(),[reference,reference]);geometry+=1
            plots.SUBEXPOSURE_MODE=job['mode']
            with patch.object(style,'save_diagnostic',side_effect=check):
                plots.heterogeneity_plot(job['path'],job['rows'],job['disease'],job['kind'],job['locale'],**job['kwargs'])
        report['geometry_checks']=geometry
        import app as web
        client=web.app.test_client();checks=0
        for manifest_path in rebuild.manifest_paths():
            if not active(manifest_path):continue
            manifest=json.loads(manifest_path.read_text());mode=rebuild.mode_for(manifest_path,manifest)
            for key,scope in manifest['scopes'].items():
                for name in ['effect-heterogeneity','egger-heterogeneity']:
                    entry=scope['plots'][name]
                    if not entry.get('available'):continue
                    for locale,filename in entry['locales'].items():
                        url=f'/summary/plots/{key}/{name}'
                        response=client.get(url,query_string={'include_subexposures':mode,'lang':locale})
                        assert response.status_code==200,(url,response.status_code,response.data[:200])
                        assert response.data==(manifest_path.parent/filename).read_bytes(),(url,locale,'wrong plot version')
                        response.close();checks+=1
        for mode in ['yes','no']:
            response=client.get('/summary',query_string={'include_subexposures':mode});assert response.status_code==200;response.close()
        report['ui_checks']=checks
    for pdf in pdfs:square(pdf)
    report['square_pdf_png_pairs']=len(pdfs)
    previews={}
    for kind,pdf in samples.items():
        prefix=OUT/('preview_'+kind)
        subprocess.run(['pdftoppm','-singlefile','-scale-to','1000','-png',str(pdf),str(prefix)],check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        previews[kind]=str(prefix.with_suffix('.png'))
        if kind=='egger-heterogeneity':
            txt=subprocess.check_output(['pdftotext',str(pdf),'-'],text=True)
            assert 'log10' in txt,str(pdf)
    report['previews']=previews
    (OUT/'validation.json').write_text(json.dumps(report,indent=2)+'\n')
    print(json.dumps({'repo':ROOT.name,**report},indent=2),flush=True)

if __name__=='__main__':main()
