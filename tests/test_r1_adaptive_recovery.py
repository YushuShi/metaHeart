import json
import tempfile
import threading
import unittest
from collections import Counter
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from scripts import dual_screening as screening


DISEASE = "Cardiovascular disease"


def candidate_packet(pmids, *, unique_exposures=False):
    articles = []
    for pmid in pmids:
        exposure = f"Exposure {pmid}" if unique_exposures else "Tomato"
        articles.append(
            {
                "pmid": str(pmid),
                "pmcid": "",
                "published_date": "2026-08-01",
                "title": f"{exposure} and incident cardiovascular disease {pmid}",
                "abstract": (
                    f"A prospective cohort examined {exposure} and incident "
                    "cardiovascular disease."
                ),
                "mesh": ["Cardiovascular Diseases"],
                "authors": ["Example A"],
                "journal": "Example Journal",
                "pubmed_url": f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/",
                "candidate_contexts": [
                    {
                        "exposure": exposure,
                        "cancer": DISEASE,
                        "outcome": "Incidence",
                    }
                ],
            }
        )
    return {
        "schema_version": 1,
        "publication_date_start": "1900-01-01",
        "publication_date_end": "2026-09-02",
        "articles": articles,
    }


def pmid_from_context(context_id):
    return context_id.split("|", 1)[0]


class AdaptiveR1Responses:
    """Return scripted R1 rows after recording each prompt's exact contexts."""

    def __init__(self, response_contexts):
        self.response_contexts = response_contexts
        self.calls = []
        self.contexts_by_call = []
        self.attempts_by_membership = Counter()
        self._lock = threading.Lock()

    @staticmethod
    def _prompt_contexts(prompt):
        source = prompt.split("ARTICLES:\n", 1)[1]
        articles, _end = json.JSONDecoder().raw_decode(source)
        return [
            context["context_id"]
            for article in articles
            for context in article["contexts"]
        ]

    def create(self, **kwargs):
        context_ids = self._prompt_contexts(kwargs["input"])
        membership = tuple(context_ids)
        with self._lock:
            self.attempts_by_membership[membership] += 1
            attempt = self.attempts_by_membership[membership]
            call_number = len(self.calls) + 1
            self.calls.append(kwargs)
            self.contexts_by_call.append(context_ids)
        selected = self.response_contexts(context_ids, attempt, call_number)
        if isinstance(selected, BaseException):
            raise selected
        return SimpleNamespace(
            output_text=json.dumps(
                {
                    "results": [
                        {
                            "context_id": context_id,
                            "decision": "PASS",
                            "reason": "The article may report relevant incidence evidence.",
                        }
                        for context_id in selected
                    ]
                }
            ),
            usage=SimpleNamespace(input_tokens=10, output_tokens=5),
        )


def runtime_for(api):
    return screening.TrackRuntime(
        "chatgpt",
        SimpleNamespace(responses=api),
        screening.CHATGPT_FIRST_MODEL,
        screening.CHATGPT_SECOND_MODEL,
        screening.CHATGPT_FULL_TEXT_MODEL,
        "responses",
    )


class R1AdaptiveRecoveryTests(unittest.TestCase):
    def test_one_omitted_context_twice_splits_only_in_retry_pass(self):
        candidates = candidate_packet(str(value) for value in range(1000, 1020))
        omitted = f"1019|Tomato|{DISEASE}"

        def responses(context_ids, _attempt, call_number):
            return (
                [value for value in context_ids if value != omitted]
                if call_number <= 2
                else context_ids
            )

        api = AdaptiveR1Responses(responses)
        with tempfile.TemporaryDirectory() as temporary, patch.object(
            screening, "_update_cost_report"
        ):
            output = Path(temporary)
            packet = screening.run_first_track(
                output,
                candidates,
                runtime_for(api),
                batch_size=20,
                concurrency=1,
            )
            ledger = json.loads(
                (output / "screening_problem_ledger.json").read_text(
                    encoding="utf-8"
                )
            )

        self.assertEqual([len(values) for values in api.contexts_by_call], [20, 20, 10, 10])
        self.assertEqual(api.contexts_by_call[0], api.contexts_by_call[1])
        self.assertEqual(
            api.contexts_by_call[2] + api.contexts_by_call[3],
            api.contexts_by_call[0],
        )
        self.assertEqual(packet["usage"]["calls"], 4)
        self.assertEqual(packet["usage"]["input_tokens"], 40)
        self.assertEqual(packet["usage"]["output_tokens"], 20)
        self.assertEqual(len(packet["results"]), 20)
        self.assertEqual(ledger["pending_count"], 0)
        self.assertEqual(
            [event["event"] for event in ledger["events"]],
            ["deferred", "resolved"],
        )
        self.assertEqual(ledger["events"][0]["problem_type"], "strict_validation")
        self.assertEqual(len(ledger["events"][0]["context_ids"]), 20)

    def test_strict_omission_recursively_bisects_articles_to_singletons(self):
        candidates = candidate_packet(str(value) for value in range(2000, 2020))
        difficult = f"2000|Tomato|{DISEASE}"

        def responses(context_ids, _attempt, _call_number):
            if difficult in context_ids and len(context_ids) > 1:
                return [value for value in context_ids if value != difficult]
            return context_ids

        api = AdaptiveR1Responses(responses)
        with tempfile.TemporaryDirectory() as temporary, patch.object(
            screening, "_update_cost_report"
        ):
            packet = screening.run_first_track(
                Path(temporary),
                candidates,
                runtime_for(api),
                batch_size=20,
                concurrency=1,
            )

        memberships = [[pmid_from_context(cid) for cid in values] for values in api.contexts_by_call]
        self.assertEqual(
            [len(values) for values in memberships],
            [20, 20, 10, 10, 10, 5, 5, 5, 2, 2, 3, 1, 1],
        )
        self.assertEqual(api.attempts_by_membership[tuple(api.contexts_by_call[0])], 2)
        self.assertTrue(all(item["decision"] == "PASS" for item in packet["results"]))
        self.assertEqual(packet["usage"]["calls"], 13)
        self.assertEqual(
            [item["context_id"] for item in packet["results"]],
            sorted(item["context_id"] for item in packet["results"]),
        )

    def test_split_shard_survives_interruption_and_resume_never_recalls_it(self):
        candidates = candidate_packet(("3000", "3001", "3002", "3003"))

        def initial_responses(context_ids, _attempt, call_number):
            return [] if call_number <= 2 else context_ids

        initial_api = AdaptiveR1Responses(initial_responses)
        original_writer = screening._write_screening_result_shard
        interrupted = False

        def write_then_interrupt(*args, **kwargs):
            nonlocal interrupted
            durable = original_writer(*args, **kwargs)
            if not interrupted and len(kwargs["results"]) == 2:
                interrupted = True
                raise KeyboardInterrupt("interrupt after adaptive R1 shard seal")
            return durable

        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary)
            with (
                patch.object(
                    screening,
                    "_write_screening_result_shard",
                    side_effect=write_then_interrupt,
                ),
                patch.object(screening, "_update_cost_report"),
                self.assertRaisesRegex(KeyboardInterrupt, "adaptive R1 shard seal"),
            ):
                screening.run_first_track(
                    output,
                    candidates,
                    runtime_for(initial_api),
                    batch_size=4,
                    concurrency=1,
                )

            checkpoint = json.loads(
                (output / "chatgpt_first_screen_progress.json").read_text(
                    encoding="utf-8"
                )
            )
            shards = list(
                screening._screening_progress_root(output, "chatgpt", "first").rglob(
                    "shard_*.json"
                )
            )
            self.assertEqual(checkpoint["usage"]["calls"], 3)
            self.assertEqual(checkpoint["completed_contexts"], 0)
            self.assertEqual(len(shards), 1)

            resumed_api = AdaptiveR1Responses(
                lambda context_ids, _attempt, _call_number: context_ids
            )
            with patch.object(screening, "_update_cost_report"):
                packet = screening.run_first_track(
                    output,
                    candidates,
                    runtime_for(resumed_api),
                    batch_size=4,
                    concurrency=1,
                )
            ledger = json.loads(
                (output / "screening_problem_ledger.json").read_text(
                    encoding="utf-8"
                )
            )

        self.assertEqual(
            [[pmid_from_context(cid) for cid in values] for values in resumed_api.contexts_by_call],
            [["3002", "3003"]],
        )
        self.assertEqual(packet["usage"]["calls"], 4)
        self.assertEqual(packet["usage"]["input_tokens"], 40)
        self.assertEqual(len(packet["results"]), 4)
        self.assertEqual(ledger["pending_count"], 0)
        self.assertEqual(
            [event["event"] for event in ledger["events"]],
            ["deferred", "resolved"],
        )

    def test_permanent_singletons_trip_retry_circuit_with_exact_audit_and_usage(self):
        pmids = tuple(str(value) for value in range(4000, 4012))
        candidates = candidate_packet(pmids, unique_exposures=True)
        bad_pmids = {"4000", "4001", "4004", "4005", "4008", "4009"}

        def responses(context_ids, _attempt, _call_number):
            if any(pmid_from_context(value) in bad_pmids for value in context_ids):
                return []
            return context_ids

        api = AdaptiveR1Responses(responses)
        with tempfile.TemporaryDirectory() as temporary, patch.object(
            screening, "_update_cost_report"
        ):
            output = Path(temporary)
            with self.assertRaisesRegex(
                screening.UnresolvedScreeningProblems,
                "3 consecutive deferred-retry failures.*PMIDs 4000.*PMIDs 4001.*PMIDs 4004",
            ):
                screening.run_first_track(
                    output,
                    candidates,
                    runtime_for(api),
                    batch_size=2,
                    concurrency=1,
                )
            checkpoint = json.loads(
                (output / "chatgpt_first_screen_progress.json").read_text(
                    encoding="utf-8"
                )
            )
            ledger = json.loads(
                (output / "screening_problem_ledger.json").read_text(
                    encoding="utf-8"
                )
            )

        self.assertEqual(len(api.calls), 15)
        self.assertEqual(checkpoint["usage"]["calls"], 15)
        self.assertEqual(checkpoint["usage"]["input_tokens"], 150)
        self.assertEqual(checkpoint["usage"]["output_tokens"], 75)
        self.assertEqual(checkpoint["completed_contexts"], 6)
        self.assertEqual(ledger["pending_count"], 6)
        self.assertEqual(len(ledger["events"]), 6)
        self.assertTrue(
            all(event["problem_type"] == "strict_validation" for event in ledger["events"])
        )
        self.assertEqual(
            sorted(len(record["context_ids"]) for record in ledger["pending"]),
            [1, 1, 1, 2, 2, 2],
        )
        calls_by_exposure = checkpoint["usage"]["by_exposure"]
        for pmid in ("4000", "4001", "4004"):
            self.assertEqual(calls_by_exposure[f"Exposure {pmid}"]["calls"], 4)
        for pmid in ("4005", "4008", "4009"):
            self.assertEqual(calls_by_exposure[f"Exposure {pmid}"]["calls"], 2)
        for pmid in ("4002", "4003", "4006", "4007", "4010", "4011"):
            self.assertEqual(calls_by_exposure[f"Exposure {pmid}"]["calls"], 1)

    def test_no_failure_path_remains_byte_identical_with_exact_batch20_prompts(self):
        candidates = candidate_packet(
            (str(value) for value in range(5000, 5040)),
            unique_exposures=True,
        )

        def always_valid(context_ids, _attempt, _call_number):
            return context_ids

        serial_api = AdaptiveR1Responses(always_valid)
        concurrent_api = AdaptiveR1Responses(always_valid)
        fixed_time = "2026-09-03T12:00:00-04:00"
        with tempfile.TemporaryDirectory() as serial_temporary, tempfile.TemporaryDirectory() as concurrent_temporary:
            serial_output = Path(serial_temporary)
            concurrent_output = Path(concurrent_temporary)
            with (
                patch.object(screening, "utc_now", return_value=fixed_time),
                patch.object(screening, "_update_cost_report"),
            ):
                screening.run_first_track(
                    serial_output,
                    candidates,
                    runtime_for(serial_api),
                    batch_size=20,
                    concurrency=1,
                )
                screening.run_first_track(
                    concurrent_output,
                    candidates,
                    runtime_for(concurrent_api),
                    batch_size=20,
                    concurrency=2,
                )
            serial_bytes = (serial_output / "chatgpt_first_screen.json").read_bytes()
            concurrent_bytes = (
                concurrent_output / "chatgpt_first_screen.json"
            ).read_bytes()

        self.assertEqual(serial_bytes, concurrent_bytes)
        self.assertEqual(
            sorted(len(values) for values in serial_api.contexts_by_call),
            [20, 20],
        )
        self.assertEqual(
            {tuple(values): call["input"] for values, call in zip(serial_api.contexts_by_call, serial_api.calls)},
            {tuple(values): call["input"] for values, call in zip(concurrent_api.contexts_by_call, concurrent_api.calls)},
        )


if __name__ == "__main__":
    unittest.main()
