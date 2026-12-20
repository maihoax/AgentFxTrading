"""Operator overrides for the Hub's LLM gate; technical and risk guards still apply."""

import re


def init_schema(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS ai_gate_controls (
        bot_id TEXT PRIMARY KEY,
        enabled INTEGER NOT NULL DEFAULT 1,
        updated_at TEXT DEFAULT CURRENT_TIMESTAMP
    )""")


def enabled(conn, bot_id):
    row = conn.execute("SELECT enabled FROM ai_gate_controls WHERE bot_id = ?", (bot_id,)).fetchone()
    return row is None or bool(row[0])


def save(conn, bot_ids, value):
    for bot_id in set(bot_ids):
        conn.execute("""INSERT INTO ai_gate_controls (bot_id, enabled) VALUES (?, ?)
            ON CONFLICT(bot_id) DO UPDATE SET enabled = excluded.enabled,
            updated_at = CURRENT_TIMESTAMP""", (bot_id, int(value)))


def supports_hub(cfg):
    command = cfg.get("run_command") or ""
    if not any(algo.lower() in command.lower() for algo in
               ("AiAgentBot.algo", "FlowRsiBot.algo", "AsianRangeJudasSweepBot.algo")):
        return False
    # Direct provider calls never pass through /trade, and standalone mode has no Hub gate.
    return not re.search(r'--(?:UseDirectAiApi\s*[= ]\s*["\']?true|UseAiGateMode\s*[= ]\s*["\']?false)',
                         command, re.IGNORECASE)


def technical_decision(snapshot, flowrsi, judas):
    """Use only an explicit technical direction; never invent a signal or scale in."""
    has_open = snapshot.position is not None or bool(snapshot.active_positions)
    action = "HOLD"
    if not has_open:
        if flowrsi:
            action = snapshot.candidate_action
        elif judas:
            action = snapshot.strategy.bias_direction if snapshot.strategy else None
        elif snapshot.tms and snapshot.orb:
            action = {"BULLISH": "BUY", "BEARISH": "SELL"}.get(snapshot.tms.bias.upper())
    if action not in ("BUY", "SELL"):
        action = "HOLD"
    # Existing cBot builds require confidence >= their configured threshold even in
    # this explicit opt-out. 100 is a wire compatibility value, not a model estimate.
    return {"action": action, "volume_lots": 0.0, "sl_pips": 0.0, "tp_pips": 0.0,
            "confidence": 100.0, "reason": "[AI Gate OFF] Operator selected technical mode; local position management remains active.",
            "ai_gate_enabled": False}
