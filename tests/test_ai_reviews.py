"""Scheduled analysis cannot mutate configuration; approval is explicit, validated and audited."""
import asyncio
from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from app import ai_review as service, ai_review_api as api, ai_review_store as store, server
from app.backtest_command import _tokens, parse_run_command
from app.portfolio import PortfolioManager

META = json.loads((Path(__file__).parent / 'fixtures/backtest/flowrsi_metadata.json').read_text(encoding='utf-8'))
META['sha256'] = 'a' * 64
NAME = 'review-flowrsi-test'
COMMAND = ('docker run -d --name review-flowrsi-test image run /workspace/cBot/FlowRsiBot.algo '
           '--ctid=trader@example.com --pwd-file=/root/ctrader_data/secret --account=123456 '
           '--symbol=EURUSD --period=m15 --BotId=review-flowrsi-test --FastRsiPeriod=6 '
           '--TelegramBotToken=private-token-value')


class FakeDocker:
    is_available = True

    def __init__(self):
        self.state = 'running'
        self.calls = []
        self.fail_start = False

    def get_container_status(self, name):
        return {'status': self.state}

    def stop_container(self, name):
        self.calls.append('stop')
        self.state = 'exited'
        return {'success': True}

    def remove_container(self, name):
        self.calls.append('remove')
        self.state = 'not_found'
        return {'success': True}

    def start_container(self, name, command):
        self.calls.append('start')
        if self.fail_start:
            return {'success': False}
        self.state = 'running'
        return {'success': True}

    def get_container_logs(self, name, tail):
        return 'Logged in trader@example.com token=private-token-value'


@pytest.fixture
def env(tmp_path, monkeypatch):
    pm = PortfolioManager(str(tmp_path / 'review.db'))
    pm.add_cbot_config(NAME, 'test bot', COMMAND)
    for module in (store, service, api):
        monkeypatch.setattr(module, 'get_portfolio_manager', lambda: pm)
    meta = deepcopy(META)
    monkeypatch.setattr(service, 'metadata_for', lambda cfg: (parse_run_command(cfg['name'], cfg['run_command']), meta))
    evidence = {'trades': 12, 'wins': 4, 'net_pnl': -5, 'log_lines': 30,
                'window_start': '2026-12-01T00:00:00+00:00', 'window_end': '2026-12-02T00:00:00+00:00', 'logs': []}
    monkeypatch.setattr(service, 'collect_evidence', lambda *args: evidence.copy())
    chat = AsyncMock(return_value=json.dumps({'summary': 'Cần backtest thêm; đây là giả thuyết.', 'changes': {'FastRsiPeriod': 8}}))
    monkeypatch.setattr(service, 'create_llm_client', lambda: SimpleNamespace(chat=chat, thinking_options=lambda enabled: {}))
    docker = FakeDocker()
    monkeypatch.setattr(service, 'docker_manager', docker)
    return SimpleNamespace(pm=pm, meta=meta, chat=chat, docker=docker, evidence=evidence, client=TestClient(server.app))


def proposal(env):
    with store.connect() as conn:
        review_id = store.enqueue(conn, NAME, 24)
    claimed = service.claim_next()
    assert claimed['id'] == review_id
    assert service.claim_next() is None
    asyncio.run(service.run_review(claimed))
    return review_id


def read(review_id):
    with store.connect() as conn:
        return store.get(conn, review_id)


def test_review_is_only_a_proposal_until_explicit_approval(env):
    review_id = proposal(env)
    assert read(review_id)['status'] == 'pending'
    assert env.pm.get_cbot_config(NAME)['run_command'] == COMMAND
    assert env.docker.calls == []
    assert env.client.post(f'/api/ai-reviews/{review_id}/approve', json={}).status_code == 422
    public = env.client.get('/api/ai-reviews').text
    for private in ('baseline_command', 'applied_command', 'private-token-value', 'trader@example.com'):
        assert private not in public
    response = env.client.post(f'/api/ai-reviews/{review_id}/approve', json={'confirm': True})
    assert response.status_code == 200, response.text
    assert response.json()['status'] == 'applied'
    new_command = env.pm.get_cbot_config(NAME)['run_command']
    assert parse_run_command(NAME, new_command).params['FastRsiPeriod'] == '8'
    assert [t for t in _tokens(new_command) if not t.startswith('--FastRsiPeriod=')] == [t for t in _tokens(COMMAND) if not t.startswith('--FastRsiPeriod=')]
    assert env.docker.calls == ['stop', 'remove', 'start']
    assert response.json()['approved_at'] is not None
    assert 'trader@example.com' not in response.text and 'private-token-value' not in response.text
    assert env.client.post(f'/api/ai-reviews/{review_id}/approve', json={'confirm': True}).status_code == 409
    assert env.docker.calls == ['stop', 'remove', 'start']


def test_reject_never_changes_config_and_unblocks_review(env):
    review_id = proposal(env)
    assert env.client.post('/api/ai-reviews/run', json={'bot_name': NAME}).status_code == 409
    assert env.client.post(f'/api/ai-reviews/{review_id}/reject').json()['status'] == 'rejected'
    assert env.pm.get_cbot_config(NAME)['run_command'] == COMMAND
    assert env.client.post('/api/ai-reviews/run', json={'bot_name': NAME}).status_code == 202
    assert env.docker.calls == []


@pytest.mark.parametrize('changes', [{'ApiUrl': 'bad'}, {'FastRsiPeriod': 0}, {'FastRsiPeriod': True},
    {'FastRsiPeriod': float('nan')}, {'FastRsiPeriod': 8, 'MadeUp': 10}, {'FastRsiPeriod': 2.5}])
def test_invalid_ai_output_cannot_be_approved(env, changes):
    env.chat.return_value = json.dumps({'summary': 'test', 'changes': changes})
    review_id = proposal(env)
    assert read(review_id)['status'] == 'failed'
    assert env.client.post(f'/api/ai-reviews/{review_id}/approve', json={'confirm': True}).status_code == 409
    assert env.pm.get_cbot_config(NAME)['run_command'] == COMMAND
    assert not env.docker.calls


def test_insufficient_evidence_skips_model(env):
    env.evidence.update(trades=1, log_lines=0)
    assert read(proposal(env))['status'] == 'no_changes'
    env.chat.assert_not_awaited()


def test_model_timeout_never_updates_config(env):
    env.chat.side_effect = TimeoutError('secret-provider-error')
    result = read(proposal(env))
    assert result['status'] == 'failed'
    assert 'secret-provider-error' not in result['error']
    assert env.pm.get_cbot_config(NAME)['run_command'] == COMMAND


@pytest.mark.parametrize('kind', ['config', 'build', 'open_positions', 'docker'])
def test_stale_or_unsafe_apply_refused_without_side_effects(env, monkeypatch, kind):
    review_id = proposal(env)
    if kind == 'config':
        env.pm.update_cbot_config(NAME, 'test', COMMAND + ' --TargetRiskReward=2')
    elif kind == 'build':
        env.meta['sha256'] = 'b' * 64
    elif kind == 'open_positions':
        monkeypatch.setattr(env.pm, 'open_position_counts', lambda: {NAME: 1})
    else:
        env.docker.is_available = False
    expected = env.pm.get_cbot_config(NAME)['run_command']
    assert env.client.post(f'/api/ai-reviews/{review_id}/approve', json={'confirm': True}).status_code == 409
    assert env.pm.get_cbot_config(NAME)['run_command'] == expected
    assert not env.docker.calls
    assert read(review_id)['status'] == 'pending'


def test_failed_reload_can_be_retried_and_restores_running_state(env):
    review_id = proposal(env)
    env.docker.fail_start = True
    assert service.approve(review_id)['status'] == 'apply_failed'
    assert env.docker.state == 'not_found'
    assert parse_run_command(NAME, env.pm.get_cbot_config(NAME)['run_command']).params['FastRsiPeriod'] == '8'
    env.docker.fail_start = False
    assert service.approve(review_id)['status'] == 'applied'
    assert env.docker.state == 'running'
    assert env.docker.calls == ['stop', 'remove', 'start', 'remove', 'start']


def test_stopped_bot_is_not_started_by_approval(env):
    review_id = proposal(env)
    env.docker.state = 'exited'
    assert service.approve(review_id)['status'] == 'applied'
    assert env.docker.calls == ['remove']


def test_config_compare_and_swap_preserves_concurrent_edit(env, monkeypatch):
    review_id = proposal(env)
    edited = COMMAND + ' --TargetRiskReward=2'
    def counts():
        env.pm.update_cbot_config(NAME, 'other session', edited)
        return {}
    monkeypatch.setattr(env.pm, 'open_position_counts', counts)
    assert env.client.post(f'/api/ai-reviews/{review_id}/approve', json={'confirm': True}).status_code == 409
    assert env.pm.get_cbot_config(NAME)['run_command'] == edited
    assert read(review_id)['status'] == 'pending'
    assert not env.docker.calls


def test_schedules_persist_are_idempotent_and_never_apply(env):
    with store.connect() as conn:
        store.save_schedule(conn, NAME, True, 1, 24, now=1000)
    store.queue_due(now=4500)
    assert service.claim_next() is None
    store.queue_due(now=4700)
    store.queue_due(now=4700)
    review = service.claim_next()
    assert review['bot_name'] == NAME and review['lookback_hours'] == 24
    asyncio.run(service.run_review(review))
    store.queue_due(now=8400)
    with store.connect() as conn:
        assert conn.execute('SELECT COUNT(*) FROM ai_reviews').fetchone()[0] == 1
        assert conn.execute('SELECT next_run FROM ai_review_schedules').fetchone()[0] == 12000
        store.save_schedule(conn, NAME, False, 1, 24, now=8400)
    assert read(review['id'])['status'] == 'pending'
    assert env.pm.get_cbot_config(NAME)['run_command'] == COMMAND
    assert not env.docker.calls


def test_restart_recovery_never_replays_approval(env):
    review_id = proposal(env)
    with store.connect() as conn:
        conn.execute("UPDATE ai_reviews SET status = 'applying' WHERE id = ?", (review_id,))
    store.recover()
    assert read(review_id)['status'] == 'apply_failed'
    assert not env.docker.calls


def test_schedule_api_validates_and_does_not_create_a_review(env):
    assert env.client.put('/api/ai-reviews/schedule', json={'bot_name': NAME, 'interval_hours': 0}).status_code == 422
    assert env.client.put('/api/ai-reviews/schedule', json={'bot_name': 'unknown'}).status_code == 404
    assert env.client.put('/api/ai-reviews/schedule', json={'bot_name': NAME, 'enabled': True}).status_code == 200
    payload = env.client.get('/api/ai-reviews').json()
    assert payload['schedules'][0]['enabled'] == 1
    assert payload['reviews'] == []


def test_real_evidence_filters_bot_window_and_redacts_secrets(env, tmp_path, monkeypatch):
    # Exercise the real sampler independently of the model/metadata fixture.
    monkeypatch.undo()
    monkeypatch.setattr(store, 'get_portfolio_manager', lambda: env.pm)
    monkeypatch.setattr(service, 'PROJECT_ROOT', tmp_path)
    logs = tmp_path / 'logs'
    logs.mkdir()
    (logs / 'agent_2026-12-20.log').write_text(
        '2026-12-20 17:00:00 [INFO] demo/review-flowrsi-test token=private-token-value trader@example.com\n'
        '2026-12-20 17:00:00 [INFO] other-bot token=other-secret\n'
        '2026-12-20 17:00:00 [INFO] review-flowrsi-test-more unrelated\n'
        '2026-12-20 01:00:00 [INFO] review-flowrsi-test old\n', encoding='utf-8')
    cfg = env.pm.get_cbot_config(NAME)
    evidence = service.collect_evidence(cfg, parse_run_command(NAME, COMMAND), 2,
                                          now=datetime(2026, 12, 20, 11, tzinfo=timezone.utc))
    assert evidence['log_lines'] == 1
    assert 'private-token-value' not in str(evidence)
    assert 'trader@example.com' not in str(evidence)
    assert 'other-secret' not in str(evidence)
