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


def test_published_preprint_readers_and_existing_sealed_assets_are_current():
    """Catch stale code bindings in the packaged scientific release itself."""
    native_spec=importlib.util.spec_from_file_location('published_native_preprint_ui',ROOT/'preprint_ui.py')
    native=importlib.util.module_from_spec(native_spec);native_spec.loader.exec_module(native)
    assert native.preprint_status(ROOT)['available']
    proof=json.loads((ROOT/'data/preprint_recovery/release_verification/sample_size_reader_binding_proof.json').read_text())
    for namespace in proof['namespaces']:
        path=ROOT/namespace/'preprint_view_seal.json';seal=json.loads(path.read_text())
        for name,digest in seal['producing_code'].items():
            assert rebinder.sha((ROOT/name).read_bytes())==digest,f'Published reader code changed: {name}'
        asset=next(iter(seal['assets']))
        assert native.verify_preprint_summary_asset(path.parent/asset,ROOT),f'Stale published preprint Summary: {namespace}'
