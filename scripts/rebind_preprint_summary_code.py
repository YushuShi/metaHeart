"""Refresh reviewed code-only bindings while preserving every saved asset.

This is metadata maintenance, not a scientific rebuild. Supply a release proof
containing exact old/new code hashes and successful explicit-mode equivalence
checks. Scientific inputs, asset inventory and asset bytes must already match.
No renderer, extraction, pooling engine, or native summary builder is invoked.
"""
from copy import deepcopy
import argparse
import hashlib
import importlib.util
import json
from pathlib import Path
import re


def sha(data):
    return hashlib.sha256(data).hexdigest()


def mapping_sha(value):
    return sha(json.dumps(value, sort_keys=True, separators=(',', ':')).encode())


def bound(root, relative, expected):
    path = (root / relative).resolve()
    if not path.is_relative_to(root) or not path.is_file() or sha(path.read_bytes()) != expected:
        raise ValueError(f'Binding changed or unavailable: {relative}')
    return path


def replace_digest(text, field, old, new):
    pattern = r'("' + re.escape(field) + r'"\s*:\s*")' + re.escape(old) + r'(")'
    output, count = re.subn(pattern, lambda match: match[1] + new + match[2], text)
    if count < 1:
        raise ValueError(f'Expected digest binding was not found: {field}')
    return output


def rebind(root, proof, *, verify_all=True):
    root = Path(root).resolve()
    if proof.get('schema_version') != 1 or proof.get('metadata_only') is not True:
        raise ValueError('A metadata-only release proof is required.')
    equivalence = proof.get('scientific_equivalence') or {}
    if equivalence.get('passed') is not True or set(equivalence.get('explicit_modes') or []) != {False, True}:
        raise ValueError('Both explicit cohort modes must have passed equivalence checks.')
    transitions = proof.get('code_transitions') or {}
    if not transitions:
        raise ValueError('Explicit reviewed code transitions are required.')
    for relative, transition in transitions.items():
        if Path(relative).suffix != '.py' or not transition.get('historical_revision'):
            raise ValueError('Only historically reviewed Python code bindings may change.')
        bound(root, relative, transition['new_sha256'])
    manifest_path = root / 'data/preprint_recovery/active_manifest.json'
    original_manifest = manifest_path.read_bytes()
    if sha(original_manifest) != proof['manifest_sha256_before']:
        raise ValueError('The active preprint manifest changed after review.')
    manifest = json.loads(original_manifest)
    revised_manifest = deepcopy(manifest)
    manifest_code = set(proof.get('manifest_code_bindings') or [])
    if not manifest_code.issubset(transitions):
        raise ValueError('Manifest transitions require reviewed code proofs.')
    spec = importlib.util.spec_from_file_location('binding_native_preprint_ui', root / 'preprint_ui.py')
    native = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(native)
    noncode = {}
    for source, target in [(manifest, revised_manifest), *zip(manifest.get('contexts', []), revised_manifest.get('contexts', []))]:
        bindings = source.get('baseline_files') or {}
        for relative, digest in bindings.items():
            if relative in manifest_code:
                change = transitions[relative]
                if digest != change['old_sha256']:
                    raise ValueError(f'Unreviewed prior manifest code binding: {relative}')
                target['baseline_files'][relative] = change['new_sha256']
            else:
                bound(root, relative, digest)
                noncode[relative] = digest
        if source.get('native_rows_file'):
            relative, digest = source['native_rows_file'], source['native_rows_sha256']
            bound(root, relative, digest)
            noncode[relative] = digest
        if source is not manifest and native._accepted(source):
            native._validate_article_gate(source, root)
    if mapping_sha(noncode) != proof['noncode_bindings_sha256']:
        raise ValueError('Scientific baseline binding inventory changed after review.')
    manifest_text = original_manifest.decode()
    for relative in manifest_code:
        change = transitions[relative]
        manifest_text = replace_digest(manifest_text, relative, change['old_sha256'], change['new_sha256'])
    if json.loads(manifest_text) != revised_manifest:
        raise ValueError('A manifest edit would change unreviewed metadata.')
    manifest_after = manifest_text.encode()
    planned = {manifest_path: manifest_after} if manifest_after != original_manifest else {}
    summaries = []
    for namespace, review in proof['namespaces'].items():
        folder = (root / namespace).resolve()
        if folder.name != 'preprints_included' or not folder.is_relative_to(root):
            raise ValueError('A repository-local preprint namespace is required.')
        path = folder / 'preprint_view_seal.json'
        original = path.read_bytes()
        if sha(original) != review['seal_sha256_before']:
            raise ValueError('A saved seal changed after review.')
        seal = json.loads(original)
        assets = seal.get('assets') or {}
        if mapping_sha(assets) != review['assets_sha256'] or seal.get('preprint_manifest_sha256') != sha(original_manifest):
            raise ValueError('Saved assets or their manifest binding changed.')
        actual_names = {str(p.relative_to(folder)) for p in folder.rglob('*') if p.is_file() and p != path}
        if actual_names != set(assets):
            raise ValueError('Saved asset inventory changed; no asset may be added or omitted.')
        for name, digest in assets.items():
            bound(folder, name, digest)
        revised = deepcopy(seal)
        text = original.decode()
        for relative, digest in seal.get('producing_code', {}).items():
            change = transitions.get(relative)
            if change and digest == change['old_sha256']:
                revised['producing_code'][relative] = change['new_sha256']
                text = replace_digest(text, relative, digest, change['new_sha256'])
            else:
                bound(root, relative, digest)
        revised['preprint_manifest_sha256'] = sha(manifest_after)
        if sha(manifest_after) != sha(original_manifest):
            text = replace_digest(text, 'preprint_manifest_sha256', sha(original_manifest), sha(manifest_after))
        if json.loads(text) != revised:
            raise ValueError('A seal edit would change unreviewed metadata.')
        planned[path] = text.encode()
        summaries.append({'namespace': namespace, 'asset_count': len(assets), 'asset_inventory_sha256': mapping_sha(assets),
                          'seal_sha256_before': sha(original), 'seal_sha256_after': sha(text.encode()), 'assets': assets})
    originals = {path: path.read_bytes() for path in planned}
    try:
        for path, content in planned.items():
            path.write_bytes(content)
        native.preprint_status(root)
        for summary in summaries:
            names = summary['assets'] if verify_all else list(summary['assets'])[:1]
            for name in names:
                if not native.verify_preprint_summary_asset(root / summary['namespace'] / name, root):
                    raise ValueError(f'Native post-write verification failed: {name}')
    except BaseException:
        for path, content in originals.items():
            path.write_bytes(content)
        raise
    return {'schema_version': 1, 'metadata_only': True, 'scientific_rebuild': False, 'model_calls': 0,
            'code_transitions': transitions, 'scientific_equivalence': equivalence,
            'manifest_sha256_before': sha(original_manifest), 'manifest_sha256_after': sha(manifest_after),
            'noncode_bindings_sha256': mapping_sha(noncode), 'native_all_asset_verification_passed': True,
            'summaries': [{k: v for k, v in item.items() if k != 'assets'} for item in summaries],
            'changed_files': [str(path.relative_to(root)) for path in planned]}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--proof', required=True, type=Path)
    parser.add_argument('--output', required=True, type=Path)
    arguments = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    report = rebind(root, json.loads(arguments.proof.read_text()))
    report['producing_helper_sha256'] = sha(Path(__file__).read_bytes())
    arguments.output.write_text(json.dumps(report, indent=2) + '\n')
    print(json.dumps({'metadata_only': True, 'verified_saved_assets': sum(item['asset_count'] for item in report['summaries']),
                      'changed_files': report['changed_files']}))
