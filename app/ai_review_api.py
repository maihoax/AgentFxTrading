"""Review queue and manual approval endpoints; all blocking work runs in the threadpool."""
from typing import Optional
from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from app import ai_review as service, ai_review_store as store
from app.backtest_command import parse_run_command, SourceError
from app.backtest_params import MetadataError, DockerUnavailable, OverrideError
from app.db import INTEGRITY_ERRORS
from app.portfolio import get_portfolio_manager

router = APIRouter(prefix='/api/ai-reviews', tags=['AI reviews'])


class ScheduleRequest(BaseModel):
    bot_name: str = Field(min_length=1, max_length=200)
    enabled: bool = False
    interval_hours: int = Field(default=24, ge=1, le=168)
    lookback_hours: int = Field(default=168, ge=1, le=720)


class RunRequest(BaseModel):
    bot_name: str = Field(min_length=1, max_length=200)
    lookback_hours: int = Field(default=168, ge=1, le=720)


class ApprovalRequest(BaseModel):
    confirm: bool = False


def bot_or_error(name):
    cfg = get_portfolio_manager().get_cbot_config(name)
    if cfg is None:
        raise HTTPException(404, 'Bot not found')
    try:
        parse_run_command(name, cfg['run_command'])
    except SourceError:
        raise HTTPException(422, 'Bot command is not supported for parameter reviews')
    return cfg


@router.get('')
def list_reviews(bot_name: Optional[str] = Query(default=None, max_length=200)):
    bots = []
    for cfg in get_portfolio_manager().get_cbot_configs():
        try:
            source = parse_run_command(cfg['name'], cfg['run_command'])
            bots.append({'name': cfg['name'], 'symbol': source.symbol, 'period': source.period})
        except SourceError:
            continue
    with store.connect() as conn:
        schedules = [dict(r) for r in conn.execute('SELECT * FROM ai_review_schedules ORDER BY bot_name').fetchall()]
        selected = bot_name or (bots[0]['name'] if bots else '')
        reviews = [store.public(store.decode(r)) for r in conn.execute("""SELECT * FROM ai_reviews WHERE bot_name = ?
            ORDER BY CASE WHEN status IN ('queued','running','pending','applying','apply_failed') THEN 0 ELSE 1 END,
            created_at DESC LIMIT 50""", (selected,)).fetchall()]
    return {'bots': bots, 'schedules': schedules, 'reviews': reviews}


@router.put('/schedule')
def save_schedule(req: ScheduleRequest):
    bot_or_error(req.bot_name)
    with store.connect() as conn:
        store.save_schedule(conn, req.bot_name, req.enabled, req.interval_hours, req.lookback_hours)
    return {'success': True}


@router.post('/run', status_code=202)
def run_now(req: RunRequest):
    bot_or_error(req.bot_name)
    try:
        with store.connect() as conn:
            review_id = store.enqueue(conn, req.bot_name, req.lookback_hours)
    except INTEGRITY_ERRORS:
        raise HTTPException(409, 'This bot already has a queued review or a proposal awaiting your decision')
    return {'id': review_id, 'status': 'queued'}


@router.post('/{review_id}/approve')
def approve(review_id: str, req: ApprovalRequest):
    if not req.confirm:
        raise HTTPException(422, 'Explicit manual approval is required')
    try:
        return service.approve(review_id)
    except (service.ReviewError, SourceError, OverrideError) as exc:
        raise HTTPException(409, str(exc))
    except (MetadataError, DockerUnavailable, OSError):
        raise HTTPException(503, 'Cannot verify the installed bot build; approval was not applied')


@router.post('/{review_id}/reject')
def reject(review_id: str):
    with store.connect() as conn:
        row = store.get(conn, review_id)
        if not row or row['status'] not in ('pending', 'apply_failed'):
            raise HTTPException(409, 'This proposal is not awaiting a decision')
        status = 'dismissed' if row['status'] == 'apply_failed' else 'rejected'
        if not conn.execute('UPDATE ai_reviews SET status = ? WHERE id = ? AND status = ?', (status, review_id, row['status'])).rowcount:
            raise HTTPException(409, 'Proposal is already being processed')
    return {'status': status}
