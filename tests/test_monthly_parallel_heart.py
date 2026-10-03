"""Exercise Heart's real native packet/schema/source gates with mocked transport."""
import copy
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from automation import monthly_parallel as common
from automation import monthly_parallel_heart as bridge
from scripts import dual_screening as screening
from scripts import run_screening_validation as validation

ROOT = Path(__file__).resolve().parents[1]


def read(path):
    return json.loads(path.read_text())


def seed(run_dir):
    candidates = {"schema_version": 1, "publication_date_start": "2026-09-01",
                  "publication_date_end": "2026-09-30", "articles": []}
    for pmid, pmcid in (("123", "PMC123"), ("124", ""), ("125", "")):
        candidates["articles"].append({
            "pmid": pmid, "pmcid": pmcid, "title": "Diet and incident cardiovascular disease",
            "abstract": "Prospective cohort of dietary tomato intake and cardiovascular disease.",
            "mesh": [], "authors": ["Example A"],
            "candidate_contexts": [{"exposure": "Tomato", "cancer": "Cardiovascular disease", "outcome": "Incidence"}],
        })
    expected = screening.expected_contexts(candidates)
    rows = screening.validate_first({"results": [
        {"context_id": cid, "decision": "FAIL" if base["pmid"] == "125" else "PASS", "reason": "Screened abstract."}
        for cid, base in expected.items()]}, expected)
    first = {
        "schema_version": 2, "track": "chatgpt", "model": screening.CHATGPT_FIRST_MODEL,
        "protocol_version": screening.FIRST_SCREEN_PROTOCOL_VERSION,
        "input_digest": screening.first_input_digest(candidates, screening.CHATGPT_FIRST_MODEL),
        "source_candidates": 3, "source_contexts": 3, "pass": 2, "fail": 1,
        "usage": {**screening.empty_usage(screening.CHATGPT_FIRST_MODEL), "calls": 1, "input_tokens": 100},
        "results": rows, "packet_seal_version": 1,
    }
    first["packet_sha256"] = screening.stable_json_digest(first)
    screening.save_json(run_dir / "candidates.json", candidates)
    screening.save_json(run_dir / "chatgpt_first_screen.json", first)
    screening.save_json(run_dir / "first_screen.json", first)
    output, *_ = common.seed_current_run(run_dir)
    return output, expected


def include(cid):
    extraction = {field: None for field in screening.EXTRACTION_FIELDS}
    extraction.update(exposure_subtype="whole_food", exposure_classification_ambiguous=False,
                      wald_inputs_same_estimate=False, needs_inversion=False,
                      evidence={field: None for field in screening.EVIDENCE_FIELDS})
    return {"context_id": cid, "eligibility": "INCLUDE", "reason": "Quantitative information requires full text.",
            "exclusion_code": None, "extraction": extraction,
            "jbi": {"checklist_type": "cohort", "answers": {
                f"q{i}": "Unclear" if i <= 11 else "NA" for i in range(1, 14)}}}


def gateway(expected):
    client = Mock()
    def respond(**kwargs):
        if kwargs["model"] == bridge.CLAUDE_R2_MODEL:
            payload = {"results": [include(cid) for cid, row in expected.items() if row["pmid"] != "125"]}
        elif kwargs["model"] == bridge.GEMINI_R3_MODEL:
            payload = {"results": [{"context_id": cid, "status": "EXCLUDE", "exclusion_code": "S2-WRONG-OUTCOME",
                                    "reason": "The full text reports mortality only.", "extraction": None, "jbi": None}
                                   for cid, row in expected.items() if row["pmcid"]]}
        else:
            raise AssertionError("Unexpected paid model or repeated R1")
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps(payload)))],
                               usage=SimpleNamespace(prompt_tokens=100, completion_tokens=50, total_tokens=150))
    client.chat.completions.create.side_effect = respond
    return client


@pytest.fixture(autouse=True)
def serial_native_workers(monkeypatch):
    monkeypatch.setenv("SECOND_SCREEN_CONCURRENCY", "1")
    monkeypatch.setenv("FULL_TEXT_CONCURRENCY", "1")


def test_real_native_review_preserves_shared_lineage_gate_and_resume(tmp_path):
    output, expected = seed(tmp_path)
    client = gateway(expected)
    originals = {p.name: p.read_bytes() for p in tmp_path.glob("*.json")}
    raw = ("<article><body><p>" + "Prospective cardiovascular cohort source. " * 100 + "</p></body></article>").encode()
    with patch.object(validation.monthly, "configure_entrez") as configure, patch.object(validation.monthly, "fetch_pmc_full_text", return_value=raw) as fetch:
        status = bridge.run_native(ROOT, tmp_path, output, client)
        assert status["completed_r2"] == 2 and status["completed_r3"] == 1
        fetch.assert_called_once_with("PMC123")
        configure.assert_called_once()
        assert [call.kwargs["model"] for call in client.chat.completions.create.call_args_list] == [bridge.CLAUDE_R2_MODEL, bridge.GEMINI_R3_MODEL]
        client.chat.completions.create.reset_mock()
        fetch.reset_mock()
        bridge.run_native(ROOT, tmp_path, output, client)
        client.chat.completions.create.assert_not_called()
        fetch.assert_not_called()
    shared = read(output / "native_heart/claude_gemini_first_screen.json")
    assert len(shared["results"]) == 3 and shared["r1_calls_performed_for_validation"] == 0
    assert shared["usage"]["calls"] == 0
    r2, r3 = read(output / "claude_r2_results.json"), read(output / "gemini_r3_results.json")
    assert {row["pmid"] for row in r2["results"]} == {"123", "124"}
    assert [row["pmid"] for row in r2["results"] if row["full_text_eligible"]] == ["123"]
    assert r3["results"][0]["full_text_status"] == "EXCLUDE"
    assert r3["results"][0]["third_round_status"] == "COMPLETED"
    assert r3["results"][0]["full_text_characters_reviewed"] >= 2000
    for packet in (r2, r3):
        assert hashlib.sha256((output / packet["native_packet"]).read_bytes()).hexdigest() == packet["native_packet_sha256"]
    assert not list((output / "native_heart/claude_gemini_r3/full_text").glob("*.txt"))
    assert all((tmp_path / name).read_bytes() == contents for name, contents in originals.items())
    assert not (output / "native_heart/claude_gemini_final_screening.json").exists()


def test_missing_substantive_source_blocks_without_invented_gemini_vote(tmp_path):
    output, expected = seed(tmp_path)
    client = gateway(expected)
    with patch.object(validation.monthly, "configure_entrez"), patch.object(validation.monthly, "fetch_pmc_full_text", return_value=b"<article><body><p>Abstract only</p></body></article>"):
        with pytest.raises(screening.ScreeningValidationError, match="complete verified PMC"):
            bridge.run_native(ROOT, tmp_path, output, client)
    assert read(output / "claude_r2_results.json")["results"]
    assert not (output / "gemini_r3_results.json").exists()
    assert [call.kwargs["model"] for call in client.chat.completions.create.call_args_list] == [bridge.CLAUDE_R2_MODEL]
    progress = read(output / "native_heart/claude_gemini_r3/claude_gemini_full_text_review_progress.json")
    assert progress["status"] == "blocked_incomplete_pmc_source"
    assert progress["results_by_context"] == {}


def test_common_monthly_adapter_discovers_heart_and_compares_native_reviews(tmp_path):
    output, expected = seed(tmp_path)
    passing = {cid: row for cid, row in expected.items() if row["pmid"] != "125"}
    primary = screening.validate_second({"results": [include(cid) for cid in passing]}, passing)
    screening.save_json(tmp_path / "second_screen.json", {"model": screening.CHATGPT_SECOND_MODEL, "results": primary})
    screening.save_json(tmp_path / "full_text_review.json", {"model": screening.CHATGPT_FULL_TEXT_MODEL, "results": []})
    raw = ("<article><body><p>" + "Prospective cardiovascular cohort source. " * 100 + "</p></body></article>").encode()
    with patch.object(validation.monthly, "configure_entrez"), patch.object(validation.monthly, "fetch_pmc_full_text", return_value=raw):
        result = common.run_parallel(ROOT, tmp_path, client=gateway(expected))
    assert result["complete"] is True
    assert result["expected_r2"] == result["completed_r2"] == 2
    assert result["required_r3"] == result["completed_r3"] == 1
    comparison = read(tmp_path / common.COMPARISON)
    assert comparison["compared_contexts"] == 2
    assert comparison["records"][0]["claude_gemini"]["stage"] == "R3"
    assert comparison["records"][0]["canonical_resolution"] == "human_review_required"
    assert (output / "native_heart/source_receipt.json").is_file()


@pytest.mark.parametrize("target", ["chatgpt_first_screen.json", "first_screen.json", "monthly_parallel/r1_pass_packet.json"])
def test_altered_or_mismatched_shared_r1_rejected_before_calls(tmp_path, target):
    output, expected = seed(tmp_path)
    path = tmp_path / target
    packet = read(path)
    packet["results"][0]["reason"] = "Altered decision."
    screening.save_json(path, packet)
    client = gateway(expected)
    with pytest.raises(screening.ScreeningValidationError):
        bridge.run_native(ROOT, tmp_path, output, client)
    client.chat.completions.create.assert_not_called()


def test_corrupt_native_response_fails_and_keeps_billed_progress(tmp_path):
    output, expected = seed(tmp_path)
    client = gateway(expected)
    client.chat.completions.create.side_effect = None
    client.chat.completions.create.return_value = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content='{"results": []}'))],
        usage=SimpleNamespace(prompt_tokens=100, completion_tokens=1, total_tokens=101))
    with patch.object(screening.time, "sleep"), pytest.raises((screening.ScreeningValidationError, screening.UnresolvedScreeningProblems)):
        bridge.run_native(ROOT, tmp_path, output, client)
    assert not (output / "claude_r2_results.json").exists()
    assert not (output / "gemini_r3_results.json").exists()
    progress = read(output / "native_heart/claude_gemini_second_screen_progress.json")
    assert progress["usage"]["calls"] > 0
    assert (output / "native_heart/screening_problem_ledger.json").exists()


@pytest.mark.parametrize("p_value,trend", [(None, False), (0.03, False), (0.03, True)])
def test_durable_replay_preserves_actual_p_value_context_without_new_excerpts(tmp_path, p_value, trend):
    _, expected = seed(tmp_path)
    cid = next(iter(expected))
    base = {cid: expected[cid]}
    raw = include(cid)
    raw["extraction"].update(effect_size=1.5, effect_type="RR", total_n=1000, p_value=p_value,
                             comparison_type="Highest versus lowest", wald_inputs_same_estimate=True)
    if trend:
        raw["extraction"]["evidence"]["p_value"] = {
            "excerpt": "P for trend=0.03", "source": "abstract", "location": "Results",
            "url": "https://pubmed.ncbi.nlm.nih.gov/123/",
        }
        base[cid]["_abstract_text"] += " P for trend=0.03"
    result = screening.validate_second({"results": [raw]}, base)
    original = copy.deepcopy(result)
    for _ in range(3):
        result = screening._validate_durable_screening_results("second", result, base)
        assert result == original
    context = result[0]["extraction"].get("p_value_context") or {}
    assert "context.p_value_reported_as" not in context
    assert "context.p_value" not in context  # numeric/null input was never a source excerpt
    if trend:
        assert "P for trend=0.03" in context.values()
        assert result[0]["extraction"]["ci_lower"] is None
        assert result[0]["extraction"]["ci_upper"] is None
    else:
        assert context == {}
