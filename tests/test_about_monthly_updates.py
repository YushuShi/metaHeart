import json

import pytest

import app as web


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(web, 'BASE_DIR', str(tmp_path))
    workflow = tmp_path / '.github/workflows/monthly-evidence-update.yml'
    workflow.parent.mkdir(parents=True)
    workflow.write_text("on:\n  schedule:\n    - cron: '33 6 28 * *'\n")
    return web.app.test_client()


def test_source_reports_schedule_before_first_publication(client):
    assert client.get('/api/monthly-update-status').get_json() == {
        'repository': 'metaHeart', 'on_hold': False, 'crons': ['33 6 28 * *'], 'completed_at': None,
    }


@pytest.mark.parametrize(('repository', 'status', 'value', 'expected'), [
    ('metaHeart', 'completed', '2026-11-29T00:05:00+02:00', '2026-11-28T22:05:00Z'),
    ('metaHeart', 'completed', '2026-11-29T00:05:00', None),
    ('metaHeart', 'completed', 'unknown', None),
    ('metaHeart', 'running', '2026-11-29T00:05:00Z', None),
    ('metaGut', 'completed', '2026-11-29T00:05:00Z', None),
])
def test_source_requires_own_completed_release(client, tmp_path, repository, status, value, expected):
    path = tmp_path / 'data/monthly_automation/state.json'
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({'repository': repository, 'status': status, 'completed_at': value}))
    assert client.get('/api/monthly-update-status').get_json()['completed_at'] == expected


def test_about_shows_only_own_schedule_and_last_published_update(client, tmp_path):
    response = client.get('/about')
    assert response.status_code == 200
    text = response.get_data(as_text=True)
    section = text.split('<dl class="monthly-updates"', 1)[1].split('</dl>')[0]
    assert 'Day 28 of each month at 06:33 UTC' in section
    assert 'No published update recorded' in section and 'metaOnco' not in section

    receipt = tmp_path / 'data/monthly_automation/state.json'
    receipt.parent.mkdir(parents=True)
    receipt.write_text(json.dumps({
        'repository': 'metaHeart', 'status': 'completed', 'completed_at': '2026-11-29T00:05:00+02:00',
    }))
    text = client.get('/about').get_data(as_text=True)
    assert '<time datetime="2026-11-28T22:05:00+00:00">2026-11-28 22:05 UTC</time>' in text


def test_new_schedule_reaches_about_and_partner_endpoint(client, tmp_path):
    workflow = tmp_path / '.github/workflows/monthly-evidence-update.yml'
    workflow.write_text("on:\n  schedule:\n    - cron: '5 4 3 * *'\n    - cron: '0 7 * * 1'\n")
    assert client.get('/api/monthly-update-status').get_json()['crons'] == ['5 4 3 * *', '0 7 * * 1']
    text = client.get('/about').get_data(as_text=True)
    assert 'Day 3 of each month at 04:05 UTC' in text and '0 7 * * 1 (UTC)' in text
