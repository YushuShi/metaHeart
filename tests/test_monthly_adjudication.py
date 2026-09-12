import csv
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

MODULE = Path(__file__).resolve().parents[1] / "automation/monthly_adjudication.py"
spec = importlib.util.spec_from_file_location("monthly_adjudication", MODULE)
adjudication = importlib.util.module_from_spec(spec)
spec.loader.exec_module(adjudication)
CID = "123|Fibre|Bladder cancer"


class MonthlyAdjudicationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.run = Path(self.temp.name) / "run"
        self.reports = Path(self.temp.name) / "reports"
        self.run.mkdir()
        self.article = {"pmid": "123", "title": "Fibre and bladder cancer", "abstract": "The study included 200 adults. The risk ratio was 0.8.",
                        "candidate_contexts": [{"exposure": "Fibre", "cancer": "Bladder cancer", "outcome": "Incidence"}]}
        self.r2 = {"context_id": CID, "pmid": "123", "exposure": "Fibre", "cancer": "Bladder cancer", "eligibility": "INCLUDE",
                   "extraction": {"total_n": 200, "effect_size": .8, "effect_type": "RR", "ci_lower": .6, "ci_upper": 1.1},
                   "jbi": {"grade": "Fair", "answers": {"q1": "Unclear", "q2": "Yes"}}}
        self.r3 = {**self.r2, "extraction": {**self.r2["extraction"], "total_n": 300}, "pmc_source_status": "full_text",
                   "jbi": {"grade": "Moderate", "answers": {"q1": "Yes", "q2": "Yes"}}}
        self.write_packets()

    def write(self, name, value):
        (self.run / name).write_text(json.dumps(value))

    def write_packets(self):
        self.write("candidates.json", {"articles": [self.article]})
        self.write("first_screen.json", {"results": [{"context_id": CID, "decision": "PASS"}]})
        self.write("second_screen.json", {"results": [self.r2]})
        self.write("full_text_review.json", {"results": [self.r3]})
        self.write("final_screening.json", {"results": [self.r3]})

    def response(self, request):
        source = request["input"]
        return {"model": adjudication.MODEL, "response_id": "fixture-response", "usage": {"input_tokens": 10}, "result": {
            **{key: source[key] for key in ("context_id", "pmid", "exposure", "disease")},
            "recommendation": "KEEP_R2", "confidence": "high", "rationale": "The abstract explicitly reports 200 adults.",
            "evidence_source": "abstract", "evidence_quote": "The study included 200 adults.", "requires_full_text": False}}

    def test_resume_exact_receipts_without_calls_and_source_immutability(self):
        original = {p.name: p.read_bytes() for p in self.run.glob("*.json")}
        calls = []
        def transport(request):
            calls.append(request)
            return self.response(request)
        one = adjudication.adjudicate_run(self.run, self.reports, transport)
        two = adjudication.adjudicate_run(self.run, self.reports, transport)
        self.assertEqual(len(calls), 1)
        self.assertTrue(one["complete"])
        self.assertEqual(two["blocked_context_ids"], [CID])
        self.assertEqual(one["counts"]["resolved_recommendations"], 1)
        self.assertFalse(one["human_approval_applied"])
        self.assertEqual(original, {name: (self.run / name).read_bytes() for name in original})

    def test_expected_r1_r2_exclusion_missing_recovery_and_jbi_upgrade_are_not_disputes(self):
        self.r2["eligibility"] = "EXCLUDE"
        self.write_packets()
        self.write("full_text_review.json", {"results": []})
        self.assertEqual(adjudication.detect_discrepancies(self.run)[0], [])
        self.r2["eligibility"] = "INCLUDE"
        self.r2["extraction"]["total_n"] = None
        self.write_packets()
        self.assertEqual(adjudication.detect_discrepancies(self.run)[0], [])
        self.r3["pmc_source_status"] = "partial_record"
        self.r2["extraction"]["total_n"] = 200
        self.write_packets()
        self.assertEqual(adjudication.detect_discrepancies(self.run)[0], [])

    def test_jbi_downgrade_and_definite_answer_reversal(self):
        self.r2["jbi"] = {"grade": "Good", "answers": {"q1": "Yes"}}
        self.r3["jbi"] = {"grade": "Fair", "answers": {"q1": "No"}}
        self.write_packets()
        fields = adjudication.detect_discrepancies(self.run)[0][0]["different_fields"]
        self.assertIn("jbi.grade", fields)
        self.assertIn("jbi.answers.q1", fields)

    def test_different_strata_are_not_numeric_disagreements(self):
        self.r2["extraction"]["gender"] = "Male"
        self.r3["extraction"]["gender"] = "Female"
        self.write_packets()
        self.assertEqual(adjudication.detect_discrepancies(self.run)[0], [])

    def test_shared_additional_estimates_and_exact_sample_counts(self):
        self.r2["extraction"]["gender"] = "Male"
        self.r3["extraction"] = {**self.r2["extraction"], "total_n": 201}
        self.r2["extraction"]["additional_records"] = [{"gender": "Female", "total_n": 500, "effect_size": 1.1}]
        self.r3["extraction"]["additional_records"] = [{"gender": "Female", "total_n": 500, "effect_size": 1.6}]
        self.write_packets()
        fields = adjudication.detect_discrepancies(self.run)[0][0]["different_fields"]
        self.assertIn("extraction.total_n", fields)
        self.assertIn("extraction.additional_records[0].effect_size", fields)

    def test_pending_validation_never_counts_as_vote_but_concrete_comparison_does(self):
        self.write("full_text_review.json", {"results": []})
        packet = {"validation_status": "pending_gateway_enablement", "records": [
            {"context_id": CID, "different_fields": ["eligibility"], "chatgpt": {"eligibility": "INCLUDE"}, "deepseek": {"eligibility": "EXCLUDE"}}]}
        self.write("discrepancies.json", packet)
        self.assertEqual(adjudication.detect_discrepancies(self.run)[0], [])
        packet["validation_status"] = "complete"
        self.write("discrepancies.json", packet)
        disputes, _ = adjudication.detect_discrepancies(self.run)
        self.assertEqual(disputes[0]["comparison"], "PRIMARY_VALIDATION")
        packet["records"][0]["deepseek"] = None
        self.write("discrepancies.json", packet)
        self.assertEqual(adjudication.detect_discrepancies(self.run)[0], [])

    def test_empty_run_does_not_require_credentials_or_model(self):
        self.write("full_text_review.json", {"results": []})
        result = adjudication.adjudicate_run(self.run, self.reports, lambda _: self.fail("No model call expected"))
        self.assertTrue(result["complete"])
        self.assertEqual(result["blocked_context_ids"], [])
        self.assertTrue(Path(result["csv_path"]).is_file())

    def test_rejects_wrong_identity_ungrounded_evidence_and_model_substitution(self):
        for field, value in (("pmid", "999"), ("evidence_quote", "Invented evidence"), ("confidence", "low")):
            with self.subTest(field=field):
                def bad(request):
                    response = self.response(request)
                    response["result"][field] = value
                    return response
                result = adjudication.adjudicate_run(self.run, self.reports, bad, retry_failed=True)
                self.assertFalse(result["complete"])
                self.assertEqual(result["counts"]["operational_failures"], 1)
        def wrong_model(request):
            return {**self.response(request), "model": "another-model"}
        self.assertFalse(adjudication.adjudicate_run(self.run, self.reports, wrong_model, retry_failed=True)["complete"])

    def test_quota_failure_retained_until_explicit_retry_and_error_sanitized(self):
        calls = []
        def quota(request):
            calls.append(request)
            raise RuntimeError("secret-token https://gateway.example/?key=secret")
        first = adjudication.adjudicate_run(self.run, self.reports, quota)
        second = adjudication.adjudicate_run(self.run, self.reports, quota)
        self.assertEqual(len(calls), 1)
        self.assertFalse(second["complete"])
        self.assertNotIn("secret", Path(first["adjudication_path"]).read_text())
        third = adjudication.adjudicate_run(self.run, self.reports, self.response, retry_failed=True)
        self.assertTrue(third["complete"])
        self.assertTrue(list((self.run / "monthly_adjudication/attempts").glob("*.json")))

    def test_human_csv_annotations_survive_rerun_and_input_change_but_never_approve(self):
        result = adjudication.adjudicate_run(self.run, self.reports, self.response)
        path = Path(result["csv_path"])
        with path.open(encoding="utf-8-sig", newline="") as stream:
            rows = list(csv.DictReader(stream))
        rows[0].update(human_decision="include", reviewer="Reviewer A", comment="Checked article.")
        with path.open("w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=list(rows[0])); writer.writeheader(); writer.writerows(rows)
        result = adjudication.adjudicate_run(self.run, self.reports, self.response)
        self.assertEqual(result["blocked_context_ids"], [CID])
        self.assertIn("Reviewer A", path.read_text())
        self.r3["extraction"]["total_n"] = 400
        self.write_packets()
        result = adjudication.adjudicate_run(self.run, self.reports, self.response)
        self.assertIn("superseded_input_preserved", path.read_text())
        self.assertIn("Checked article.", path.read_text())

    def test_csv_formula_injection_blocked_in_source_and_annotations(self):
        self.article["title"] = " \t=HYPERLINK(\"bad\")"
        self.write_packets()
        result = adjudication.adjudicate_run(self.run, self.reports, self.response)
        with Path(result["csv_path"]).open(encoding="utf-8-sig", newline="") as stream:
            row = next(csv.DictReader(stream))
        self.assertTrue(row["title"].startswith("'"))
        self.assertTrue(adjudication._csv_safe("\t@SUM(A1:A2)").startswith("'"))

    def test_changed_receipt_or_stage_identity_rejected(self):
        result = adjudication.adjudicate_run(self.run, self.reports, self.response)
        receipt = next((self.run / "monthly_adjudication/receipts").glob("*.json"))
        value = json.loads(receipt.read_text()); value["request_digest"] = "invalid"; receipt.write_text(json.dumps(value))
        with self.assertRaises(ValueError):
            adjudication.adjudicate_run(self.run, self.reports, self.response)
        self.r3["pmid"] = "888"
        self.write_packets()
        with self.assertRaises(ValueError):
            adjudication.detect_discrepancies(self.run)

    def test_preflight_requires_exact_model(self):
        client = SimpleNamespace(models=SimpleNamespace(list=lambda: [SimpleNamespace(id=adjudication.MODEL)]))
        self.assertTrue(adjudication.preflight(client)["available"])
        client.models.list = lambda: [SimpleNamespace(id="substitute")]
        with self.assertRaises(RuntimeError):
            adjudication.preflight(client)

    def test_sources_cannot_change_during_transport(self):
        def mutation(request):
            self.write("final_screening.json", {"changed": True})
            return self.response(request)
        with self.assertRaises(RuntimeError):
            adjudication.adjudicate_run(self.run, self.reports, mutation)


if __name__ == "__main__":
    unittest.main()
