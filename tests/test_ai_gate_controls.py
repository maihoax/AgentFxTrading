"""Operator opt-out persists, bypasses the model, and still observes the risk guard."""
from unittest.mock import AsyncMock
import asyncio

import pytest
from fastapi.testclient import TestClient

from app import ai_gates, dashboard, server
from app.portfolio import PortfolioManager


@pytest.fixture
def pm(tmp_path, monkeypatch):
    manager = PortfolioManager(str(tmp_path / 'gates.db'))
    monkeypatch.setattr(dashboard, 'get_portfolio_manager', lambda: manager)
    monkeypatch.setattr(server, 'portfolio_manager', manager)
    manager.add_cbot_config('flowrsi-test', 'test', 'ctrader run FlowRsiBot.algo --BotId=flowrsi-test')
    return manager


def test_gate_selection_atomic_validation_and_persistence(pm):
    client = TestClient(server.app)
    assert client.get('/api/ai-gates').json()['gates'][0]['enabled'] is True
    response = client.post('/api/ai-gates', json={'bot_ids': ['flowrsi-test', 'unknown'], 'enabled': False})
    assert response.status_code == 422
    assert client.get('/api/ai-gates').json()['gates'][0]['enabled'] is True
    assert client.post('/api/ai-gates', json={'bot_ids': ['flowrsi-test'], 'enabled': False}).status_code == 200
    reloaded = PortfolioManager(str(pm.db_path))
    conn = reloaded._get_conn()
    try:
        assert not ai_gates.enabled(conn, 'flowrsi-test')
        assert ai_gates.enabled(conn, 'other')
    finally:
        conn.close()
    assert client.post('/api/ai-gates', json={'bot_ids': ['flowrsi-test'], 'enabled': True}).json()['gates'][0]['enabled'] is True


@pytest.mark.parametrize('flag', ['--UseDirectAiApi=true', '--UseAiGateMode=false', '--UseAiGateMode "false"'])
def test_non_hub_gates_excluded(flag):
    assert not ai_gates.supports_hub({'run_command': 'FlowRsiBot.algo ' + flag})


@pytest.mark.parametrize('allowed,expected', [(True, 'BUY'), (False, 'HOLD')])
def test_off_skips_model_but_keeps_risk_guard(pm, monkeypatch, allowed, expected):
    conn = pm._get_conn()
    ai_gates.save(conn, ['flowrsi-test'], False)
    conn.commit()
    conn.close()
    model = AsyncMock(side_effect=AssertionError('OFF must never call the model'))
    monkeypatch.setattr(server.llm_client, 'chat', model)
    monkeypatch.setattr(pm, 'check_risk', lambda **kwargs: (allowed, 'test risk limit'))
    monkeypatch.setattr(server, 'get_tms_cross_lock', lambda snapshot: ('NEUTRAL', 0, 'test'))
    monkeypatch.setattr('app.news_service.is_news_blackout_active', AsyncMock(return_value=(False, '', 0)))
    snapshot = server.MarketSnapshot(bot_id='flowrsi-test', symbol='EURUSD', timeframe='Minute15',
                                     bid=1.1, ask=1.1001, candidate_action='BUY',
                                     technical_sl_price=1.09, technical_tp_price=1.12)
    decision = asyncio.run(server.trade_decision(snapshot))
    assert decision.action == expected
    model.assert_not_called()


def test_off_never_adds_to_open_positions():
    snapshot = server.MarketSnapshot(symbol='EURUSD', timeframe='Minute15', bid=1.1, ask=1.1001,
                                     candidate_action='BUY', active_positions=[{'symbol': 'EURUSD'}])
    assert ai_gates.technical_decision(snapshot, True, False)['action'] == 'HOLD'


def test_default_on_calls_model(pm, monkeypatch):
    model = AsyncMock(return_value='{"action":"HOLD","confidence":80,"reason":"model response"}')
    monkeypatch.setattr(server.llm_client, 'chat', model)
    monkeypatch.setattr(pm, 'check_risk', lambda **kwargs: (True, ''))
    monkeypatch.setattr(server, 'get_tms_cross_lock', lambda snapshot: ('NEUTRAL', 0, 'test'))
    monkeypatch.setattr('app.news_service.is_news_blackout_active', AsyncMock(return_value=(False, '', 0)))
    snapshot = server.MarketSnapshot(bot_id='flowrsi-test', symbol='EURUSD', timeframe='Minute15',
                                     bid=1.1, ask=1.1001, candidate_action='BUY')
    assert asyncio.run(server.trade_decision(snapshot)).reason == 'model response'
    model.assert_awaited_once()


def test_off_keeps_news_shield(pm, monkeypatch):
    conn = pm._get_conn()
    ai_gates.save(conn, ['flowrsi-test'], False)
    conn.commit()
    conn.close()
    model = AsyncMock(side_effect=AssertionError('must not call model'))
    monkeypatch.setattr(server.llm_client, 'chat', model)
    monkeypatch.setattr(server, 'get_tms_cross_lock', lambda snapshot: ('NEUTRAL', 0, 'test'))
    monkeypatch.setattr('app.news_service.is_news_blackout_active', AsyncMock(return_value=(True, 'CPI', 5)))
    snapshot = server.MarketSnapshot(bot_id='flowrsi-test', symbol='EURUSD', timeframe='Minute15',
                                     bid=1.1, ask=1.1001, candidate_action='BUY')
    decision = asyncio.run(server.trade_decision(snapshot))
    assert decision.action == 'HOLD'
    assert 'News Blackout Shield' in decision.reason
    model.assert_not_called()
