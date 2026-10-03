"""Optional NCBI credentials must not block discovery or hide failed searches."""
from __future__ import annotations

from datetime import date
import io
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from Bio import Entrez
from automation import monthly_pipeline as pipeline


class OptionalNcbiPipelineTests(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(temp)
        script = self.root / 'scripts/monthly_evidence_update.py'
        script.parent.mkdir()
        script.write_text('# filter_application_records\n')
        self.config = {
            'repository': 'testMeta',
            'bootstrap': {'last_successful_publication_date': '2026-08-29',
                          'provenance': 'Verified full-catalog source search receipt'},
            'validation_commands': [['{python}', '-m', 'unittest']],
        }
        self.environment = {'PUBMED_EMAIL': ' review@example.org ',
                            'NCBI_API_KEY': '   ',
                            'CORNELL_API_KEY': ' example-model-key ',
                            'CORNELL_API_BASE_URL': ' ',
                            'API_BASE_URI': ' https://gateway.example/v1 ',
                            'MONTHLY_REQUIRE_VALID_NCBI_KEY': 'true'}

    def test_preflight_accepts_missing_key_and_trimmed_credential_aliases(self):
        result = pipeline.preflight(self.root, self.config,
                                    environ=self.environment, today=date(2026, 9, 1))
        self.assertTrue(result['ready'], result)
        self.assertEqual(result['missing_secret_names'], [])
        self.assertEqual(result['network_calls'], 0)
        self.assertNotIn('example-model-key', str(result))
        self.assertEqual(self.environment['CORNELL_API_BASE_URL'], ' ')

    def test_email_and_model_credentials_are_still_required(self):
        result = pipeline.preflight(self.root, self.config, environ={}, today=date(2026, 9, 1))
        self.assertFalse(result['ready'])
        self.assertEqual(set(result['missing_secret_names']),
                         {'NCBI_EMAIL', 'CORNELL_API_KEY', 'CORNELL_API_BASE_URL'})

    def test_unkeyed_discovery_failure_never_advances_the_watermark(self):
        calls = []
        def failed_search(argv, cwd, environment):
            calls.append(argv)
            self.assertEqual(environment['NCBI_EMAIL'], 'review@example.org')
            self.assertEqual(environment['CORNELL_API_BASE_URL'], 'https://gateway.example/v1')
            self.assertEqual(environment['CORNELL_API_KEY'], 'example-model-key')
            self.assertEqual(environment['NCBI_API_KEY'], '')
            self.assertNotIn('MONTHLY_REQUIRE_VALID_NCBI_KEY', environment)
            raise RuntimeError('NCBI service unavailable')
        with mock.patch.dict(os.environ, self.environment, clear=True):
            with self.assertRaisesRegex(RuntimeError, 'NCBI service unavailable'):
                pipeline.run_pipeline(self.root, self.config, runner=failed_search,
                                      today=date(2026, 9, 1))
        self.assertEqual(len(calls), 1)
        self.assertFalse((self.root / pipeline.STATE_PATH).exists())


class Http400(RuntimeError):
    code = 400


class ReadableHandle(io.BytesIO):
    def __init__(self):
        super().__init__(b'<article/>')


class OptionalNcbiEngineTests(unittest.TestCase):
    def setUp(self):
        from scripts import monthly_evidence_update
        self.engine = monthly_evidence_update
        self.enterContext(mock.patch.dict(os.environ, {
            'NCBI_EMAIL': ' review@example.org ',
            'MONTHLY_REQUIRE_VALID_NCBI_KEY': 'true',
        }, clear=True))
        for name in ('email', 'api_key', 'max_tries'):
            self.enterContext(mock.patch.object(Entrez, name, getattr(Entrez, name)))
        for name in ('load_dotenv', 'load_runtime_environment',
                     'load_authorized_external_credentials',
                     'load_external_credentials_if_requested', 'configure_ncbi_socket_timeout',
                     'wait_for_ncbi_request_slot'):
            if hasattr(self.engine, name):
                self.enterContext(mock.patch.object(self.engine, name))
        for name in ('_ENTREZ_REJECTED_KEY_DIGEST', '_ENTREZ_VALIDATED_KEY_DIGEST'):
            if hasattr(self.engine, name):
                self.enterContext(mock.patch.object(self.engine, name, None))
        if hasattr(self.engine, 'NCBI_RATE_LIMITER'):
            self.enterContext(mock.patch.object(self.engine.NCBI_RATE_LIMITER, 'wait'))
        self.enterContext(mock.patch.object(self.engine.time, 'sleep'))

    def test_missing_key_uses_public_endpoint_despite_legacy_strict_flag(self):
        os.environ['NCBI_API_KEY'] = ' \n '
        with mock.patch.object(Entrez, 'esearch') as request:
            self.assertEqual(self.engine.configure_entrez(), 'not_configured')
        request.assert_not_called()
        self.assertIsNone(Entrez.api_key)
        self.assertEqual(Entrez.email, 'review@example.org')
        with mock.patch.object(Entrez, 'efetch', return_value=ReadableHandle()):
            self.assertEqual(self.engine.fetch_pmc_full_text('PMC1'), b'<article/>')

    def test_key_alias_is_trimmed_before_validation(self):
        os.environ.update(NCBI_API_KEY=' ', PUBMED_API_KEY=' example-key \n')
        def request(**kwargs):
            self.assertEqual(Entrez.api_key, 'example-key')
            return ReadableHandle()
        with mock.patch.object(Entrez, 'esearch', side_effect=request), \
             mock.patch.object(Entrez, 'read', return_value={'Count': '0', 'IdList': []}):
            self.assertEqual(self.engine.configure_entrez(), 'working')

    def test_rejected_key_can_fetch_publicly_and_is_not_restored(self):
        os.environ['NCBI_API_KEY'] = 'rejected-example'
        with mock.patch.object(Entrez, 'esearch', side_effect=Http400('HTTP 400 invalid api key')) as request:
            self.assertEqual(self.engine.configure_entrez(), 'rejected_http_400')
            self.assertEqual(self.engine.configure_entrez(), 'rejected_http_400')
        self.assertEqual(request.call_count, 1)
        self.assertIsNone(Entrez.api_key)
        with mock.patch.object(Entrez, 'efetch', return_value=ReadableHandle()):
            self.assertEqual(self.engine.fetch_pmc_full_text('PMC1'), b'<article/>')

    def test_key_rejected_during_fetch_gets_one_public_retry(self):
        Entrez.api_key = 'rejected-example'
        attempted = []
        def request(**kwargs):
            attempted.append(Entrez.api_key)
            if Entrez.api_key:
                raise Http400('HTTP 400 invalid api key')
            return ReadableHandle()
        with mock.patch.object(Entrez, 'efetch', side_effect=request):
            self.assertEqual(self.engine.fetch_pmc_full_text('PMC1'), b'<article/>')
        self.assertEqual(attempted, ['rejected-example', None])

    def test_key_rejected_during_discovery_retries_the_same_query_publicly(self):
        Entrez.api_key = 'rejected-example'
        attempted = []
        def request(**kwargs):
            attempted.append((Entrez.api_key, kwargs['term']))
            if Entrez.api_key:
                raise Http400('HTTP 400 invalid api key')
            return ReadableHandle()
        with mock.patch.object(Entrez, 'esearch', side_effect=request), \
             mock.patch.object(Entrez, 'read', return_value={'Count': '0', 'IdList': []}):
            self.engine.entrez_search('same exact query', '2026-01-01', '2026-01-02')
        self.assertEqual(attempted[0], ('rejected-example', 'same exact query'))
        self.assertTrue(all(key is None and query == 'same exact query' for key, query in attempted[1:]))
        self.assertGreaterEqual(len(attempted), 2)

    def test_public_discovery_network_failure_never_returns_empty_success(self):
        Entrez.api_key = None
        with mock.patch.object(Entrez, 'esearch', side_effect=ConnectionError('service unavailable')):
            with self.assertRaises(RuntimeError):
                self.engine.entrez_search('same exact query', '2026-01-01', '2026-01-02')

    def test_non_key_failure_remains_a_failure(self):
        os.environ['NCBI_API_KEY'] = 'valid-example'
        with mock.patch.object(Entrez, 'esearch', side_effect=ConnectionError('service unavailable')):
            with self.assertRaises(RuntimeError):
                self.engine.configure_entrez()
        self.assertEqual(Entrez.api_key, 'valid-example')

    def test_failed_public_retry_is_not_reported_as_success(self):
        Entrez.api_key = 'rejected-example'
        with mock.patch.object(Entrez, 'efetch', side_effect=Http400('HTTP 400 bad request')):
            with self.assertRaises(RuntimeError):
                self.engine.fetch_pmc_full_text('PMC1')
        self.assertIsNone(Entrez.api_key)


if __name__ == '__main__':
    unittest.main()
