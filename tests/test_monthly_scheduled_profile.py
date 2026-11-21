"""Proof of the model/effort contract and recovery behavior without paid model calls."""
import json
from pathlib import Path
from types import SimpleNamespace

from automation import gateway_preflight, monthly_adjudication, monthly_pipeline
from automation import monthly_profile as profile
from automation import monthly_release


def test_schedule_sends_exact_model_efforts_and_restores_the_environment(monkeypatch):
    monkeypatch.delenv(profile.ENV, raising=False)
    assert profile.request_options(profile.MODELS['r1']) == {}
    with profile.scheduled():
        assert set(gateway_preflight.required_models()) == set(profile.MODELS.values())
        for stage, model in profile.MODELS.items():
            effort = 'high' if stage == 'gemini' else 'xhigh'
            assert profile.request_options(model) == {
                'reasoning_effort': effort, 'extra_body': {'drop_params': False}}
            assert profile.request_options(model, responses=True) == {
                'reasoning': {'effort': effort}, 'extra_body': {'drop_params': False}}
    assert not profile.enabled()


def test_adjudication_requests_and_records_effort(monkeypatch):
    received = {}
    def respond(**kwargs):
        received.update(kwargs)
        return SimpleNamespace(output_text='{}', model=profile.MODELS['adjudicator'],
                               reasoning=SimpleNamespace(effort='xhigh'), id='test', usage=None)
    monkeypatch.setattr(monthly_adjudication, '_client', lambda: SimpleNamespace(responses=SimpleNamespace(create=respond)))
    result = monthly_adjudication.cornell_transport({'input': {}, 'reasoning_effort': 'xhigh'})
    assert received['reasoning'] == {'effort': 'xhigh'}
    assert received['extra_body'] == {'drop_params': False}
    assert result['reasoning_effort_reported'] == 'xhigh'


def test_old_checkpoint_keeps_searches_and_leaves_older_model_decisions_in_original(tmp_path, monkeypatch):
    repo, archive = tmp_path / 'repo', tmp_path / 'artifact'
    repo.mkdir()
    monkeypatch.setattr(monthly_release, 'ROOT', repo)
    run_id = '2026-11-01_2026-11-19'
    active = Path(monthly_pipeline.ACTIVE_PATH)
    pointer = {'repository': 'example', 'start_date': '2026-11-01', 'end_date': '2026-11-19', 'run_id': run_id}
    monthly_pipeline.atomic_json(archive / active, pointer)
    relative = Path('data/monthly_updates') / run_id
    monthly_pipeline.atomic_json(archive / relative / 'discovery_progress.json', {'completed_queries': []})
    monthly_pipeline.atomic_json(archive / relative / 'first_screen.json', {'model': 'older'})
    assert monthly_release.restore_previous_discovery(archive, active, run_id) == 2
    assert json.loads((repo / active).read_text()) == pointer
    assert (repo / relative / 'discovery_progress.json').read_bytes() == (archive / relative / 'discovery_progress.json').read_bytes()
    assert not (repo / relative / 'first_screen.json').exists()
    assert (archive / relative / 'first_screen.json').is_file()

def test_preprint_producer_uses_the_scheduled_full_text_models():
    from automation.preprint_recovery import preprint_screening
    assert preprint_screening.MODELS == {
        track: (profile.MODELS[role], profile.EFFORT[role])
        for track, role in (("luna", "luna"), ("gemini", "gemini"), ("astra", "adjudicator"))
    }
