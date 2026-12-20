"""Persistent review queue, schedules and manual approval audit trail."""
import json
import time
import uuid
from contextlib import contextmanager

from app.portfolio import get_portfolio_manager

ACTIVE = ('queued', 'running', 'pending', 'applying', 'apply_failed')
PRIVATE = {'baseline_command', 'applied_command'}


@contextmanager
def connect():
    conn = get_portfolio_manager()._get_conn()
    try:
        yield conn
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_schema(conn):
    conn.execute('''CREATE TABLE IF NOT EXISTS ai_review_schedules (
        bot_name TEXT PRIMARY KEY, enabled INTEGER NOT NULL DEFAULT 0,
        interval_hours INTEGER NOT NULL, lookback_hours INTEGER NOT NULL,
        next_run DOUBLE PRECISION NOT NULL, updated_at DOUBLE PRECISION NOT NULL
    )''')
    conn.execute('''CREATE TABLE IF NOT EXISTS ai_reviews (
        id TEXT PRIMARY KEY, bot_name TEXT NOT NULL, status TEXT NOT NULL,
        lookback_hours INTEGER NOT NULL, created_at DOUBLE PRECISION NOT NULL,
        finished_at DOUBLE PRECISION, approved_at DOUBLE PRECISION,
        baseline_command TEXT, applied_command TEXT, algo_sha TEXT,
        restart_required INTEGER NOT NULL DEFAULT 0,
        changes TEXT NOT NULL DEFAULT '{}', evidence TEXT NOT NULL DEFAULT '{}',
        summary TEXT NOT NULL DEFAULT '', error TEXT NOT NULL DEFAULT ''
    )''')
    conn.execute("""CREATE UNIQUE INDEX IF NOT EXISTS ai_review_one_active_bot
        ON ai_reviews(bot_name) WHERE status IN ('queued','running','pending','applying','apply_failed')""")


def decode(row):
    if row is None:
        return None
    item = dict(row)
    for key in ('changes', 'evidence'):
        item[key] = json.loads(item[key])
    return item


def get(conn, review_id):
    return decode(conn.execute('SELECT * FROM ai_reviews WHERE id = ?', (review_id,)).fetchone())


def public(item):
    return {k: v for k, v in item.items() if k not in PRIVATE}


def enqueue(conn, bot_name, lookback_hours, now=None):
    review_id = uuid.uuid4().hex
    conn.execute('''INSERT INTO ai_reviews (id, bot_name, status, lookback_hours, created_at)
        VALUES (?, ?, 'queued', ?, ?)''', (review_id, bot_name, lookback_hours, time.time() if now is None else now))
    return review_id


def save_schedule(conn, bot_name, enabled, interval_hours, lookback_hours, now=None):
    now = time.time() if now is None else now
    conn.execute('''INSERT INTO ai_review_schedules
        (bot_name, enabled, interval_hours, lookback_hours, next_run, updated_at) VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT(bot_name) DO UPDATE SET enabled = excluded.enabled,
        interval_hours = excluded.interval_hours, lookback_hours = excluded.lookback_hours,
        next_run = excluded.next_run, updated_at = excluded.updated_at''',
        (bot_name, int(enabled), interval_hours, lookback_hours, now + interval_hours * 3600, now))


def queue_due(now=None):
    now = time.time() if now is None else now
    with connect() as conn:
        due = conn.execute('SELECT * FROM ai_review_schedules WHERE enabled = 1 AND next_run <= ?', (now,)).fetchall()
        for schedule in due:
            name = schedule['bot_name']
            # CAS makes an overdue schedule enqueue only once, including after a restart.
            changed = conn.execute('''UPDATE ai_review_schedules SET next_run = ?
                WHERE bot_name = ? AND enabled = 1 AND next_run = ?''',
                (now + schedule['interval_hours'] * 3600, name, schedule['next_run'])).rowcount
            if not changed:
                continue
            exists = conn.execute("SELECT id FROM ai_reviews WHERE bot_name = ? AND status IN ('queued','running','pending','applying','apply_failed')", (name,)).fetchone()
            cfg = conn.execute('SELECT name FROM cbot_configs WHERE name = ?', (name,)).fetchone()
            if cfg and not exists:
                enqueue(conn, name, schedule['lookback_hours'], now)


def recover():
    # Never replay an approval or a provider request automatically after a process crash.
    with connect() as conn:
        conn.execute("UPDATE ai_reviews SET status = 'failed', error = 'Review interrupted by service restart' WHERE status = 'running'")
        conn.execute("UPDATE ai_reviews SET status = 'apply_failed', error = 'Apply interrupted; inspect and retry manually' WHERE status = 'applying'")
