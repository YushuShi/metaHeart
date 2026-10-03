import json
from pathlib import Path
import sys
import subprocess
import copy
from datetime import date
from types import SimpleNamespace
import pytest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from automation import monthly_release as release
from automation import monthly_pipeline as pipeline

def test_publish_allowlist_covers_saved_release_artifacts():
    expected = {
        'Cached_results', 'combined', 'Plot', 'static',
        'data/local_screening_views', 'data/local_screening_active.json',
    }
    assert expected <= set(release.PUBLISHED_RESULT_ROOTS)
    assert set(release.PUBLISHED_RESULT_ROOTS) <= set(release.ALLOWED_ROOTS)

def config_for(root):
    config={'repository':'testMeta','bootstrap':{'last_successful_publication_date':'2026-06-30','provenance':'audited baseline'},'discovery_args':[],
            'validation_commands':[['{python}','-m','unittest']]}
    pipeline.atomic_json(root/'automation/monthly_config.json',config)
    return config

def save_run(root,config,run_id='2026-08-01_2026-08-27'):
    start,end=run_id.split('_')
    active={'repository':'testMeta','run_id':run_id,'start_date':start,'end_date':end}
    pipeline.atomic_json(root/pipeline.ACTIVE_PATH,active)
    run=root/'data/monthly_updates'/run_id
    pipeline.atomic_json(run/pipeline.MANIFEST_FILENAME,{'repository':'testMeta','run_id':run_id,'start_date':start,'end_date':end,'config_sha256':pipeline.digest_json(config),'status':'failed'})
    pipeline.atomic_json(run/'candidates.json',{'articles':[{'pmid':'123'}]})
    return run

def test_checkpoint_paths_are_confined_to_noncredential_audits():
    assert release.safe_checkpoint_path('data/monthly_updates/2026-08-30_2026-09-27/candidates.json')
    assert not release.safe_checkpoint_path('../data/monthly_updates/x.json')
    assert not release.safe_checkpoint_path('/data/monthly_updates/x.json')
    assert not release.safe_checkpoint_path('data/monthly_updates/mykey.env')
    assert not release.safe_checkpoint_path('.git/config')

def test_checkpoint_contains_only_latest_automation_run(tmp_path,monkeypatch):
    monkeypatch.setattr(release,'ROOT',tmp_path)
    config=config_for(tmp_path)
    old=tmp_path/'data/monthly_updates/all_history_through_2026-08-29'
    old.mkdir(parents=True);(old/'candidates.json').write_text('{}')
    active=save_run(tmp_path,config,'2026-08-30_2026-09-27')
    (active/'mykey.env').write_text('DO_NOT_COPY=example')
    (active/'escape.json').symlink_to(old/'candidates.json')
    release.checkpoint()
    saved=tmp_path/'.monthly-checkpoint/data/monthly_updates/2026-08-30_2026-09-27'
    assert (saved/'candidates.json').exists()
    assert not (saved/'mykey.env').exists()
    assert not (saved/'escape.json').exists()
    assert not (tmp_path/'.monthly-checkpoint/data/monthly_updates/all_history_through_2026-08-29').exists()

def test_checkpoint_keeps_verified_html_sources_and_database_wal(tmp_path,monkeypatch):
    monkeypatch.setattr(release,'ROOT',tmp_path)
    config=config_for(tmp_path);run=save_run(tmp_path,config)
    (run/'article.html').write_text('<article>Source body</article>')
    (run/'queries.sqlite3-wal').write_bytes(b'journal')
    release.checkpoint()
    saved=tmp_path/'.monthly-checkpoint'/run.relative_to(tmp_path)
    assert (saved/'article.html').read_text()=='<article>Source body</article>'
    assert (saved/'queries.sqlite3-wal').read_bytes()==b'journal'

@pytest.mark.parametrize('nested',[False,True])
def test_restore_replaces_completed_pointer_and_keeps_committed_watermark(tmp_path,monkeypatch,nested):
    root=tmp_path/'repo';root.mkdir();monkeypatch.setattr(release,'ROOT',root)
    config=config_for(root)
    pipeline.atomic_json(root/pipeline.STATE_PATH,{'repository':'testMeta','status':'completed','run_id':'2026-07-01_2026-07-31','last_successful_publication_date':'2026-07-31'})
    pipeline.atomic_json(root/pipeline.ACTIVE_PATH,{'repository':'testMeta','run_id':'2026-07-01_2026-07-31','start_date':'2026-07-01','end_date':'2026-07-31'})
    before=(root/pipeline.STATE_PATH).read_bytes()
    artifact=tmp_path/'download';payload=artifact/'.monthly-checkpoint' if nested else artifact
    save_run(payload,config)
    pipeline.atomic_json(payload/pipeline.STATE_PATH,{'repository':'testMeta','status':'completed','last_successful_publication_date':'2026-08-27'})
    pipeline.atomic_json(payload/'data/monthly_automation/archives.json',{'uncommitted_index':'must not restore without its committed chunks'})
    assert release.restore_checkpoint(artifact,config)>0
    assert (root/pipeline.STATE_PATH).read_bytes()==before
    assert not (root/'data/monthly_automation/archives.json').exists()
    window=pipeline.publication_window(root,config,date(2026,9,28))
    assert window['resumed'] is True
    assert (window['start_date'],window['end_date'])==('2026-08-01','2026-08-27')

def test_restore_ignores_old_failed_artifact_after_later_success(tmp_path,monkeypatch):
    root=tmp_path/'repo';root.mkdir();monkeypatch.setattr(release,'ROOT',root)
    config=config_for(root)
    pipeline.atomic_json(root/pipeline.STATE_PATH,{'repository':'testMeta','status':'completed','last_successful_publication_date':'2026-08-27'})
    artifact=tmp_path/'download';save_run(artifact,config)
    assert release.restore_checkpoint(artifact,config)==0
    assert not (root/pipeline.ACTIVE_PATH).exists()

def test_restore_does_not_overwrite_human_edited_report(tmp_path,monkeypatch):
    root=tmp_path/'repo';root.mkdir();monkeypatch.setattr(release,'ROOT',root)
    config=config_for(root);config['bootstrap']['last_successful_publication_date']='2026-07-31'
    artifact=tmp_path/'download';save_run(artifact,config)
    relative=Path('data/monthly_reports/2026-08-01_2026-08-27/monthly_discrepancies.csv')
    (root/relative).parent.mkdir(parents=True);(root/relative).write_text('HumanDecision\nEXCLUDE\n')
    (artifact/relative).parent.mkdir(parents=True);(artifact/relative).write_text('HumanDecision\n\n')
    with pytest.raises(RuntimeError,match='differs from an existing'):
        release.restore_checkpoint(artifact,config)
    assert (root/relative).read_text()=='HumanDecision\nEXCLUDE\n'
    assert not (root/'data/monthly_updates/2026-08-01_2026-08-27/candidates.json').exists()

def test_restore_rejects_path_through_symlink_outside_checkout(tmp_path,monkeypatch):
    root=tmp_path/'repo';root.mkdir();monkeypatch.setattr(release,'ROOT',root)
    config=config_for(root);config['bootstrap']['last_successful_publication_date']='2026-07-31'
    artifact=tmp_path/'download';save_run(artifact,config)
    outside=tmp_path/'outside';outside.mkdir()
    (root/'data').mkdir();(root/'data/monthly_updates').symlink_to(outside,target_is_directory=True)
    with pytest.raises(pipeline.PipelineError,match='within this repository'):
        release.restore_checkpoint(artifact,config)
    assert not list(outside.iterdir())

@pytest.mark.parametrize('archived',[False,True])
def test_publish_stages_ignored_current_packets_but_not_old_ignored_history(tmp_path,monkeypatch,archived):
    monkeypatch.setattr(release,'ROOT',tmp_path);monkeypatch.chdir(tmp_path)
    subprocess.run(['git','init','-q'],check=True)
    config=config_for(tmp_path)
    if archived:
        from automation import monthly_archives
        config['adapter']='neuro'
        pipeline.atomic_json(tmp_path/'automation/monthly_config.json',config)
        original_pack=monthly_archives.pack_run
        monkeypatch.setattr(monthly_archives,'pack_run',lambda root,config,run_id:original_pack(root,config,run_id,threshold=20,chunk_size=100))
    run=save_run(tmp_path,config)
    report=tmp_path/'monthlyHumanReview'/(run.name+'.csv')
    report.parent.mkdir(parents=True);report.write_text('ContextID,HumanDecision\n')
    pipeline.atomic_json(run/'monthly_application_gate.json',{})
    pipeline.atomic_json(tmp_path/pipeline.STATE_PATH,{'status':'completed'})
    manifest=pipeline.read_json(run/pipeline.MANIFEST_FILENAME)
    manifest.update(raw_packet_sha256={'candidates.json':pipeline.sha256(run/'candidates.json')},review_artifacts_sha256={str(report.relative_to(tmp_path)):pipeline.sha256(report)})
    pipeline.atomic_json(run/pipeline.MANIFEST_FILENAME,manifest)
    (tmp_path/'.gitignore').write_text('/data/monthly_updates/*\n/data/monthly_reports/*\n/static/*\n/monthlyHumanReview/*\n')
    old=tmp_path/'data/monthly_updates/all_history_old/large_ignored_source.json'
    old.parent.mkdir();old.write_text('{}')
    pushed=[];original=release.command
    def fake_external(argv,**kwargs):
        if argv[:3]==[sys.executable,'-m','automation.monthly_pipeline']:
            return SimpleNamespace(stdout='',returncode=0)
        if argv[:2]==['git','push']:
            pushed.append(argv);return SimpleNamespace(stdout='',returncode=0)
        return original(argv,**kwargs)
    monkeypatch.setattr(release,'command',fake_external)
    release.publish('Owner/testMeta','main')
    tracked=set(subprocess.run(['git','ls-files'],check=True,text=True,capture_output=True).stdout.splitlines())
    candidate_relative=str((run/'candidates.json').relative_to(tmp_path))
    if archived:
        assert candidate_relative not in tracked
        assert monthly_archives.INDEX in tracked
        index=monthly_archives.load_index(tmp_path)
        for entry in index['entries'].values():
            assert all(chunk['path'] in tracked for chunk in entry['chunks'])
        (run/'candidates.json').unlink()
        assert monthly_archives.hydrate_run(tmp_path,config,run.name)>=1
        assert pipeline.sha256(run/'candidates.json')==manifest['raw_packet_sha256']['candidates.json']
    else:
        assert candidate_relative in tracked
        assert str(report.relative_to(tmp_path)) in tracked
    assert pipeline.STATE_PATH in tracked
    assert str(old.relative_to(tmp_path)) not in tracked
    assert pushed==[['git','push','origin','HEAD:main']]


def test_checkpoint_and_restore_keep_only_active_root_review(tmp_path,monkeypatch):
    root=tmp_path/'repo';root.mkdir();monkeypatch.setattr(release,'ROOT',root)
    config=config_for(root);config['bootstrap']['last_successful_publication_date']='2026-07-31'
    pipeline.atomic_json(root/'automation/monthly_config.json',config)
    run=save_run(root,config)
    relative=Path('monthlyHumanReview')/(run.name+'.csv')
    (root/relative).parent.mkdir();(root/relative).write_text('human_decision,comment\nHOLD,reviewed\n')
    historical=root/'monthlyHumanReview/2026-01-01_2026-01-31.csv';historical.write_text('old')
    release.checkpoint()
    artifact=root/'.monthly-checkpoint'
    assert (artifact/relative).read_bytes()==(root/relative).read_bytes()
    assert not (artifact/historical.relative_to(root)).exists()
    (root/relative).unlink()
    assert release.restore_checkpoint(artifact,config)>0
    assert (root/relative).read_text()=='human_decision,comment\nHOLD,reviewed\n'
    (root/relative).write_text('human new edit')
    with pytest.raises(RuntimeError,match='differs from an existing'):
        release.restore_checkpoint(artifact,config)
    assert (root/relative).read_text()=='human new edit'


def test_staged_integrity_rejects_git_line_ending_conversion(tmp_path, monkeypatch):
    monkeypatch.setattr(release, 'ROOT', tmp_path)
    subprocess.run(['git', 'init', '-q', str(tmp_path)], check=True)
    (tmp_path / '.gitattributes').write_text('* text=auto\n')
    review = tmp_path / 'monthlyHumanReview/window.csv'
    review.parent.mkdir()
    review.write_bytes(b'context_id,comment\r\n1,Review required\r\n')
    subprocess.run(['git', '-C', str(tmp_path), 'add', '--', str(review)], check=True, capture_output=True)
    with pytest.raises(RuntimeError, match='Staged release artifact differs'):
        release.verify_staged_artifact('monthlyHumanReview/window.csv')
    review.write_bytes(b'context_id,comment\n1,Review required\n')
    subprocess.run(['git', '-C', str(tmp_path), 'add', '--', str(review)], check=True, capture_output=True)
    release.verify_staged_artifact('monthlyHumanReview/window.csv')
    review.write_bytes(b'context_id,comment\n1,Edited after validation\n')
    with pytest.raises(RuntimeError, match='Staged release artifact differs'):
        release.verify_staged_artifact('monthlyHumanReview/window.csv')
