"""Regression coverage for configuration failures observed in September runs."""
from pathlib import Path
from types import SimpleNamespace
import pytest
from automation import gateway_preflight as gateway

ROOT = Path(__file__).resolve().parents[1]


def test_gateway_accepts_saved_base_uri_alias_and_requires_independent_models(monkeypatch, capsys):
    monkeypatch.setenv("CORNELL_API_KEY", " test-key ")
    monkeypatch.delenv("CORNELL_API_BASE_URL", raising=False)
    monkeypatch.setenv("API_BASE_URI", " https://gateway.example/v1 ")
    captured = {}
    def client(**kwargs):
        captured.update(kwargs)
        return SimpleNamespace(models=SimpleNamespace(list=lambda: [SimpleNamespace(id=name) for name in gateway.required_models()]))
    monkeypatch.setattr(gateway, "OpenAI", client)
    gateway.check()
    assert captured["api_key"] == "test-key"
    assert captured["base_url"] == "https://gateway.example/v1"
    assert "test-key" not in capsys.readouterr().out
    monkeypatch.setattr(gateway, "OpenAI", lambda **kwargs: SimpleNamespace(models=SimpleNamespace(list=lambda: [SimpleNamespace(id=name) for name in ["gpt-5.6-luna", "gpt-5.6-sol", "gpt-6-astra"]])))
    with pytest.raises(RuntimeError, match="Requested models unavailable.*claude-opus-5.*gemini-3.7-flash"):
        gateway.check()


def test_workflow_installs_fonts_before_validation_even_for_preflight():
    workflow = (ROOT / ".github/workflows/monthly-evidence-update.yml").read_text()
    font_step = workflow.index("- name: Install plot fonts")
    validation_step = workflow.index("- name: Validate automation and scientific release gates")
    assert font_step < validation_step
    assert "if:" not in workflow[font_step:validation_step]
    assert "fonts-noto-cjk" in workflow[font_step:validation_step]
    assert "MONTHLY_REQUIRE_VALID_NCBI_KEY: 'true'" not in workflow
    assert "secrets.CORNELL_API_BASE_URL || secrets.API_BASE_URI" in workflow
    assert "monthlyHumanReview/" in workflow
