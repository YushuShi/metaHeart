"""Offline current-window independent review and durable CSV contracts."""
import csv
import json
from pathlib import Path
from types import SimpleNamespace
import pytest
from automation import monthly_parallel as parallel
from automation import monthly_review_csv as queue
from automation import monthly_adjudication as adjudication


def packet(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value))


@pytest.fixture
def run(tmp_path):
    folder=tmp_path/'data/monthly_updates/2026-09-01_2026-09-30'
    contexts=[{'context_id':f'{pmid}|Tea|Cancer','exposure':'Tea','cancer':'Cancer','outcome':'Incidence'} for pmid in ('1','2')]
    packet(folder/'candidates.json', {'publication_date_end':'2026-09-30','articles':[{'pmid':str(i),'title':'Tea cohort','abstract':'Original abstract','candidate_contexts':[c]} for i,c in enumerate(contexts,1)]})
    packet(folder/'first_screen.json', {'model':'primary-r1','results':[dict(c,pmid=str(i),decision='PASS' if i==1 else 'FAIL') for i,c in enumerate(contexts,1)]})
    row=dict(contexts[0],pmid='1',eligibility='INCLUDE',extraction={'effect_size':.8,'effect_type':'HR','ci_lower':.7,'ci_upper':.9,'total_n':100},jbi={'grade':'Good'},reason='Reviewed primary abstract')
    packet(folder/'second_screen.json', {'model':'primary-r2','results':[row]})
    packet(folder/'full_text_review.json', {'model':'primary-r3','results':[]})
    packet(folder/'final_screening.json', {'results':[dict(row,final_status='INCLUDE_META')]})
    return tmp_path,folder,row


def fake_driver(row, fail=False):
    def r2(out,client):
        if fail: raise RuntimeError('private provider message')
        packet(out/'claude_r2_results.json', {'results':[dict(row,full_text_eligible=False,extraction=dict(row['extraction'],effect_size=.9))]})
    return SimpleNamespace(CLAUDE_R2_MODEL='claude-opus-5',GEMINI_R3_MODEL='gemini-3.7-flash',run_r2=r2,run_r3=lambda out,client:packet(out/'gemini_r3_results.json',{'results':[]}),write_outputs_and_state=lambda *a,**k:{'complete':True})


def test_scopes_only_current_pass_and_preserves_primary(run):
    root,folder,row=run
    before={p.name:p.read_bytes() for p in folder.glob('*.json')}
    result=parallel.run_parallel(root,folder,driver=fake_driver(row),client=object())
    assert result['complete'] and result['expected_r2']==1
    assert all((folder/name).read_bytes()==value for name,value in before.items())
    seed=parallel.read(folder/'monthly_parallel/r1_pass_candidates.json')
    assert [a['pmid'] for a in seed['articles']]==['1']
    compared=parallel.read(folder/parallel.COMPARISON)['records'][0]
    assert compared['different_fields']==['extraction.effect_size']
    assert compared['claude_gemini']['model']=='claude-opus-5'
    assert result['artifact_sha256']


def test_failure_is_operational_and_never_fabricates_review(run):
    root,folder,row=run
    result=parallel.run_parallel(root,folder,driver=fake_driver(row,True),client=object())
    assert not result['complete'] and result['operational_error_type']=='RuntimeError'
    assert result['missing_context_ids']==['1|Tea|Cancer']
    assert parallel.read(folder/parallel.COMPARISON)['records']==[]
    assert 'private provider' not in (folder/'monthly_parallel/monthly_status.json').read_text()


def test_zero_pass_completes_without_driver_or_credentials(run):
    root,folder,_=run
    first=parallel.read(folder/'first_screen.json')
    for row in first['results']:row['decision']='FAIL'
    packet(folder/'first_screen.json',first)
    result=parallel.run_parallel(root,folder)
    assert result['complete'] and result['expected_r2']==0


def test_changed_current_input_refuses_stale_seed(run):
    root,folder,row=run
    parallel.seed_current_run(folder)
    candidates=parallel.read(folder/'candidates.json')
    candidates['articles'][0]['abstract']='Changed source'
    packet(folder/'candidates.json',candidates)
    with pytest.raises(RuntimeError,match='input changed'):parallel.seed_current_run(folder)


def test_neuro_adapter_preserves_outcome_and_native_fields(run):
    _,folder,_=run
    packet(folder/'native/discovery.json', {'contexts':{'1|Tea|Cancer':{'context_id':'1|Tea|Cancer','PMID':'1','Exposure':'Tea','Disease':'Cancer','Outcome Key':'Incidence','Synonyms':['Tea synonym']}}})
    output,*_=parallel.seed_current_run(folder,neuro=True)
    article=parallel.read(output/'r1_pass_candidates.json')['articles'][0]
    assert article['PMID']=='1' and article['Title']=='Tea cohort'
    assert article['candidate_contexts'][0]['Outcome Key']=='Incidence'
    assert article['candidate_contexts'][0]['Disease']=='Cancer'
    assert article['candidate_contexts'][0]['Synonyms']==['Tea synonym']


def test_root_csv_has_actual_comparison_and_survives_transport_interrupt(run):
    root,folder,row=run
    parallel.run_parallel(root,folder,driver=fake_driver(row),client=object())
    reports=root/'data/monthly_reports'/folder.name
    expected=root/'monthlyHumanReview'/(folder.name+'.csv')
    def interrupted(request):
        assert expected.is_file()
        rows=list(csv.DictReader(expected.open(encoding='utf-8-sig')))
        assert rows[0]['adjudication_status']=='in_progress'
        assert rows[0]['pipeline_1_model']=='primary-r2'
        assert rows[0]['pipeline_2_model']=='claude-opus-5'
        assert rows[0]['pipeline_2_effect_size']=='0.9'
        raise KeyboardInterrupt()
    with pytest.raises(KeyboardInterrupt):adjudication.adjudicate_run(folder,reports,transport=interrupted)
    assert expected.is_file()


def test_legacy_human_annotations_preserved_without_rewriting_history(run):
    root,folder,row=run
    parallel.run_parallel(root,folder,driver=fake_driver(row),client=object())
    reports=root/'data/monthly_reports'/folder.name
    result=adjudication.adjudicate_run(folder,reports,execute=False)
    current=Path(result['csv_path'])
    rows=list(csv.DictReader(current.open(encoding='utf-8-sig')))
    rows[0]['human_decision']='=KEEP()';rows[0]['comment']='Reviewed by a human'
    legacy=reports/'discrepancies_for_human_review.csv';legacy.parent.mkdir(parents=True)
    with legacy.open('w',newline='') as stream:
        writer=csv.DictWriter(stream,fieldnames=list(rows[0]));writer.writeheader();writer.writerows(rows)
    before=legacy.read_bytes();current.unlink()
    again=adjudication.adjudicate_run(folder,reports,execute=False)
    saved=list(csv.DictReader(Path(again['csv_path']).open(encoding='utf-8-sig')))[0]
    assert saved['human_decision']=="'=KEEP()" and saved['comment']=='Reviewed by a human'
    assert legacy.read_bytes()==before and not again['human_approval_applied']


def test_unreviewed_primary_full_text_is_not_claimed_as_r3(run):
    root,folder,row=run
    packet(folder/'full_text_review.json', {'model':'primary-r3','results':[dict(row,pmc_source_status='unavailable')]})
    parallel.run_parallel(root,folder,driver=fake_driver(row),client=object())
    compared=parallel.read(folder/parallel.COMPARISON)['records'][0]
    assert compared['chatgpt']['stage']=='R2' and compared['chatgpt']['model']=='primary-r2'


def test_prepared_api_rebinds_all_output_paths_without_historical_prepare(run):
    root,folder,row=run
    old=root/'data/historical'
    driver=SimpleNamespace(CLAUDE_MODEL='claude-opus-5',GEMINI_MODEL='gemini-3.7-flash',PIPELINE_ID='native-test',OUTPUT_DIR=old,PREPARED_PATH=old/'prepared_candidates.json',R2_RESULTS_PATH=old/'claude_r2_results.json',R3_RESULTS_PATH=old/'gemini_r3_results.json',configure_client=lambda:None)
    def contexts(candidates):
        return {c['context_id']:{**c,'pmid':article['pmid']} for article in candidates['articles'] for c in article['candidate_contexts']}
    driver.monthly=SimpleNamespace(candidate_context_index=contexts,stable_json_digest=parallel.digest)
    def r2(prepared,batch_size,workers,max_units):
        assert prepared['contexts'][0]['pmid']=='1'
        assert driver.configure_client() is gateway
        packet(driver.R2_RESULTS_PATH,{'results':[dict(row,full_text_eligible=False)]})
    def r3(prepared,workers,max_units):packet(driver.R3_RESULTS_PATH,{'results':[]})
    driver.run_r2=r2;driver.run_r3=r3;driver.update_outputs=lambda prepared:{}
    gateway=object()
    result=parallel.run_parallel(root,folder,driver=driver,client=gateway)
    assert result['complete'] and not old.exists()
    assert driver.PREPARED_PATH==folder/'monthly_parallel/prepared_candidates.json'


def test_monthly_environment_gate_is_scoped(run,monkeypatch):
    root,folder,row=run
    monkeypatch.delenv('MONTHLY_AUTOMATION_REQUIRE_GATE',raising=False)
    driver=fake_driver(row)
    original=driver.run_r2
    def r2(output,client):
        import os
        assert os.environ['MONTHLY_AUTOMATION_REQUIRE_GATE']=='true'
        return original(output,client)
    driver.run_r2=r2
    parallel.run_parallel(root,folder,driver=driver,client=object())
    import os
    assert 'MONTHLY_AUTOMATION_REQUIRE_GATE' not in os.environ



def test_scoped_and_endpoint_ids_are_resolved_without_rewriting_candidates(run):
    _,folder,_=run
    candidates=parallel.read(folder/'candidates.json');context=candidates['articles'][0]['candidate_contexts'][0]
    context.pop('context_id');context['scope_id']='parent:breast'
    candidates['articles']=candidates['articles'][:1]
    packet(folder/'candidates.json',candidates)
    packet(folder/'first_screen.json', {'results':[{'context_id':'1|Tea|parent:breast','pmid':'1','exposure':'Tea','cancer':'Cancer','scope_id':'parent:breast','decision':'PASS'}]})
    out,*_=parallel.seed_current_run(folder)
    saved=parallel.read(out/'r1_pass_candidates.json')['articles'][0]['candidate_contexts'][0]
    assert saved==context and 'context_id' not in saved
    assert adjudication._identity({'context_id':'1|Tea|parent:breast','pmid':'1','exposure':'Tea','cancer':'Cancer','scope_id':'parent:breast'})[0]=='1|Tea|parent:breast'
    assert parallel.candidate_id({'pmid':'1'}, {'exposure':'Tea','cancer':'Cancer','endpoint':'Severity'}, {'1|Tea|Cancer|Severity':{}})=='1|Tea|Cancer|Severity'


def test_agreement_does_not_clear_native_human_review_flag(run):
    root,folder,row=run
    packet(folder/'final_screening.json', {'results':[dict(row,human_review_required=True)]})
    driver=fake_driver(row)
    driver.run_r2=lambda out,client:packet(out/'claude_r2_results.json', {'results':[dict(row,full_text_eligible=False)]})
    parallel.run_parallel(root,folder,driver=driver,client=object())
    compared=parallel.read(folder/parallel.COMPARISON)['records'][0]
    assert compared['different_fields']==['human_review_required']


def test_dynamic_driver_registration_isolated_and_rolled_back(tmp_path):
    import sys
    roots = [tmp_path / "one", tmp_path / "two"]
    loaded = []
    try:
        for root in roots:
            script = root / "scripts/run_claude_gemini_parallel_review.py"
            script.parent.mkdir(parents=True)
            script.write_text("import sys\nSELF = sys.modules[__name__]\n")
            driver = parallel.load_driver(root)
            loaded.append(driver)
            assert driver.SELF is driver and sys.modules[driver.__name__] is driver
        assert loaded[0].__name__ != loaded[1].__name__
        script = roots[0] / "scripts/run_claude_gemini_parallel_review.py"
        script.write_text("raise RuntimeError('intentional import failure')\n")
        with pytest.raises(RuntimeError, match="intentional import failure"):
            parallel.load_driver(roots[0])
        assert sys.modules[loaded[0].__name__] is loaded[0]
        sys.modules.pop(loaded[0].__name__)
        with pytest.raises(RuntimeError, match="intentional import failure"):
            parallel.load_driver(roots[0])
        assert loaded[0].__name__ not in sys.modules
    finally:
        for driver in loaded:
            sys.modules.pop(driver.__name__, None)


@pytest.mark.parametrize("has_rows", [False, True])
def test_review_csv_git_roundtrip_preserves_receipt_bytes(run, has_rows):
    import hashlib
    import subprocess
    root, folder, row = run
    parallel.run_parallel(root, folder, driver=fake_driver(row), client=object())
    reports = root / "data/monthly_reports" / folder.name
    result = adjudication.adjudicate_run(folder, reports, execute=False)
    path = Path(result["csv_path"])
    if not has_rows:
        queue.write_review(path, [], context={"run_id": folder.name})
    else:
        with path.open(encoding="utf-8-sig", newline="") as stream:
            annotated = list(csv.DictReader(stream))
        annotated[0]["comment"] = "First line\r\nSecond line\rThird line"
        with path.open("w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=list(annotated[0]))
            writer.writeheader(); writer.writerows(annotated)
        adjudication.adjudicate_run(folder, reports, execute=False)
        with path.open(encoding="utf-8-sig", newline="") as stream:
            assert next(csv.DictReader(stream))["comment"] == "First line\nSecond line\nThird line"
    before = path.read_bytes()
    assert b"\r\n" not in before
    checksum = hashlib.sha256(before).hexdigest()
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    (root / ".gitattributes").write_text("* text=auto\n")
    relative = str(path.relative_to(root))
    subprocess.run(["git", "-c", "core.autocrlf=input", "add", "--", relative], cwd=root, check=True)
    staged = subprocess.check_output(["git", "cat-file", "blob", ":" + relative], cwd=root)
    assert staged == before
    assert hashlib.sha256(staged).hexdigest() == checksum
    path.unlink()
    subprocess.run(["git", "-c", "core.autocrlf=input", "checkout-index", "--", relative], cwd=root, check=True)
    assert path.read_bytes() == before
