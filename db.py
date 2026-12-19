"""
db.py — PostgreSQL persistence layer (replaces trades.json + state.json)

Tables:
  trades    — every trade entry and outcome (was trades.json)
  bot_state — daily/weekly PNL, balance, counters (was state.json)
  signals   — every incoming webhook signal (pipeline tracing)
"""

import os
import json
import psycopg2
import psycopg2.extras
from datetime import datetime, timedelta, timezone
import pytz

DATABASE_URL = os.getenv("DATABASE_URL")
CT = pytz.timezone("America/Chicago")


def get_conn():
    if not DATABASE_URL:
        raise RuntimeError("DATABASE_URL environment variable not set")
    return psycopg2.connect(DATABASE_URL, sslmode="require")


# ── Schema ─────────────────────────────────────────────────

def init_db():
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("""
        CREATE TABLE IF NOT EXISTS trades (
            id              SERIAL PRIMARY KEY,
            time            TEXT,
            date            TEXT,
            instrument      TEXT NOT NULL,
            direction       TEXT NOT NULL,
            timeframe       TEXT,
            price           REAL,
            sl              REAL,
            tp1             REAL,
            tp2             REAL,
            bos_level       REAL,
            range_high      REAL,
            range_low       REAL,
            lot_size        REAL,
            setup           TEXT,
            result          TEXT DEFAULT 'OPEN',
            pnl             REAL DEFAULT 0,
            oanda_trade_id  TEXT,
            created_at      TIMESTAMP DEFAULT NOW()
        );

        CREATE TABLE IF NOT EXISTS bot_state (
            id              INTEGER PRIMARY KEY DEFAULT 1,
            account_balance REAL    DEFAULT 100000,
            daily_pnl       REAL    DEFAULT 0,
            weekly_pnl      REAL    DEFAULT 0,
            daily_signals   INTEGER DEFAULT 0,
            daily_wins      INTEGER DEFAULT 0,
            daily_losses    INTEGER DEFAULT 0,
            total_wins      INTEGER DEFAULT 0,
            total_losses    INTEGER DEFAULT 0,
            weekly_sl_hits  INTEGER DEFAULT 0,
            sl_hits_today   TEXT    DEFAULT '{}',
            last_signal     TEXT    DEFAULT 'null',
            state_date      TEXT,
            state_week      TEXT,
            updated_at      TIMESTAMP DEFAULT NOW()
        );

        CREATE TABLE IF NOT EXISTS signals (
            id          SERIAL PRIMARY KEY,
            ts          TEXT NOT NULL,
            symbol      TEXT NOT NULL,
            direction   TEXT NOT NULL,
            setup       TEXT,
            timeframe   TEXT,
            range_high  REAL,
            range_low   REAL,
            entry_price REAL,
            stop_loss   REAL,
            tp1         REAL,
            tp2         REAL,
            rr_to_tp1   REAL,
            bos_level   REAL,
            created_at  TIMESTAMP DEFAULT NOW()
        );

        CREATE TABLE IF NOT EXISTS cot_cache (
            id          INTEGER PRIMARY KEY DEFAULT 1,
            payload     TEXT NOT NULL DEFAULT '{"updated": "", "instruments": []}',
            updated_at  TIMESTAMP DEFAULT NOW()
        );

        CREATE TABLE IF NOT EXISTS earnings_cache (
            id          INTEGER PRIMARY KEY DEFAULT 1,
            payload     TEXT NOT NULL DEFAULT '{"updated": "", "earnings": []}',
            updated_at  TIMESTAMP DEFAULT NOW()
        );
    """)
    # v7 range_rev SL lock levels, passed through /latest-signal to the FTMO EA
    # (added 2026-10-08 -- the EA read them but the server never stored them).
    cur.execute("ALTER TABLE signals ADD COLUMN IF NOT EXISTS sl_lock_trigger REAL")
    cur.execute("ALTER TABLE signals ADD COLUMN IF NOT EXISTS sl_lock_to REAL")
    # Ensure bot_state always has exactly one row
    cur.execute("INSERT INTO bot_state (id) VALUES (1) ON CONFLICT (id) DO NOTHING")
    cur.execute("INSERT INTO cot_cache (id) VALUES (1) ON CONFLICT (id) DO NOTHING")
    cur.execute("INSERT INTO earnings_cache (id) VALUES (1) ON CONFLICT (id) DO NOTHING")
    _migrate_20261219_rev_losses(cur)
    conn.commit()
    cur.close()
    conn.close()
    print("[db] Database initialized", flush=True)


def _migrate_20261219_rev_losses(cur):
    """One-time ledger correction (2026-12-19), in init_db's transaction.

    Range-reversal stop-outs were booked at the last closed Pine leg (10% of the
    position) instead of the full loss. Values below are OANDA's realizedPL.
    Rows 350 and 352 are both duplicates of row 349 (OANDA trade 461), which was
    left OPEN and blocked every later NZDUSD signal.
    """
    cur.execute("CREATE TABLE IF NOT EXISTS migrations (name TEXT PRIMARY KEY, applied_at TIMESTAMP DEFAULT NOW())")
    cur.execute("INSERT INTO migrations (name) VALUES ('20261219_rev_losses') ON CONFLICT DO NOTHING")
    if cur.rowcount == 0:
        return
    # id: (instrument, old result, old pnl, new result, new pnl, OANDA trade id)
    fixes = {
        349: ("NZDUSD", "OPEN",   0.0,    "SL",        -568.7990, "461"),
        350: ("NZDUSD", "SL",   -51.0612, "DUPLICATE",    0.0,    "461"),
        352: ("NZDUSD", "SL",   -49.9352, "DUPLICATE",    0.0,    "461"),
        353: ("EURUSD", "SL",   -49.9738, "SL",        -612.3222, "481"),
        355: ("EURUSD", "SL",   -49.9218, "SL",        -564.9621, "492"),
        361: ("EURUSD", "SL",  -500.8316, "SL",        -571.9306, "499"),
    }
    cur.execute("SELECT id, instrument, result, pnl FROM trades WHERE id = ANY(%s)", (list(fixes),))
    rows = {r[0]: r for r in cur.fetchall()}
    for tid, (inst, old_res, old_pnl, _, _, _) in fixes.items():
        r = rows.get(tid)
        if not r or r[1] != inst or r[2] != old_res or abs((r[3] or 0) - old_pnl) > 0.01:
            print(f"[db] Migration 20261219 skipped: row {tid} is {r}, not as expected", flush=True)
            return
    for tid, (_, _, _, new_res, new_pnl, oid) in fixes.items():
        cur.execute("UPDATE trades SET result = %s, pnl = %s, oanda_trade_id = %s WHERE id = %s",
                    (new_res, new_pnl, oid, tid))
    delta = sum(f[4] - f[2] for f in fixes.values())
    # The NZDUSD loss was counted twice (350 and 352); it is one loss.
    cur.execute("UPDATE bot_state SET account_balance = account_balance + %s, total_losses = total_losses - 1 WHERE id = 1", (delta,))
    print(f"[db] Migration 20261219 applied: balance {delta:+.2f}, total_losses -1", flush=True)


# ── Trade CRUD ─────────────────────────────────────────────

def append_trade(trade: dict):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("""
        INSERT INTO trades (
            time, date, instrument, direction, timeframe,
            price, sl, tp1, tp2, bos_level, range_high, range_low,
            lot_size, setup, result, pnl, oanda_trade_id
        ) VALUES (
            %(time)s, %(date)s, %(instrument)s, %(direction)s, %(timeframe)s,
            %(price)s, %(sl)s, %(tp1)s, %(tp2)s, %(bos_level)s, %(range_high)s, %(range_low)s,
            %(lot_size)s, %(setup)s, %(result)s, %(pnl)s, %(oanda_trade_id)s
        )
    """, {
        "time":           trade.get("time"),
        "date":           trade.get("date"),
        "instrument":     trade.get("instrument"),
        "direction":      trade.get("direction"),
        "timeframe":      trade.get("timeframe"),
        "price":          trade.get("price"),
        "sl":             trade.get("sl"),
        "tp1":            trade.get("tp1"),
        "tp2":            trade.get("tp2"),
        "bos_level":      trade.get("bos_level"),
        "range_high":     trade.get("range_high"),
        "range_low":      trade.get("range_low"),
        "lot_size":       trade.get("lot_size"),
        "setup":          trade.get("setup"),
        "result":         trade.get("result", "OPEN"),
        "pnl":            trade.get("pnl", 0),
        "oanda_trade_id": trade.get("oanda_trade_id"),
    })
    conn.commit()
    cur.close()
    conn.close()


def update_trade(instrument: str, direction: str, result: str, pnl: float):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("""
        UPDATE trades SET result = %s, pnl = %s
        WHERE id = (
            SELECT id FROM trades
            WHERE UPPER(instrument) = UPPER(%s)
              AND UPPER(direction)  = UPPER(%s)
              AND result IN ('OPEN', 'UNKNOWN')
            ORDER BY id DESC LIMIT 1
        )
    """, (result, pnl or 0, instrument, direction))
    conn.commit()
    cur.close()
    conn.close()


def force_resolve_trade(trade_id: int, result: str = "FAILED", pnl: float = 0) -> bool:
    """
    Manually resolve a single trade by ID to a terminal, non-blocking result.
    For clearing a trade stuck at OPEN with no oanda_trade_id (e.g. a hard
    order-placement failure logged before the 2026-07-20 fix) -- there is no
    automatic cleanup for forex OPEN trades (close_stale_non_forex_opens /
    delete_stale_non_forex_opens are both scoped to non-forex only).
    Returns True if a row was updated, False if no matching row existed.
    """
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("""
        UPDATE trades SET result = %s, pnl = %s
        WHERE id = %s
    """, (result, pnl or 0, trade_id))
    updated = cur.rowcount > 0
    conn.commit()
    cur.close()
    conn.close()
    return updated


def get_oanda_trade_id(instrument: str, direction: str):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("""
        SELECT oanda_trade_id FROM trades
        WHERE UPPER(instrument) = UPPER(%s)
          AND UPPER(direction)  = UPPER(%s)
          AND result = 'OPEN'
        ORDER BY id DESC LIMIT 1
    """, (instrument, direction))
    row = cur.fetchone()
    cur.close()
    conn.close()
    return row[0] if row else None


def get_open_row(instrument: str, direction: str):
    """Newest OPEN/UNKNOWN row for this instrument and direction, or None."""
    conn = get_conn()
    cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
    cur.execute("""
        SELECT * FROM trades
        WHERE UPPER(instrument) = UPPER(%s) AND UPPER(direction) = UPPER(%s)
          AND result IN ('OPEN', 'UNKNOWN')
        ORDER BY id DESC LIMIT 1
    """, (instrument, direction))
    row = cur.fetchone()
    cur.close()
    conn.close()
    return dict(row) if row else None


def known_oanda_ids() -> set:
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("SELECT DISTINCT oanda_trade_id FROM trades WHERE oanda_trade_id IS NOT NULL")
    ids = {r[0] for r in cur.fetchall()}
    cur.close()
    conn.close()
    return ids


def set_oanda_trade_id(trade_id: int, oanda_trade_id: str):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("UPDATE trades SET oanda_trade_id = %s WHERE id = %s", (oanda_trade_id, trade_id))
    conn.commit()
    cur.close()
    conn.close()


def resolve_if_open(trade_id: int, result: str, pnl: float) -> bool:
    """Resolve one row only if it is still OPEN. False if a webhook got there first."""
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("UPDATE trades SET result = %s, pnl = %s WHERE id = %s AND result = 'OPEN'",
                (result, pnl or 0, trade_id))
    updated = cur.rowcount > 0
    conn.commit()
    cur.close()
    conn.close()
    return updated


def has_open_trade(instrument: str, direction: str = None, include_unknown: bool = False) -> bool:
    states = ('OPEN', 'UNKNOWN') if include_unknown else ('OPEN',)
    conn = get_conn()
    cur = conn.cursor()
    if direction:
        cur.execute("""
            SELECT 1 FROM trades
            WHERE UPPER(instrument) = UPPER(%s)
              AND UPPER(direction)  = UPPER(%s)
              AND result = ANY(%s)
            LIMIT 1
        """, (instrument, direction, list(states)))
    else:
        cur.execute("""
            SELECT 1 FROM trades
            WHERE UPPER(instrument) = UPPER(%s)
              AND result = ANY(%s)
            LIMIT 1
        """, (instrument, list(states)))
    row = cur.fetchone()
    cur.close()
    conn.close()
    return row is not None


def load_trades() -> list:
    conn = get_conn()
    cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
    cur.execute("SELECT * FROM trades ORDER BY id")
    rows = [dict(r) for r in cur.fetchall()]
    cur.close()
    conn.close()
    return rows


def load_recent_trades(limit: int = 10) -> list:
    conn = get_conn()
    cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
    cur.execute("""
        SELECT * FROM trades
        WHERE result != 'OPEN'
        ORDER BY id DESC LIMIT %s
    """, (limit,))
    rows = [dict(r) for r in cur.fetchall()]
    cur.close()
    conn.close()
    return rows


def open_trade_count() -> int:
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("SELECT COUNT(*) FROM trades WHERE result = 'OPEN'")
    count = cur.fetchone()[0]
    cur.close()
    conn.close()
    return count


def close_stale_non_forex_opens(forex_instruments: set, min_age_hours: int = 4):
    """
    Mark non-forex OPEN trades as UNKNOWN only if they are older than min_age_hours.
    Fresh trades (entered recently) are left OPEN so lifecycle webhooks can still resolve them.
    """
    conn = get_conn()
    cur = conn.cursor()
    threshold = datetime.now(timezone.utc) - timedelta(hours=min_age_hours)
    cur.execute("""
        UPDATE trades SET result = 'UNKNOWN', pnl = 0
        WHERE result = 'OPEN'
          AND (oanda_trade_id IS NULL OR oanda_trade_id = '')
          AND UPPER(instrument) != ALL(%s)
          AND created_at < %s
    """, (list(forex_instruments), threshold))
    affected = cur.rowcount
    conn.commit()
    cur.close()
    conn.close()
    if affected:
        print(f"[db] Closed {affected} stale non-forex OPEN trade(s) → UNKNOWN", flush=True)
    return affected


def delete_stale_non_forex_opens(forex_instruments: set, min_age_hours: int = 120) -> int:
    """
    Delete non-forex OPEN or UNKNOWN trades older than min_age_hours.
    Runs on a schedule so stale log-only positions don't linger on the dashboard.
    """
    conn = get_conn()
    cur = conn.cursor()
    threshold = datetime.now(timezone.utc) - timedelta(hours=min_age_hours)
    cur.execute("""
        DELETE FROM trades
        WHERE result IN ('OPEN', 'UNKNOWN')
          AND (oanda_trade_id IS NULL OR oanda_trade_id = '')
          AND UPPER(instrument) != ALL(%s)
          AND created_at < %s
    """, (list(forex_instruments), threshold))
    deleted = cur.rowcount
    conn.commit()
    cur.close()
    conn.close()
    if deleted:
        print(f"[db] Deleted {deleted} stale non-forex OPEN/UNKNOWN trade(s)", flush=True)
    return deleted


def clear_trades():
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("DELETE FROM trades")
    conn.commit()
    cur.close()
    conn.close()


# ── State CRUD ─────────────────────────────────────────────

def load_state() -> dict:
    conn = get_conn()
    cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
    cur.execute("SELECT * FROM bot_state WHERE id = 1")
    row = cur.fetchone()
    cur.close()
    conn.close()
    if not row:
        return {}
    d = dict(row)
    d["sl_hits_today"] = json.loads(d.get("sl_hits_today") or "{}")
    d["last_signal"]   = json.loads(d.get("last_signal")   or "null")
    d["_date"] = d.pop("state_date", None)
    d["_week"] = d.pop("state_week", None)
    return d


def save_state(state: dict):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("""
        UPDATE bot_state SET
            account_balance = %s,
            daily_pnl       = %s,
            weekly_pnl      = %s,
            daily_signals   = %s,
            daily_wins      = %s,
            daily_losses    = %s,
            total_wins      = %s,
            total_losses    = %s,
            weekly_sl_hits  = %s,
            sl_hits_today   = %s,
            last_signal     = %s,
            state_date      = %s,
            state_week      = %s,
            updated_at      = NOW()
        WHERE id = 1
    """, (
        state.get("account_balance", 100000),
        state.get("daily_pnl",       0),
        state.get("weekly_pnl",      0),
        state.get("daily_signals",   0),
        state.get("daily_wins",      0),
        state.get("daily_losses",    0),
        state.get("total_wins",      0),
        state.get("total_losses",    0),
        state.get("weekly_sl_hits",  0),
        json.dumps(state.get("sl_hits_today", {})),
        json.dumps(state.get("last_signal")),
        state.get("_date"),
        state.get("_week"),
    ))
    conn.commit()
    cur.close()
    conn.close()


# ── Signal logging ─────────────────────────────────────────

def log_signal(data: dict):
    try:
        conn = get_conn()
        cur = conn.cursor()
        cur.execute("""
            INSERT INTO signals (
                ts, symbol, direction, setup, timeframe,
                range_high, range_low, entry_price, stop_loss,
                tp1, tp2, rr_to_tp1, bos_level, sl_lock_trigger, sl_lock_to
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        """, (
            datetime.now(CT).strftime("%Y-%m-%d %H:%M:%S"),
            data.get("symbol", data.get("instrument", "")),
            data.get("direction", ""),
            data.get("setup", ""),
            data.get("timeframe", ""),
            data.get("range_high"),
            data.get("range_low"),
            data.get("entry_price", data.get("price")),
            data.get("stop_loss",   data.get("sl")),
            data.get("tp1"),
            data.get("tp2"),
            data.get("rr_to_tp1"),
            data.get("bos_level"),
            data.get("sl_lock_trigger"),
            data.get("sl_lock_to"),
        ))
        conn.commit()
        cur.close()
        conn.close()
    except Exception as e:
        print(f"[db] log_signal failed: {e}", flush=True)


def get_latest_signals(instruments: list, max_age_hours: int = 6) -> dict:
    """
    Latest signal per instrument, for the MT5 EA to poll. Signals older than
    max_age_hours are excluded — a setup that's gone stale (EA was offline,
    price has moved on) should never be blindly executed on a live account.
    """
    result = {i.upper(): None for i in instruments}
    conn = get_conn()
    cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
    threshold = datetime.now(timezone.utc) - timedelta(hours=max_age_hours)
    cur.execute("""
        SELECT DISTINCT ON (UPPER(symbol)) id, ts, symbol, direction, setup, timeframe,
               entry_price, stop_loss, tp1, tp2, rr_to_tp1, bos_level,
               sl_lock_trigger, sl_lock_to
        FROM signals
        WHERE UPPER(symbol) = ANY(%s) AND created_at >= %s
        ORDER BY UPPER(symbol), id DESC
    """, (list(instruments), threshold))
    for row in cur.fetchall():
        result[row["symbol"].upper()] = {
            "signal_id":   row["id"],
            "symbol":      row["symbol"].upper(),
            "direction":   row["direction"],
            "setup":       row["setup"],
            "timeframe":   row["timeframe"],
            "entry_price": row["entry_price"],
            "stop_loss":   row["stop_loss"],
            "tp1":         row["tp1"],
            "tp2":         row["tp2"],
            "rr_to_tp1":   row["rr_to_tp1"],
            "bos_level":   row["bos_level"],
            "sl_lock_trigger": row["sl_lock_trigger"],
            "sl_lock_to":  row["sl_lock_to"],
            "timestamp":   row["ts"],
        }
    cur.close()
    conn.close()
    return result


# ── COT cache ──────────────────────────────────────────────
# Single-row cache of the /cot dashboard payload. Written by cot_fetch.py
# (run externally, weekly) via POST /admin/cot-update -- Railway's own
# outbound IP is blocked by CFTC's API, so the server never fetches this
# itself. See cot_fetch.py's docstring for the full story.

def get_cot_cache() -> dict:
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("SELECT payload FROM cot_cache WHERE id = 1")
    row = cur.fetchone()
    cur.close()
    conn.close()
    return json.loads(row[0]) if row else {"updated": "", "instruments": []}


def save_cot_cache(payload: dict):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute(
        "UPDATE cot_cache SET payload = %s, updated_at = NOW() WHERE id = 1",
        (json.dumps(payload),),
    )
    conn.commit()
    cur.close()
    conn.close()


# ── Earnings cache ─────────────────────────────────────────
# Fetched live from Railway (neither Alpha Vantage nor Wikipedia have shown
# any datacenter-IP blocking, unlike CFTC above) -- see earnings_fetch.py.

def get_earnings_cache() -> dict:
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("SELECT payload FROM earnings_cache WHERE id = 1")
    row = cur.fetchone()
    cur.close()
    conn.close()
    return json.loads(row[0]) if row else {"updated": "", "earnings": []}


def save_earnings_cache(payload: dict):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute(
        "UPDATE earnings_cache SET payload = %s, updated_at = NOW() WHERE id = 1",
        (json.dumps(payload),),
    )
    conn.commit()
    cur.close()
    conn.close()
