"""Check existing opt-in Summary downloads after metadata-only rebinding."""
from pathlib import Path
import hashlib
import importlib
import json
import sys

ROOT = (Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parents[1]).resolve()
sys.path.insert(0, str(ROOT))
app_module = importlib.import_module('app')
app = app_module.create_app() if ROOT.name == 'metaOnco' else app_module.app
app.testing = True
if ROOT.name == 'metaHeart':
    url = '/summary/plots/stroke/forest-protective?include_preprints=yes&include_subexposures=yes&latest_cohort=yes&disease=Stroke'
elif ROOT.name == 'metaNeuro':
    namespace = ROOT / 'static/summary_plots/yes/preprints_included'
    asset = next(iter(sorted((namespace / 'cohort_latest').glob('*parkinson*.pdf'))))
    url = '/static/' + str(asset.relative_to(ROOT / 'static'))
else:
    url = '/summary/plots/dietary.svg?include_preprints=true&include_subexposures=yes&keep_latest_cohort=true'
response = app.test_client().get(url)
assert response.status_code == 200, (url, response.status_code, response.get_data()[:500])
assert response.mimetype in {'application/pdf', 'image/svg+xml'}, response.mimetype
assert len(response.get_data()) > 1000
report_path = ROOT / 'data/preprint_recovery/release_verification/sample_size_reader_binding_refresh.json'
report = json.loads(report_path.read_text())
report['existing_opt_in_summary_download'] = {'path': url, 'http_status': response.status_code,
    'mimetype': response.mimetype, 'bytes': len(response.get_data()),
    'sha256': hashlib.sha256(response.get_data()).hexdigest()}
report['validation_helper_sha256'] = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
for source, field in [('scripts/prove_sample_size_reader_compatibility.py', 'compatibility_proof_producer_sha256'),
                      ('data/preprint_recovery/release_verification/sample_size_reader_binding_proof.json', 'compatibility_proof_sha256')]:
    report[field] = hashlib.sha256((ROOT / source).read_bytes()).hexdigest()
report_path.write_text(json.dumps(report, indent=2) + '\n')
print(ROOT.name, response.status_code, response.mimetype, len(response.get_data()), flush=True)
