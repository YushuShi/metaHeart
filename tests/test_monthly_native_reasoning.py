"""Exercise the scheduled model contract at the native SDK boundary."""
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import Mock


def test_monthly_screening_transport():
    # Legacy and scheduled imports use different model constants. The same
    # fresh-process boundary is used for native screening in GitHub Actions.
    subprocess.run(
        [sys.executable, __file__],
        cwd=Path(__file__).resolve().parents[1],
        env={**os.environ, "MONTHLY_SCREENING_PROFILE": "2026-11-xhigh-v1"},
        check=True,
    )


class CapturedRequest(BaseException):
    """Stop before any retry, response parsing, or external call."""


def check_wire(endpoint, invoke, model, effort, *, responses=False):
    endpoint.side_effect = CapturedRequest
    try:
        invoke()
    except CapturedRequest:
        pass
    else:
        raise AssertionError("Screening did not reach the expected SDK method")
    kwargs = endpoint.call_args.kwargs
    assert kwargs["model"] == model
    assert kwargs["extra_body"]["drop_params"] is False
    if responses:
        assert kwargs["reasoning"] == {"effort": effort}
    else:
        assert kwargs["reasoning_effort"] == effort


def exercise_native_drivers():
    from automation import monthly_parallel
    from scripts import cost_accounting, dual_screening as screening

    from scripts.validate_monthly_artifacts import EXPECTED_MODELS

    assert EXPECTED_MODELS["chatgpt"] == {
        "first": "gpt-6-luna", "second": "gpt-6.1-sol", "full_text": "gpt-6-luna",
    }
    gateway = Mock()
    primary = screening.TrackRuntime(
        name="chatgpt", client=gateway, api_style="responses",
        first_model=screening.CHATGPT_FIRST_MODEL,
        second_model=screening.CHATGPT_SECOND_MODEL,
        full_text_model=screening.CHATGPT_FULL_TEXT_MODEL,
    )
    for stage, expected in (("first", "gpt-6-luna"), ("second", "gpt-6.1-sol"), ("full_text", "gpt-6-luna")):
        usage = screening.empty_usage(expected)
        assert usage["reasoning_effort"] == "xhigh"
        check_wire(
            gateway.responses.create,
            lambda: screening.call_json(primary, stage, "system", "study", usage),
            expected, "xhigh", responses=True,
        )
    root = Path(__file__).resolve().parents[1]
    driver = monthly_parallel.load_driver(root)
    for stage, key, effort in (("second", "r2", "xhigh"), ("full_text", "r3", "high")):
        expected = {"r2": "claude-opus-5-5", "r3": "gemini-3.8-flash"}[key]
        assert monthly_parallel.MODELS[key] == expected
        assert monthly_parallel.REASONING["reasoning_effort"][key] == effort
        driver.validation.require_requested_model("validation-" + key, expected)
        independent = screening.TrackRuntime(
            name="claude_gemini", client=gateway, api_style="chat_completions",
            first_model=primary.first_model, second_model=driver.CLAUDE_R2_MODEL,
            full_text_model=driver.GEMINI_R3_MODEL,
        )
        check_wire(
            gateway.chat.completions.create,
            lambda: screening.call_json(independent, stage, "system", "study", screening.empty_usage(expected)),
            expected, effort,
        )
    tokens = {"input_tokens": 1_000_000, "output_tokens": 1_000_000}
    assert abs(cost_accounting.estimated_cost_usd(tokens, "gpt-6-luna") - 0.60) < 1e-12
    assert abs(cost_accounting.estimated_cost_usd(tokens, "gpt-6.1-sol") - 12.00) < 1e-12



def exercise_reported_policy():
    from types import SimpleNamespace as Box
    from unittest.mock import patch
    from automation import monthly_parallel, monthly_profile
    from scripts import dual_screening as screening

    model = monthly_profile.MODELS["r1"]
    response = Box(model=model, reasoning={"effort": "low"}, output_text="{}",
                   usage=Box(input_tokens=120, output_tokens=35),
                   choices=[Box(message=Box(content="{}"))])
    gateway = Mock()
    gateway.responses.create.return_value = response
    runtime = screening.TrackRuntime(name="chatgpt", client=gateway, api_style="responses",
        first_model=model, second_model=monthly_profile.MODELS["sol"], full_text_model=model)
    usage = screening.empty_usage(model)
    try:
        screening.call_json(runtime, "first", "system", "source", usage)
    except monthly_profile.ResponsePolicyMismatch:
        pass
    else:
        raise AssertionError("Mismatched R1 effort was accepted")
    assert usage["calls"] == 1 and usage["input_tokens"] == 120
    assert usage["reasoning_effort_reported_counts"] == {"low": 1}
    assert gateway.responses.create.call_count == 1

    response.model = monthly_profile.MODELS["gemini"]
    response.reasoning = None
    response.reasoning_effort = "medium"
    gateway.chat.completions.create.return_value = response
    independent = screening.TrackRuntime(name="claude_gemini", client=gateway, api_style="chat_completions",
        first_model=model, second_model=monthly_profile.MODELS["opus"], full_text_model=response.model)
    usage = screening.empty_usage(response.model)
    try:
        screening.call_json(independent, "full_text", "system", "source", usage)
    except monthly_profile.ResponsePolicyMismatch:
        pass
    else:
        raise AssertionError("Mismatched R3 effort was accepted")
    assert usage["calls"] == 1 and usage["reasoning_effort_reported_counts"] == {"medium": 1}
    assert gateway.chat.completions.create.call_count == 1


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    exercise_native_drivers()
    exercise_reported_policy()
