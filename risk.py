import db
from config import (
    PAPER_ACCOUNT_SIZE,
)


def _is_today(date_str: str) -> bool:
    try:
        import pytz
        from datetime import datetime
        ct = pytz.timezone("America/Chicago")
        today = datetime.now(ct).strftime("%Y-%m-%d")
        return date_str == today
    except Exception:
        return False


def _get_week_start() -> str:
    try:
        import pytz
        from datetime import datetime, timedelta
        ct = pytz.timezone("America/Chicago")
        now = datetime.now(ct)
        monday = now - timedelta(days=now.weekday())
        return monday.strftime("%Y-%m-%d")
    except Exception:
        return ""


def _load_state() -> dict:
    try:
        return db.load_state()
    except Exception as e:
        print(f"[state] DB load failed, using defaults: {e}", flush=True)
        return {}


def _save_state():
    try:
        import pytz
        from datetime import datetime
        ct = pytz.timezone("America/Chicago")
        paper_state["_date"] = datetime.now(ct).strftime("%Y-%m-%d")
        paper_state["_week"] = _get_week_start()
        db.save_state(paper_state)
    except Exception as e:
        print(f"[state] WARNING: could not save state: {e}", flush=True)


_saved       = _load_state()
_paper_date  = _saved.get("_date", "")
_paper_week  = _saved.get("_week", "")
_paper_fresh = not _paper_date or not _is_today(_paper_date)
_week_fresh  = not _paper_week or _paper_week != _get_week_start()

paper_state = {
    "account_balance": _saved.get("account_balance", PAPER_ACCOUNT_SIZE),
    # daily — reset each midnight CT
    "daily_pnl":       0.0 if _paper_fresh else _saved.get("daily_pnl",     0.0),
    "daily_signals":   0   if _paper_fresh else _saved.get("daily_signals",  0),
    "daily_wins":      0   if _paper_fresh else _saved.get("daily_wins",     0),
    "daily_losses":    0   if _paper_fresh else _saved.get("daily_losses",   0),
    "sl_hits_today":   {}  if _paper_fresh else _saved.get("sl_hits_today",  {}),
    # weekly — reset each Monday midnight CT
    "weekly_pnl":      0.0 if _week_fresh  else _saved.get("weekly_pnl",    0.0),
    "weekly_sl_hits":  0   if _week_fresh  else _saved.get("weekly_sl_hits", 0),
    # all-time — never reset
    "total_wins":      _saved.get("total_wins",   0),
    "total_losses":    _saved.get("total_losses", 0),
    "last_signal":     _saved.get("last_signal",  None),
}

_save_state()


# ── State mutation ─────────────────────────────────────────

def record_sl_hit(instrument: str):
    hits = paper_state.setdefault("sl_hits_today", {})
    hits[instrument.upper()] = hits.get(instrument.upper(), 0) + 1
    paper_state["weekly_sl_hits"] = paper_state.get("weekly_sl_hits", 0) + 1
    _save_state()


def get_sl_hits(instrument: str) -> int:
    return paper_state.get("sl_hits_today", {}).get(instrument.upper(), 0)


def record_paper_signal(payload: dict):
    from datetime import datetime
    import pytz
    ct = pytz.timezone("America/Chicago")
    paper_state["daily_signals"] += 1
    paper_state["last_signal"] = {
        "time":       datetime.now(ct).strftime("%H:%M"),
        "instrument": payload.get("symbol", payload.get("instrument", "")),
        "direction":  payload.get("direction", ""),
        "setup":      payload.get("setup", ""),
        "price":      payload.get("entry_price", payload.get("price")),
        "sl":         payload.get("stop_loss", payload.get("sl")),
        "tp1":        payload.get("tp1"),
        "tp2":        payload.get("tp2"),
        "lot_size":   payload.get("lot_size"),
        "rr":         payload.get("rr_to_tp1"),
        "bos_level":  payload.get("bos_level"),
    }
    _save_state()


def record_paper_trade(trade: dict):
    _save_state()


def update_paper_outcome(won: bool, pnl: float = None):
    if pnl is not None:
        paper_state["daily_pnl"]       += pnl
        paper_state["weekly_pnl"]      += pnl
        paper_state["account_balance"] += pnl
    if won:
        paper_state["daily_wins"]   += 1
        paper_state["total_wins"]   += 1
    else:
        paper_state["daily_losses"] += 1
        paper_state["total_losses"] += 1
    _save_state()


def reset_paper_daily():
    paper_state["daily_pnl"]     = 0.0
    paper_state["daily_signals"] = 0
    paper_state["daily_wins"]    = 0
    paper_state["daily_losses"]  = 0
    paper_state["sl_hits_today"] = {}
    paper_state["last_signal"]   = None
    _save_state()


def reset_paper_weekly():
    paper_state["weekly_pnl"]     = 0.0
    paper_state["weekly_sl_hits"] = 0
    _save_state()


def reset_paper_full():
    paper_state["account_balance"] = PAPER_ACCOUNT_SIZE
    paper_state["daily_pnl"]       = 0.0
    paper_state["daily_signals"]   = 0
    paper_state["daily_wins"]      = 0
    paper_state["daily_losses"]    = 0
    paper_state["sl_hits_today"]   = {}
    paper_state["weekly_pnl"]      = 0.0
    paper_state["weekly_sl_hits"]  = 0
    paper_state["total_wins"]      = 0
    paper_state["total_losses"]    = 0
    paper_state["last_signal"]     = None
    _save_state()
    try:
        db.clear_trades()
    except Exception as e:
        print(f"[state] WARNING: could not clear trades table: {e}", flush=True)
