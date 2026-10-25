import hashlib,json,subprocess,sys,tempfile,unittest
from pathlib import Path
from scripts.local_screening_view import load_view,public_coverage,refresh_asset_receipts
class ViewTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name);self.view=self.root/'data/local_screening_views/test_view-2026-09-14';(self.view/'Cached_results').mkdir(parents=True);(self.view/'Plot').mkdir()
        self.data={'view_id':'test_view-2026-09-14','status':'screening_incomplete','full_campaign_complete':False,'cache_root':'data/local_screening_views/test_view-2026-09-14/Cached_results','plot_root':'data/local_screening_views/test_view-2026-09-14/Plot','notice':'Screening remains incomplete.','paired_reconciled_contexts':4,'original_r1_pass_contexts':10,'original_r1_contexts':20};self.write()
    def write(self):
        asset=self.view/'Cached_results/test.json'
        if not asset.exists():asset.write_text('{"studies":[]}')
        assets={str(asset.relative_to(self.root)):hashlib.sha256(asset.read_bytes()).hexdigest()}
        manifest=json.dumps({'schema_version':1,'view_id':self.data['view_id'],'assets':assets}).encode()
        (self.view/'output_assets.json').write_bytes(manifest)
        self.data['output_assets_sha256']=hashlib.sha256(manifest).hexdigest()
        raw=json.dumps(self.data).encode();(self.view/'screening_coverage.json').write_bytes(raw);(self.root/'data/local_screening_active.json').write_text(json.dumps({'schema_version':1,'view_id':'test_view-2026-09-14','coverage_sha256':hashlib.sha256(raw).hexdigest()}))
    def test_verified_interim_path_and_public_notice(self):
        view=load_view(self.root);self.assertEqual(view['cache_root'],str((self.view/'Cached_results').resolve()));self.assertFalse(public_coverage(view)['full_campaign_complete']);self.assertNotIn('cache_root',public_coverage(view))
    def test_changed_receipt_and_completion_claim_fail_closed(self):
        (self.view/'screening_coverage.json').write_text('{}')
        with self.assertRaises(ValueError):load_view(self.root)
        self.data['full_campaign_complete']=True;self.write()
        with self.assertRaises(ValueError):load_view(self.root)
    def test_path_escape_rejected_and_selection_removal_restores_default(self):
        self.data['cache_root']='../elsewhere';self.write()
        with self.assertRaises(ValueError):load_view(self.root)
        (self.root/'data/local_screening_active.json').unlink();self.assertEqual(load_view(self.root),{})
    def test_changed_missing_and_unlisted_assets_fail_closed(self):
        asset=self.view/'Cached_results/test.json';asset.write_text('{}')
        with self.assertRaises(ValueError):load_view(self.root)
        self.write();asset.unlink()
        with self.assertRaises(ValueError):load_view(self.root)
        self.write();(self.view/'Plot/unlisted.json').write_text('{}')
        with self.assertRaises(ValueError):load_view(self.root)
    def test_derivative_asset_refresh_preserves_screening_completion_state(self):
        before = public_coverage(load_view(self.root))
        plot = self.view / 'Plot/cohort_latest/forest.pdf'
        plot.parent.mkdir()
        plot.write_bytes(b'%PDF-test')
        with self.assertRaisesRegex(ValueError, 'inventory changed'):
            load_view(self.root)
        receipt = refresh_asset_receipts(self.root)
        self.assertEqual(receipt['assets'], 2)
        self.assertEqual(public_coverage(load_view(self.root)), before)
        self.assertIn(str(plot.relative_to(self.root)), json.loads((self.view / 'output_assets.json').read_text())['assets'])

    def test_unresolved_lfs_pointer_has_a_specific_error(self):
        asset=self.view/'Cached_results/test.json'
        asset.write_text('changed');self.write()
        asset.write_text('version https://git-lfs.github.com/spec/v1\noid sha256:abc\nsize 1\n')
        with self.assertRaisesRegex(ValueError, 'unresolved Git LFS pointer'):
            load_view(self.root)
class PublishedViewTests(unittest.TestCase):
    def test_active_deployment_view_has_no_git_lfs_assets(self):
        root = Path(__file__).resolve().parents[1]
        active = json.loads((root / 'data/local_screening_active.json').read_text())
        manifest_path = root / 'data/local_screening_views' / active['view_id'] / 'output_assets.json'
        assets = json.loads(manifest_path.read_text())['assets']
        checked = subprocess.run(
            ['git', 'check-attr', '--stdin', 'filter'], cwd=root,
            input='\n'.join(assets) + '\n', text=True, capture_output=True, check=True,
        )
        lfs_assets = [line for line in checked.stdout.splitlines() if line.endswith(': filter: lfs')]
        self.assertEqual(lfs_assets, [])

    def test_http_reads_preserve_sealed_assets_in_both_exposure_modes(self):
        import app as web
        from unittest.mock import patch
        if not web.LOCAL_SCREENING_VIEW:
            self.skipTest('No published reviewed view selected')
        with patch.dict(web.app.config, {'TESTING': True}), patch(
            'scripts.subexposure_views.ensure_cache',
            side_effect=AssertionError('A published view must never be rebuilt by a request'),
        ):
            client = web.app.test_client()
            for mode in ('yes', 'no'):
                response = client.post('/analyze', json={
                    'exposure': 'Vitamin A', 'disease': web.DEFAULT_DISEASE,
                    'outcome': 'Incidence', 'exclude_meta': True,
                    'include_subexposures': mode,
                })
                self.assertEqual(response.status_code, 200, response.get_json())
                self.assertTrue(response.get_json()['studies'])
                self.assertEqual(response.get_json()['include_subexposures'], mode)
                self.assertEqual(client.get('/summary?include_subexposures=' + mode).status_code, 200)
            # A second startup must still accept every saved asset and receipt.
            self.assertEqual(load_view(web.BASE_DIR)['cache_root'], web.CACHE_DIR)

    def test_published_update_date_does_not_follow_checkout_mtime(self):
        import app as web
        from unittest.mock import patch
        view = {'cache_root': '/published/Cached_results',
                'coverage': {'updated_at': '2026-09-14T12:04:28+00:00'}}
        with patch.object(web, 'LOCAL_SCREENING_VIEW', view), patch.object(
            web, 'CACHE_DIR', view['cache_root']
        ), patch.object(web.os, 'walk', side_effect=AssertionError('Do not use checkout mtimes')):
            self.assertEqual(web.get_last_updated_time(), 1789387468.0)

if __name__=='__main__':unittest.main()
