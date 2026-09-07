import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

from Bio.Entrez import Parser as EntrezParser

from scripts import monthly_evidence_update as monthly


class _FakeHandle:
    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


class EntrezFetchResilienceTests(unittest.TestCase):
    @staticmethod
    def _valid_payload():
        return {"PubmedArticle": [{}], "PubmedBookArticle": []}

    def test_concrete_transient_parser_failures_retry_with_strict_parsing(self):
        failures = (
            EntrezParser.CorruptedXMLError("mismatched tag: line 132"),
            EntrezParser.NotXMLError("HTML gateway response"),
            EntrezParser.ValidationError("eFetchResult"),
        )
        for failure in failures:
            with self.subTest(failure=type(failure).__name__), (
                patch.object(monthly.Entrez, "efetch", return_value=_FakeHandle())
            ) as fetch, patch.object(
                monthly.Entrez,
                "read",
                side_effect=[failure, self._valid_payload()],
            ) as read, patch.object(
                monthly,
                "article_record",
                return_value={"pmid": "123", "title": "Fetched"},
            ), patch.object(monthly.time, "sleep") as sleep:
                records, attempts = monthly.entrez_fetch(["123"])

            self.assertEqual(records["123"]["title"], "Fetched")
            self.assertEqual(attempts, 2)
            self.assertEqual(fetch.call_count, 2)
            self.assertEqual(read.call_count, 2)
            self.assertTrue(all(not call.kwargs for call in read.call_args_list))
            sleep.assert_called_once_with(1)

    def test_unrelated_dtd_validation_error_is_not_retried(self):
        failure = EntrezParser.ValidationError("UnexpectedNewPubMedTag")
        with patch.object(
            monthly.Entrez,
            "efetch",
            return_value=_FakeHandle(),
        ) as fetch, patch.object(
            monthly.Entrez,
            "read",
            side_effect=failure,
        ) as read, patch.object(monthly.time, "sleep") as sleep, self.assertRaisesRegex(
            RuntimeError,
            "UnexpectedNewPubMedTag",
        ):
            monthly.entrez_fetch(["123"])

        self.assertEqual(fetch.call_count, 1)
        self.assertEqual(read.call_count, 1)
        sleep.assert_not_called()

    def test_http_400_is_retryable_only_for_exact_efetch_batches(self):
        failure = HTTPError(
            "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi",
            400,
            "Bad Request",
            None,
            None,
        )
        self.assertFalse(monthly.retryable_entrez_error(failure))
        self.assertTrue(monthly.retryable_entrez_fetch_error(failure))
        with patch.object(
            monthly.Entrez,
            "efetch",
            side_effect=[failure, _FakeHandle()],
        ) as fetch, patch.object(
            monthly.Entrez,
            "read",
            return_value=self._valid_payload(),
        ), patch.object(
            monthly,
            "article_record",
            return_value={"pmid": "123", "title": "Fetched"},
        ), patch.object(monthly.time, "sleep") as sleep:
            records, attempts = monthly.entrez_fetch(["123"])

        self.assertEqual(records["123"]["title"], "Fetched")
        self.assertEqual(attempts, 2)
        self.assertEqual(fetch.call_count, 2)
        sleep.assert_called_once_with(1)

    def test_exhausted_corrupt_xml_never_writes_a_durable_batch(self):
        failure = EntrezParser.CorruptedXMLError("mismatched tag: line 132")
        with tempfile.TemporaryDirectory() as temporary, patch.object(
            monthly.Entrez,
            "efetch",
            return_value=_FakeHandle(),
        ) as fetch, patch.object(
            monthly.Entrez,
            "read",
            side_effect=failure,
        ), patch.object(monthly.time, "sleep") as sleep, self.assertRaisesRegex(
            RuntimeError,
            "mismatched tag",
        ):
            output_dir = Path(temporary)
            monthly.resumable_discovery_efetch(
                ["123"],
                output_dir,
                "d" * 64,
            )

        self.assertEqual(fetch.call_count, 6)
        self.assertEqual(
            [call.args[0] for call in sleep.call_args_list],
            [1, 2, 4, 8, 16],
        )
        self.assertFalse(
            list(
                output_dir.glob(
                    f"{monthly.DISCOVERY_EFETCH_PROGRESS_DIR_NAME}/**/batch_*.json"
                )
            )
        )

    def test_unexpected_response_pmid_fails_without_retry(self):
        payload = {"PubmedArticle": [{}], "PubmedBookArticle": []}
        with patch.object(
            monthly.Entrez,
            "efetch",
            return_value=_FakeHandle(),
        ) as fetch, patch.object(
            monthly.Entrez,
            "read",
            return_value=payload,
        ), patch.object(
            monthly,
            "article_record",
            return_value={"pmid": "999", "title": "Wrong record"},
        ), patch.object(monthly.time, "sleep") as sleep, self.assertRaisesRegex(
            RuntimeError,
            "unexpected PMIDs: 999",
        ):
            monthly.entrez_fetch(["123"])

        self.assertEqual(fetch.call_count, 1)
        sleep.assert_not_called()


if __name__ == "__main__":
    unittest.main()
