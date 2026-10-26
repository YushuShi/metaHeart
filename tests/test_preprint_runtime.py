"""Opt-in composition precedes Heart selection and never changes saved bytes."""
import hashlib,json
from pathlib import Path
import pytest
import app as web
import cvd_summary as dots


def bind_article_gate(root,context):
    record={'pmid':context['publication_anchor']['pmid'],'availability':'pmcid_missing',
        'preprint_fetch_allowed':True,'model_dispatch_authorized':True,
        'saved_any_track_checked':True,'saved_any_track_full_text_available':False,
        'any_track_gate_record_sha256':'a'*64}
    path=root/'article_gate.json';path.write_text(json.dumps({'schema_version':1,'records':[record]}))
    digest=hashlib.sha256(json.dumps(record,sort_keys=True,ensure_ascii=False,separators=(',',':'),allow_nan=False).encode()).hexdigest()
    context['article_availability_gate']={'path':'article_gate.json','sha256':hashlib.sha256(path.read_bytes()).hexdigest(),'record_sha256':digest,'pmid':record['pmid']}


def release(root,baseline,rows):
    p=Path(root)/'data/preprint_recovery/active_manifest.json';p.parent.mkdir(parents=True)
    selector={'source_repo':'metaHeart','disease':'Cardiovascular disease','exposure':'coffee','outcome':'Incidence','include_subexposures':'no','source_variant':'combined'}
    context={'context_id':'test','selector':selector,'operation':'add','original_record_ids':[],'review':{'status':'adjudicated','decision':'include'},'baseline_files':{str(baseline.relative_to(root)):hashlib.sha256(baseline.read_bytes()).hexdigest()},'publication_anchor':{'pmid':'987654','journal_publication_date':'2024-05-01'},'preprint_source':{'id':'PPRtest','source_sha256':'f'*64,'version':'1'},'native_rows':rows}
    bind_article_gate(Path(root),context)
    p.write_text(json.dumps({'schema_version':1,'status':'complete','contexts':[context]}))


def native():
    return {'Effect ID':'preprint:test','PMID':'987654','Study':'Test 2024','Effect Type':'RR','Effect Size':.8,'Lower CI':.7,'Upper CI':.9,'Sample Size':1000,'Quality Score':'Good','Design':'Cohort','exposure_measurement_type':'dietary_intake'}


def test_reanalysis_canonicalizes_values_and_keeps_deselection(tmp_path,monkeypatch):
    base=tmp_path/'baseline.json';base.write_text('{}');release(tmp_path,base,[native()]);monkeypatch.setattr(web,'BASE_DIR',str(tmp_path))
    data={'analysis_settings':{'include_preprints':True},'include_subexposures':'no'}
    with web.app.test_request_context('/analyze',method='POST',json=data):
        rows,audit=web.compose_heart_preprints([],data,'Cardiovascular disease','Coffee',True)
        assert rows[0]['Effect Size']==.8 and audit['applied_contexts']
        rows[0]['Effect Size']=99
        selected,_=web.compose_heart_preprints(rows,data,'Cardiovascular disease','Coffee')
        assert selected[0]['Effect Size']==.8
        assert web.compose_heart_preprints([],data,'Cardiovascular disease','Coffee')[0]==[]
        with pytest.raises(ValueError):web.compose_heart_preprints(selected,{'analysis_settings':{}},'Cardiovascular disease','Coffee')


def test_dot_recovers_empty_source_before_native_selection(tmp_path,monkeypatch):
    cache=tmp_path/'Cached_results/coffee';cache.mkdir(parents=True);path=cache/'cardiovascular_disease_incidence_true_all.json'
    path.write_text(json.dumps({'disease':'Cardiovascular disease','exposure':'coffee','outcome':'Incidence','include_subexposures':'no','studies':[]}));before=path.read_bytes();release(tmp_path,path,[native()])
    monkeypatch.setattr(dots,'ROOT',tmp_path);monkeypatch.setattr(dots,'exposure_labels',lambda:{'coffee':'Coffee'});dots._cached_sources.cache_clear()
    assert dots._cached_sources(str(cache.parent),'no',(),False)==()
    contexts=dots._cached_sources(str(cache.parent),'no',(),True)
    assert contexts[0]['combined'][0]['Effect ID']=='preprint:test'
    assert contexts[0]['dietary'][0]['preprint_derived'] is True
    assert path.read_bytes()==before


def test_navy_marks_only_actual_preprint_rows():
    import pandas as pd
    from scripts.interactive_plot_layout import render_forest
    frame=pd.DataFrame([{'group':'Peer reviewed','est':.2,'lb':.1,'ub':.3,'value':'1.2 (1.1, 1.3)'},
                        {'group':'Recovered','est':.3,'lb':.1,'ub':.5,'value':'1.3 (1.1, 1.5)','preprint_derived':True}])
    before=frame.copy(deep=True)
    axis=render_forest(frame,xlabel='Log effect',title='Test',numeric_column='value',numeric_header='Estimate',height=5)
    texts={text.get_text():text.get_color() for text in axis.figure.axes[0].texts}
    assert texts['Peer reviewed']!='#000080'
    assert texts['Recovered [preprint]']=='#000080'
    assert axis.lines[0].get_color()=='#377d97'
    assert axis.lines[2].get_color()=='#000080'
    pd.testing.assert_frame_equal(frame,before)


def test_optional_summary_paths_never_enter_sealed_interim_view(tmp_path):
    from scripts.preprint_summary_paths import output_root,summary_base
    cache=tmp_path/'data/local_screening_views/reviewed/Subexposure_views/no/Cached_results'
    active_plot=tmp_path/'data/local_screening_views/reviewed/Plot/subexposures_no/cohort_latest'
    assert output_root(tmp_path,cache,active_plot)==summary_base(tmp_path,'no')/'cohort_latest'
    staging=tmp_path/'preview/subexposures_no'
    assert output_root(tmp_path,cache,staging)==staging
