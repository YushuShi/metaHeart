"""Code-only rebinding must reject scientific or inventory drift."""
import hashlib
import importlib.util
import json
from pathlib import Path
import shutil
import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('code_rebinder', ROOT / 'scripts/rebind_preprint_summary_code.py')
rebinder = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rebinder)


def fixture(tmp_path, manifest_code=False):
    root = tmp_path
    (root / 'data/preprint_recovery').mkdir(parents=True)
    shutil.copyfile(ROOT / 'preprint_ui.py', root / 'preprint_ui.py')
    old, new = b'VALUE = 1\n', b'VALUE = 1  # display-only revision\n'
    (root / 'producer.py').write_bytes(new)
    evidence = root / 'evidence.json'; evidence.write_text('{"effect":0.8}\n')
    manifest = {'schema_version':1,'status':'complete','contexts':[],
                'baseline_files':{'evidence.json':rebinder.sha(evidence.read_bytes())}}
    if manifest_code:manifest['baseline_files']['producer.py']=rebinder.sha(old)
    manifest_path=root / 'data/preprint_recovery/active_manifest.json'
    manifest_path.write_text(json.dumps(manifest,indent=2)+'\n')
    namespace=root / 'Plot/preprints_included'; namespace.mkdir(parents=True)
    asset=namespace/'saved.csv'; asset.write_text('effect,total_n\n0.8,400\n')
    seal={'schema_version':1,'preprint_manifest_sha256':rebinder.sha(manifest_path.read_bytes()),
          'assets':{'saved.csv':rebinder.sha(asset.read_bytes())},
          'producing_code':{'producer.py':rebinder.sha(old),'preprint_ui.py':rebinder.sha((root/'preprint_ui.py').read_bytes())}}
    seal_path=namespace/'preprint_view_seal.json';seal_path.write_text(json.dumps(seal,indent=2)+'\n')
    noncode={'evidence.json':rebinder.sha(evidence.read_bytes())}
    proof={'schema_version':1,'metadata_only':True,
           'scientific_equivalence':{'passed':True,'explicit_modes':[False,True]},
           'code_transitions':{'producer.py':{'old_sha256':rebinder.sha(old),'new_sha256':rebinder.sha(new),'historical_revision':'fixture-history'}},
           'manifest_code_bindings':['producer.py'] if manifest_code else [],
           'manifest_sha256_before':rebinder.sha(manifest_path.read_bytes()),
           'noncode_bindings_sha256':rebinder.mapping_sha(noncode),
           'namespaces':{'Plot/preprints_included':{'seal_sha256_before':rebinder.sha(seal_path.read_bytes()),'assets_sha256':rebinder.mapping_sha(seal['assets'])}}}
    return root,proof,manifest_path,seal_path,asset,evidence


def test_rebind_changes_only_reviewed_metadata(tmp_path):
    root,proof,manifest,seal,asset,evidence=fixture(tmp_path)
    asset_before=asset.read_bytes();manifest_before=manifest.read_bytes();assets_before=json.loads(seal.read_text())['assets']
    result=rebinder.rebind(root,proof)
    assert result['native_all_asset_verification_passed']
    assert not result['scientific_rebuild']
    assert asset.read_bytes()==asset_before and manifest.read_bytes()==manifest_before
    assert json.loads(seal.read_text())['assets']==assets_before


def test_manifest_code_rebind_preserves_scientific_binding(tmp_path):
    root,proof,manifest,seal,asset,evidence=fixture(tmp_path,manifest_code=True)
    original=json.loads(manifest.read_text());asset_before=asset.read_bytes()
    result=rebinder.rebind(root,proof)
    updated=json.loads(manifest.read_text())
    assert updated['baseline_files']['evidence.json']==original['baseline_files']['evidence.json']
    assert updated['baseline_files']['producer.py']==proof['code_transitions']['producer.py']['new_sha256']
    assert json.loads(seal.read_text())['preprint_manifest_sha256']==rebinder.sha(manifest.read_bytes())
    assert asset.read_bytes()==asset_before and result['native_all_asset_verification_passed']


@pytest.mark.parametrize('drift',['asset','baseline','inventory','code'])
def test_rebind_refuses_unreviewed_drift_before_writing(tmp_path,drift):
    root,proof,manifest,seal,asset,evidence=fixture(tmp_path)
    before=(manifest.read_bytes(),seal.read_bytes())
    if drift=='asset':asset.write_text('effect,total_n\n0.9,999\n')
    elif drift=='baseline':evidence.write_text('{"effect":0.9}\n')
    elif drift=='inventory':(asset.parent/'unexpected.csv').write_text('new scientific output\n')
    else:(root/'producer.py').write_text('VALUE = 2\n')
    with pytest.raises(ValueError):rebinder.rebind(root,proof)
    assert (manifest.read_bytes(),seal.read_bytes())==before


def test_live_recovery_replays_native_inputs_and_preserves_historical_seals(monkeypatch):
    """Archived assets belong to the old model and must never pass as live results."""
    from scripts import verify_preprint_live_release as release

    monkeypatch.setattr(release, "historic", lambda name: pytest.fail(f"Git read in packaged test: {name}"))
    receipt = release.validate()
    assert len(receipt["scientific_replay"]) == 8
    assert receipt["active_preprint_records"] == 0
    assert receipt["retirement"]["review_context_id"] == "36100703|Vitamin B6|Stroke"
    assert all(item["journal_effect_id"] for item in receipt["scientific_replay"])
    assert sum(a["assets_verified"] for a in receipt["archived_summaries"]) == 420
    for item in receipt["archived_summaries"]:
        archived = ROOT / item["namespace"] / "cohort_latest" / "summary_manifest.json"
        assert not release.native.verify_preprint_summary_asset(archived, ROOT)


def test_scientific_refresh_rejects_modified_recovery_values():
    from scripts import verify_preprint_live_release as release

    original = release.ARCHIVED_MANIFEST.read_bytes()
    receipt = json.loads(release.ARCHIVED_RECEIPT.read_bytes())
    prior = json.loads(release.PREVIOUS.read_bytes())
    changed = original.replace(b'"decision": "include"', b'"decision": "exclude"', 1)
    assert changed != original
    with pytest.raises(ValueError, match="Reviewed inputs changed"):
        release.check_preimage(changed, receipt["previous_producers"], prior)


def test_journal_recovery_retirement_preserves_archived_provenance_and_rejects_stale_submissions():
    from scripts import verify_preprint_live_release as release

    active = json.loads(release.MANIFEST.read_bytes())
    archived = json.loads(release.ARCHIVED_MANIFEST.read_bytes())
    item = release.validate_retirement(archived, active)
    status = release.native.preprint_status(ROOT)
    assert status["available"] and status["contexts"] == status["records"] == 0
    assert status["retired_reviews"] == 1 and item["pmid"] in status["notice"]
    for ctx in archived["contexts"]:
        stale = dict(ctx["native_rows"][0], preprint_derived=True, preprint_context_id=ctx["context_id"])
        with pytest.raises(release.native.PreprintViewError, match="stale"):
            release.native.compose_preprint_view([stale], ROOT, True, ctx["selector"])
    item["retired_context_ids"].pop()
    with pytest.raises(ValueError, match="Incomplete retirement"):
        release.validate_retirement(archived, active)


def test_reviewed_journal_estimate_is_required_for_retirement():
    from scripts import verify_preprint_live_release as release

    row = {"context_id": release.REVIEW, "PMID": "36100703",
           "Direct Disease": "Stroke", "Direct Exposure": "Vitamin B6",
           **release.JOURNAL_ESTIMATE}
    assert release.journal_row([row]) is row
    for bad in ([], [row, row], [{**row, "Effect Size": None}], [{**row, "preprint_derived": True}]):
        with pytest.raises(ValueError):
            release.journal_row(bad)


@pytest.mark.parametrize("mode", ["yes", "no"])
def test_optional_summary_uses_journal_evidence_and_never_serves_the_archived_seals(mode):
    from io import BytesIO
    from openpyxl import load_workbook
    import app as web
    from preprint_ui import preprint_manifest_stamp

    query = {"include_subexposures": mode, "include_preprints": "true"}
    assert web.live_summary_enabled()
    with web.app.test_client() as client:
        book_response = client.get("/summary/workbooks/stroke/dietary", query_string=query)
        assert book_response.status_code == 200
        book = load_workbook(BytesIO(book_response.data), read_only=True)
        try:
            settings = dict(book["Analysis mode"].values)
            assert settings["Include subexposures"] == mode.title()
            assert settings["Include reviewed preprints"] == "Yes"
            assert settings["Preprint manifest SHA-256"] == preprint_manifest_stamp(ROOT)
            rows = book["Source evidence"].values
            fields = next(rows)
            evidence = [dict(zip(fields, row)) for row in rows]
            assert not any(row["Preprint sources"] for row in evidence)
            assert len([row for row in evidence if row["Exposure"] == "Vitamin B6"]) == 1
        finally:
            book.close()
        pdf = client.get("/summary/plots/stroke/forest-protective-dietary", query_string=query)
        assert pdf.status_code == 200 and pdf.data.startswith(b"%PDF")
        archived = ROOT / "Plot/preprint_recovery" / f"subexposures_{mode}" / "preprints_included"
        assert pdf.data != (archived / "cohort_latest/forest_protective_stroke_dietary.pdf").read_bytes()
