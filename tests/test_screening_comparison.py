import copy
import csv
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from scripts import screening_comparison as comparison


def extraction(**updates):
    result = {
        "total_n": 1000, "cases": 100, "effect_type": "HR", "effect_size": 1.5,
        "ci_lower": 1.2, "ci_upper": 1.875, "p_value": None,
        "ci_confidence_level": 95.0, "wald_inputs_same_estimate": True,
        "p_value_is_exact": True, "needs_inversion": False,
    }
    result.update(updates)
    return result


def final_record(pmid="123", exposure="Tomato", **updates):
    result = {
        "pmid": pmid, "exposure": exposure, "cancer": "Stroke",
        "context_id": f"{pmid}|{exposure}|Stroke", "final_status": "INCLUDE_META",
        "extraction": extraction(), "authors": ["van der Meer JP"],
    }
    result.update(updates)
    return result


def candidates():
    return {"articles": [{
        "pmid": "123", "title": "Tomato intake and incident stroke",
        "abstract": "The cohort included 1,000 people; the hazard ratio was 1.5.",
        "mesh": ["Stroke", "Diet"], "authors": ["van der Meer JP"],
        "full_text": "NEVER SEND THIS FULL TEXT",
        "evidence": {"quote": "NEVER SEND EVIDENCE"},
    }]}


def disputed_packet():
    return comparison.compare_final_packets(
        {"results": [final_record()]},
        {"results": [final_record(extraction=extraction(total_n=2000))]},
        candidates(),
    )


def model_result(request, *, verdict="chatgpt"):
    return {"results": [{
        "context_id": item["context_id"], "verdict": verdict,
        "explanation": ("The abstract states a cohort of 1,000 people." if verdict != "uncertain" else "The abstract does not establish the disputed values."),
        "abstract_sufficient": verdict != "uncertain",
        "supporting_quote": "The cohort included 1,000 people" if verdict != "uncertain" else None,
    } for item in request["input"]["contexts"]]}


def response(request, **updates):
    result = {
        "result": model_result(request),
        "usage": {"input_tokens": 1000, "output_tokens": 200, "cached_input_tokens": 100},
        "response_id": "response-test",
    }
    result.update(updates)
    return result


def csv_rows(path):
    with path.open(newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


class ComparisonTests(unittest.TestCase):
    def compare(self, left=None, right=None):
        return comparison.compare_final_packets({"results": [left or final_record()]}, {"results": [right or final_record()]}, candidates())

    def test_numeric_formatting_and_rounding_are_ignored_conservatively(self):
        for left, right in ((1, "1.00"), ("0.8200", "0.823"), ("1,000", "1000.0")):
            self.assertTrue(comparison.numeric_equal(left, right))
        self.assertFalse(comparison.numeric_equal(1, 1.04))
        self.assertFalse(comparison.numeric_equal(0.000001, 0.000002))
        self.assertFalse(comparison.numeric_equal(1000, 1001, integer=True))

    def test_cases_verbal_evidence_and_nonquantitative_fields_are_ignored(self):
        left = final_record()
        right = final_record(extraction=extraction(cases=None, exposure_measurement_type="biospecimen", evidence={"effect_size": None}))
        right["jbi"] = {"grade": "Fair"}
        original = copy.deepcopy((left, right))
        self.assertEqual(self.compare(left, right)["records"], [])
        self.assertEqual((left, right), original)

    def test_poolability_disagreement_requires_review_even_when_numbers_match(self):
        for status in ("ELIGIBLE_NOT_POOLABLE", "ELIGIBLE_SUBTYPE_REVIEW"):
            with self.subTest(status=status):
                records = self.compare(final_record(), final_record(final_status=status))["records"]
                self.assertEqual(len(records), 1)
                self.assertEqual(records[0]["discrepancy_fields"], "poolability")

    def test_total_n_discrepancy_contains_identity(self):
        result = self.compare(right=final_record(extraction=extraction(total_n=1001)))["records"][0]
        self.assertEqual(result["discrepancy_fields"], "total_n")
        self.assertEqual(result["PMID"], "123")
        self.assertEqual(result["first_author_last_name"], "van der Meer")
        self.assertEqual(result["disease"], "Stroke")

    def test_matching_either_ci_or_p_is_enough(self):
        left = final_record(extraction=extraction(p_value=0.02))
        right = final_record(extraction=extraction(ci_lower=1.1, ci_upper=2.1, p_value="0.0200"))
        self.assertEqual(self.compare(left, right)["records"], [])
        right["extraction"].update(ci_lower=1.2, ci_upper=1.875, p_value=0.03)
        self.assertEqual(self.compare(left, right)["records"], [])

    def test_ci_can_be_compared_with_exact_wald_p(self):
        left = final_record()
        completed = extraction()
        comparison.add_wald_derivations(completed)
        right = final_record(extraction=extraction(ci_lower=None, ci_upper=None, p_value=completed["p_value"]))
        self.assertEqual(self.compare(left, right)["records"], [])

    def test_bounded_p_is_not_exact_or_synthesized(self):
        left = final_record(extraction=extraction(ci_lower=None, ci_upper=None, p_value=0.05, p_value_is_exact=False, p_value_reported_as="p < 0.05"))
        right = final_record(extraction=extraction(ci_lower=None, ci_upper=None, p_value=0.05))
        record = self.compare(left, right)["records"][0]
        self.assertEqual(record["discrepancy_fields"], "ci_or_p_value")
        self.assertEqual(record["chatgpt_p_value"], "p < 0.05")
        self.assertIsNone(record["chatgpt_ci_lower"])

    def test_missing_same_estimate_provenance_prevents_cross_conversion(self):
        left = final_record(extraction=extraction(wald_inputs_same_estimate=False))
        right = final_record(extraction=extraction(ci_lower=None, ci_upper=None, p_value=0.01, wald_inputs_same_estimate=False))
        self.assertIn("ci_or_p_value", self.compare(left, right)["records"][0]["discrepancy_fields"])

    def test_reversed_ratio_with_swapped_reciprocal_ci_is_same_result(self):
        left = final_record()
        right = final_record(extraction=extraction(effect_size=1 / 1.5, ci_lower=1 / 1.875, ci_upper=1 / 1.2, needs_inversion=True))
        self.assertEqual(self.compare(left, right)["records"], [])

    def test_one_pipeline_exclusion_names_pipeline_and_reason(self):
        right = final_record(final_status="EXCLUDE", extraction=None, exclusion_code="S2-WRONG-OUTCOME", reason="Only prevalent stroke was studied.")
        record = self.compare(right=right)["records"][0]
        self.assertEqual(record["missing_pipeline"], "claude+gemini")
        self.assertEqual(record["exclusion_pipeline"], "claude+gemini")
        self.assertEqual(record["exclusion_reason"], "Only prevalent stroke was studied.")
        self.assertEqual(record["discrepancy_fields"], "inclusion")

    def test_missing_record_is_separate_from_exclusion(self):
        packet = comparison.compare_final_packets({"results": []}, {"results": [final_record()]})
        record = packet["records"][0]
        self.assertEqual(record["missing_pipeline"], "chatgpt")
        self.assertEqual(record["exclusion_reason"], "")
        self.assertEqual(record["chatgpt_status"], "MISSING")

    def test_both_excluded_and_both_missing_values_are_not_disagreements(self):
        item = final_record(final_status="EXCLUDE", extraction=None)
        self.assertEqual(self.compare(item, item)["records"], [])
        item = final_record(extraction=extraction(total_n=None, ci_lower=None, ci_upper=None))
        self.assertEqual(self.compare(item, item)["records"], [])

    def test_duplicate_contexts_are_rejected(self):
        with self.assertRaises(comparison.ComparisonValidationError):
            comparison.compare_final_packets({"results": [final_record(), final_record()]}, {"results": []})

    def test_first_author_structured_and_pubmed_names(self):
        for author, expected in (({"LastName": "de Vries"}, "de Vries"), ("Smith, Jane", "Smith"), ("Smith JA", "Smith"), ("Jane Smith", "Smith")):
            self.assertEqual(comparison.first_author_last_name({"authors": [author]}), expected)

    def test_exclude_nonpoolable_pair_is_resolved_without_manual_discrepancy(self):
        retained=final_record(final_status='ELIGIBLE_NOT_POOLABLE')
        excluded=final_record(final_status='EXCLUDE',extraction=None)
        before=copy.deepcopy((retained,excluded))
        for left,right in [(retained,excluded),(excluded,retained)]:
            result=self.compare(left,right)
            self.assertEqual(result['records'],[])
            resolved=result['nonpoolable_status_resolutions'][0]['record']
            self.assertEqual(resolved['final_status'],'ELIGIBLE_NOT_POOLABLE')
            self.assertFalse(resolved['scientific_pooling_eligible'])
            self.assertEqual(resolved['extraction'],retained['extraction'])
        self.assertEqual((retained,excluded),before)

    def test_eligibility_only_exclusion_resolves_without_final_status(self):
        excluded=final_record(final_status=None,eligibility={'decision':'EXCLUDE'},extraction=None)
        result=self.compare(final_record(final_status='ELIGIBLE_NOT_POOLABLE'),excluded)
        self.assertEqual(result['records'],[])
        self.assertEqual(result['nonpoolable_status_resolutions'][0]['record']['final_status'],'ELIGIBLE_NOT_POOLABLE')

    def test_human_exclusion_is_not_automatically_resolved(self):
        excluded=final_record(final_status='EXCLUDE',extraction=None,manual_review={'decision':'exclude'})
        result=self.compare(final_record(final_status='ELIGIBLE_NOT_POOLABLE'),excluded)
        self.assertEqual(result['nonpoolable_status_resolutions'],[])
        self.assertEqual(result['records'][0]['discrepancy_fields'],'inclusion')


class FableSafetyAndValidationTests(unittest.TestCase):
    def request(self):
        return comparison.build_fable_request(candidates()["articles"][0], disputed_packet()["records"], "claude-fable-5.1")

    def test_request_never_contains_fulltext_or_extraction_prose(self):
        packet = disputed_packet()
        packet["records"][0].update(exclusion_reason="FORBIDDEN FULLTEXT REASON", chatgpt_p_value="FORBIDDEN P EVIDENCE", chatgpt_effect_type="FORBIDDEN EFFECT EVIDENCE")
        request = comparison.build_fable_request(candidates()["articles"][0], packet["records"], "claude-fable-5.1")
        serialized = json.dumps(request)
        self.assertNotIn("NEVER SEND", serialized)
        self.assertNotIn("FORBIDDEN", serialized)
        self.assertNotIn("pubmed_url", serialized)
        self.assertNotIn("tools", request)
        self.assertEqual(set(request["input"]), {"pmid", "title", "abstract", "mesh", "contexts"})

    def test_wrong_model_cannot_be_silently_substituted(self):
        with self.assertRaises(comparison.ComparisonValidationError):
            comparison.build_fable_request(candidates()["articles"][0], disputed_packet()["records"], "claude-opus-5")

    def test_strict_result_coverage_and_quote_grounding(self):
        request = self.request()
        valid = model_result(request)
        self.assertEqual(comparison.validate_fable_response(valid, request), valid["results"])
        for mutate in (
            lambda p: p["results"].clear(),
            lambda p: p["results"].append(copy.deepcopy(p["results"][0])),
            lambda p: p["results"][0].update(supporting_quote="This quotation was invented."),
            lambda p: p["results"][0].update(verdict="uncertain"),
            lambda p: p["results"][0].update(extra="forbidden"),
            lambda p: p["results"][0].update(explanation="First sentence. Second sentence."),
        ):
            payload = copy.deepcopy(valid)
            mutate(payload)
            with self.assertRaises(comparison.ComparisonValidationError):
                comparison.validate_fable_response(payload, request)

    def test_uncertain_response_requires_no_invented_evidence(self):
        request = self.request()
        result = model_result(request, verdict="uncertain")
        self.assertEqual(comparison.validate_fable_response(json.dumps(result), request), result["results"])


class FableReceiptsAndCostTests(unittest.TestCase):
    def run_adjudication(self, root, call, **kwargs):
        return comparison.adjudicate_discrepancies(disputed_packet(), candidates(), root, model="claude-fable-5.1", call_model=call, **kwargs)

    def test_resume_uses_receipt_and_preserves_actual_article_cost(self):
        call = Mock(side_effect=lambda request: response(request, actual_cost_usd=0.123, actual_cost_provenance="Gateway billed_cost"))
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            result = self.run_adjudication(root, call)
            self.assertEqual(result["adjudicated_contexts"], 1)
            self.assertFalse(result["full_text_supplied"])
            self.run_adjudication(root, call)
            self.assertEqual(call.call_count, 1)
            cost = csv_rows(root / "fable51Cost.csv")[0]
            self.assertEqual(cost["cost_usd"], "0.123")
            self.assertEqual(cost["cost_basis"], "gateway_reported")
            self.assertEqual(cost["input_tokens"], "1000")
            self.assertEqual(cost["PMID"], "123")
            self.assertEqual(csv_rows(root / "fable51Uncertain.csv"), [])

    def test_no_price_or_usage_is_never_fabricated_zero(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.run_adjudication(root, lambda request: response(request, usage={}))
            cost = csv_rows(root / "fable51Cost.csv")[0]
            self.assertEqual(cost["cost_usd"], "")
            self.assertEqual(cost["input_tokens"], "")
            self.assertEqual(cost["cost_basis"], "unavailable")

    def test_configured_price_records_provenance_and_cache_discount(self):
        prices = comparison.FablePrices(10, 20, "Explicit test-only configured rates", 1)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.run_adjudication(root, response, prices=prices)
            cost = csv_rows(root / "fable51Cost.csv")[0]
            self.assertAlmostEqual(float(cost["cost_usd"]), 0.0131)
            self.assertEqual(cost["cost_basis"], "configured_price_estimate")
            self.assertEqual(cost["price_provenance"], prices.provenance)

    def test_invalid_charged_response_is_saved_and_not_automatically_repeated(self):
        call = Mock(side_effect=lambda request: response(request, result={"results": []}, actual_cost_usd=0.1))
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for _ in range(2):
                with self.assertRaises(comparison.ComparisonValidationError):
                    self.run_adjudication(root, call)
            self.assertEqual(call.call_count, 1)
            self.assertEqual(csv_rows(root / "fable51Cost.csv")[0]["cost_usd"], "0.1")
            self.run_adjudication(root, lambda request: response(request, actual_cost_usd=0.2), retry_failed=True)
            cost = csv_rows(root / "fable51Cost.csv")[0]
            self.assertAlmostEqual(float(cost["cost_usd"]), 0.3)
            self.assertEqual(cost["api_calls"], "2")

    def test_uncertain_csv_has_pmid_and_exposure(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.run_adjudication(root, lambda request: response(request, result=model_result(request, verdict="uncertain")))
            row = csv_rows(root / "fable51Uncertain.csv")[0]
            self.assertEqual((row["PMID"], row["exposure"]), ("123", "Tomato"))

    def test_multiple_contexts_share_one_article_call(self):
        packet = disputed_packet()
        duplicate = dict(packet["records"][0], context_id="123|Coffee|Stroke", exposure="Coffee")
        packet["records"].append(duplicate)
        call = Mock(side_effect=response)
        with tempfile.TemporaryDirectory() as temporary:
            result = comparison.adjudicate_discrepancies(packet, candidates(), Path(temporary), model="claude-fable-5.1", call_model=call)
            self.assertEqual(result["adjudicated_contexts"], 2)
            self.assertEqual(call.call_count, 1)

    def test_changed_request_retains_historical_cost_without_reusing_verdict(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.run_adjudication(root, lambda request: response(request, actual_cost_usd=0.1))
            packet = disputed_packet()
            packet["records"][0]["claude_gemini_total_n"] = 3000
            call = Mock(side_effect=lambda request: response(request, result=model_result(request, verdict="uncertain"), actual_cost_usd=0.2))
            comparison.adjudicate_discrepancies(packet, candidates(), root, model="claude-fable-5.1", call_model=call)
            self.assertEqual(call.call_count, 1)
            cost = csv_rows(root / "fable51Cost.csv")[0]
            self.assertEqual(cost["api_calls"], "2")
            self.assertAlmostEqual(float(cost["cost_usd"]), 0.3)
            self.assertEqual(csv_rows(root / "fable51Adjudications.csv")[0]["verdict"], "uncertain")

    def test_bad_response_defers_article_and_processes_independent_articles(self):
        packet = disputed_packet()
        packet["records"].append(dict(packet["records"][0], PMID="124", context_id="124|Tomato|Stroke"))
        articles = candidates()
        articles["articles"].append(dict(articles["articles"][0], pmid="124"))
        call = Mock(side_effect=lambda request: response(request, result={"results": []}) if request["input"]["pmid"] == "123" else response(request))
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            with self.assertRaises(comparison.ComparisonValidationError):
                comparison.adjudicate_discrepancies(packet, articles, root, model="claude-fable-5.1", call_model=call)
            self.assertEqual(call.call_count, 2)
            self.assertEqual(len(csv_rows(root / "fable51Cost.csv")), 2)
            self.assertEqual(csv_rows(root / "fable51Adjudications.csv")[0]["PMID"], "124")
            self.assertEqual(json.loads((root / "fable51_summary.json").read_text())["status"], "incomplete")
            with self.assertRaises(comparison.ComparisonValidationError):
                comparison.adjudicate_discrepancies(packet, articles, root, model="claude-fable-5.1", call_model=call)
            self.assertEqual(call.call_count, 2)
            self.assertEqual(csv_rows(root / "fable51Adjudications.csv")[0]["PMID"], "124")


if __name__ == "__main__":
    unittest.main()
