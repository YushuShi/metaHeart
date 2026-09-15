"""Read-only final Heart asset/source audit; writes only a new audit receipt."""
import hashlib
import importlib.util
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path('/Users/yushushi/Library/CloudStorage/OneDrive-WeillCornellMedicine/metaHeart')
BASE = ROOT / 'outputs/local_completion_2026-09-14'
OUT = BASE / 'completed_r1_through_2026-09-02_2026-09-09'
DEST = Path('/private/tmp/metaheart_final_integrity_audit.json')
sys.dont_write_bytecode = True

def network_guard(event, args):
    if event.startswith('socket.') or event in {'urllib.Request', 'http.client.connect', 'http.client.send'}:
        raise RuntimeError('Network access prohibited in final integrity audit')

sys.addaudithook(network_guard)

def read(path):
    return json.loads(Path(path).read_text())

def sha(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            h.update(block)
    return h.hexdigest()

started = datetime.now(timezone.utc).isoformat()
pointer_path = ROOT / 'data/local_screening_active.json'
pointer_sha = sha(pointer_path)
selection = read(pointer_path)
verifier_path = ROOT / 'scripts/local_screening_view.py'
spec = importlib.util.spec_from_file_location('heart_native_view_verifier', verifier_path)
verifier = importlib.util.module_from_spec(spec)
spec.loader.exec_module(verifier)
verified_view = verifier.load_view(ROOT, selection=selection)
view = Path(verified_view['directory'])
assets_path = view / 'output_assets.json'
assets = read(assets_path)
assert len(assets['assets']) == 10576, 'Unexpected active asset count'
print('Native active-bundle verifier passed: 10,576 exact asset hashes and inventory.', flush=True)

preservation_path = view / 'source_preservation_receipt.json'
preservation_sha = sha(preservation_path)
assert preservation_sha == assets['source_preservation_receipt_sha256']
preservation = read(preservation_path)
assert preservation['unchanged'] is True
assert len(preservation['files_sha256']) == preservation['original_files_verified'] == 35312
source_bytes = 0
for index, (name, expected) in enumerate(preservation['files_sha256'].items(), 1):
    path = Path(name)
    assert path.resolve().is_relative_to(ROOT.resolve()), 'Source path outside Heart repository'
    assert sha(path) == expected, 'Original source changed: ' + name
    source_bytes += path.stat().st_size
    if index % 10000 == 0:
        print(f'Original source hashes verified: {index:,} / 35,312.', flush=True)
print('Original source hashes verified: 35,312 / 35,312.', flush=True)

# Reuse the existing pure denominator builder; do not invoke its writing main().
sys.path.insert(0, '/private/tmp/metaheart-replay-fix')
import coverage_accounting
reconstructed = coverage_accounting.build()
assert reconstructed == read(BASE / 'coverage_accounting.json')
assert reconstructed['baseline_delta_overlap_contexts'] == 0
assert reconstructed['original_r1_completed_contexts'] == reconstructed['original_r1_required_contexts'] == 430709
assert reconstructed['baseline_r1_pass_contexts'] + reconstructed['recovered_r1_pass_contexts'] == reconstructed['original_r1_pass_contexts'] == 75621
print('Native historical denominator reconstruction passed: 75,182 + 439 exact disjoint PASS contexts.', flush=True)

monthly = ROOT / 'data/monthly_updates'
known = {'all_history_through_2026-09-02', 'completed_r1_through_2026-09-02_2026-09-09', 'r2_retry_then_r3_2026-09-10', 'recovered_r1_delta_2026-09-10', 'recovered_r1_delta_r3_2026-09-10'}
directories = {p.name for p in monthly.iterdir() if p.is_dir()}
assert directories == known, 'Unexpected additional historical campaign requires separate audit'
recovery_paths = [monthly / name / 'recovery_status.json' for name in ('r2_retry_then_r3_2026-09-10', 'recovered_r1_delta_r3_2026-09-10')]
expected_sources = ['completed_r1_through_2026-09-02_2026-09-09', 'recovered_r1_delta_2026-09-10']
legacy_recovery = []
for path, source in zip(recovery_paths, expected_sources):
    packet = read(path)
    assert Path(packet['source_directory']).resolve() == (monthly / source).resolve()
    legacy_recovery.append({'path': str(path), 'sha256': sha(path), 'recorded_status': packet['status'], 'source_campaign': source, 'interpretation': 'Preserved earlier checkpoint of the same baseline or delta campaign; not a separate older queue.'})
batch_files = sorted(str(p.relative_to(ROOT)) for p in (ROOT / 'data/batch_runs').rglob('*') if p.is_file())
assert {Path(p).name for p in batch_files} == {'metaheart_all_history_through_2026-09-02.log', 'metaheart_all_history_through_2026-09-02.pid'}
controller_path = OUT / 'reviewed_controller.json'
controller = read(controller_path)
assert controller['status'] == 'bounded_passes_completed_reviewed_coverage_published'
assert all(item['status'] == 'complete' for item in controller['stages'].values())
final_accounting_path = OUT / 'final_coverage_accounting.json'
final_accounting = read(final_accounting_path)
assert final_accounting['bounded_automatic_passes_finished'] is True
assert final_accounting['full_campaign_scientifically_complete'] is False
assert sha(pointer_path) == pointer_sha, 'Active selection changed during audit'
assert sha(preservation_path) == preservation_sha, 'Source preservation receipt changed during audit'

bound_paths = [pointer_path, verifier_path, assets_path, preservation_path, view / 'screening_coverage.json', view / 'additive_preservation_receipt.json', BASE / 'coverage_accounting.json', final_accounting_path, controller_path, Path(coverage_accounting.__file__), Path(__file__)]
receipt = {
    'schema_version': 1,
    'started_at_utc': started,
    'finished_at_utc': datetime.now(timezone.utc).isoformat(),
    'view_id': selection['view_id'],
    'result': 'passed',
    'native_verifier': str(verifier_path),
    'sealed_assets_verified': len(assets['assets']),
    'original_source_files_verified': len(preservation['files_sha256']),
    'original_source_bytes_verified': source_bytes,
    'active_selection_unchanged_during_audit': True,
    'original_saved_evidence_unchanged': True,
    'covered_review_contexts': verified_view['coverage']['paired_reconciled_contexts'],
    'original_r1_pass_contexts': reconstructed['original_r1_pass_contexts'],
    'historical_queue_audit': {
        'search_cutoff': '2026-09-02',
        'separate_older_queue_found': False,
        'scope': 'Current local Heart repository campaign directories, documented continuation protocol, historical source packets and exact disjoint PASS coverage.',
        'monthly_campaign_directories': sorted(directories),
        'batch_run_files': batch_files,
        'baseline_pass_contexts': reconstructed['baseline_r1_pass_contexts'],
        'delta_pass_contexts': reconstructed['recovered_r1_pass_contexts'],
        'overlap_contexts': 0,
        'original_r1_completed_contexts': reconstructed['original_r1_completed_contexts'],
        'legacy_recovery_checkpoints': legacy_recovery,
        'remaining_work': 'The existing final-review tables retain 298 human and 750 operational follow-up contexts, sharing one context (1,047 unique). These are unresolved cases of the completed bounded baseline/delta passes, not another unstarted older campaign.',
        'limitation': 'This audit does not search NCBI again or assert coverage of articles published after the historical campaign cutoff.'
    },
    'bound_files_sha256': {str(p): sha(p) for p in bound_paths},
    'network_calls': 0,
    'model_calls': 0,
    'source_requests': 0,
    'scientific_source_mutations': 0,
}
receipt['receipt_sha256'] = hashlib.sha256(json.dumps(receipt, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
DEST.write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + '\n')
print(json.dumps({'receipt': str(DEST), 'result': receipt['result'], 'assets': receipt['sealed_assets_verified'], 'sources': receipt['original_source_files_verified'], 'separate_older_queue_found': False, 'receipt_sha256': receipt['receipt_sha256']}, indent=2), flush=True)
