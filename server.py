import db
db.init_db()  # must run before risk import triggers module-level state load

from flask import Flask, request, jsonify, send_file, Response
from datetime import datetime
import os
import json
import pytz

from config import PAPER_WEBHOOK_TOKEN, PAPER_ACCOUNT_SIZE, RISK_PER_TRADE, LONG_SETUPS, STRATEGY_START
from risk import (
    paper_state,
    record_paper_signal,
    update_paper_outcome,
    reset_paper_full,
)
from notifier import send_telegram
import scorecard

_MASCOT = "🩷👑🤖👑🩷"

_OANDA_MAP = {
    "NAS100USD": "US100",
    "US30USD":   "US30",
    "SPX500USD": "US500",
    "WTICOUSD":  "USOIL",
    "XAGUSD":    "XAGUSD",
    "XAUUSD":    "XAUUSD",
}

SIGNAL_TIMEFRAME = "60"  # entries are accepted from 1H charts only


def _normalize_instrument(raw: str) -> str:
    s = raw.upper().replace("1!", "").replace("!", "")
    if ":" in s:
        s = s.split(":")[-1]
    return _OANDA_MAP.get(s, s)


app = Flask(__name__)
CT = pytz.timezone("America/Chicago")


def ct_now():
    return datetime.now(CT)


# ── Paper Trading Webhook ──────────────────────────────────

@app.route("/webhook/paper", methods=["POST"])
def webhook_paper():
    data = request.get_json(force=True, silent=True) or {}

    if data.get("token") != PAPER_WEBHOOK_TOKEN:
        # Log what was actually sent (token masked) so a misconfigured TradingView
        # alert -- e.g. "Order fills" default text instead of the script's JSON --
        # is diagnosable from Railway logs. Added 2026-10-02: every webhook since
        # 9/28 was rejected here with no way to see why.
        body = request.get_data(as_text=True)[:300]
        if PAPER_WEBHOOK_TOKEN:
            body = body.replace(PAPER_WEBHOOK_TOKEN, "***")
        print(f"[webhook] 401 rejected — content-type={request.content_type!r} body={body!r}", flush=True)
        return jsonify({"error": "unauthorized"}), 401

    instrument = _normalize_instrument(data.get("symbol", data.get("instrument", "")))
    event = data.get("event", "").lower()
    if (data.get("setup") or "").lower() in LONG_SETUPS:
        return handle_long_setup(data, instrument, event)
    return reject_old_alert(data, instrument, event)


def reject_old_alert(data, instrument, event):
    """v7 was replaced on 2026-12-19: nothing from its alerts is recorded or traded."""
    setup = data.get("setup") or "?"
    print(f"[webhook] ignored old-strategy alert: {instrument} {setup} {event}", flush=True)
    if event == "entry_filled":
        send_telegram(f"{_MASCOT}\n🚫 <b>Old alert ignored</b>\n<code>{instrument}</code> [{setup}] is not part of the current strategy. "
                      "Delete this chart's old alert in TradingView.")
    return jsonify({"status": "ignored", "reason": "not part of the current strategy"}), 200


# ── Higher Low + Box Break (pine_script_2027.pine) ─────────
# Ledger only: no OANDA order. The FTMO EA takes the entry from /latest-signal and
# runs its own exits. P&L = Pine's "r" (R banked so far) x the dollars risked.

LONG_LABELS = {"hl_long": "HIGHER LOW", "box_long": "BOX BREAK"}


def handle_long_setup(data, instrument, event):
    setup = data["setup"].lower()
    head  = f"<b>{LONG_LABELS[setup]} — {instrument} LONG</b>"

    def blocked(reason):
        send_telegram(f"{_MASCOT}\n🚫 <b>Blocked</b> {head}\nReason: {reason}")
        return jsonify({"status": "blocked", "reason": reason}), 200

    if event == "entry_filled":
        if instrument not in LONG_SETUPS[setup]:
            return blocked(f"{setup} is not traded on {instrument}")
        if str(data.get("timeframe")) != SIGNAL_TIMEFRAME or data.get("direction", "").upper() != "LONG":
            return blocked("only 1H long signals are accepted")
        try:
            price, sl, lock, trig, tp1, tp2 = (float(data[k]) for k in
                ("entry_price", "stop_loss", "sl_lock_to", "sl_lock_trigger", "tp1", "tp2"))
        except (KeyError, TypeError, ValueError):
            return blocked("a price is missing from the alert")
        if not 0 < sl < price < lock < trig < tp1 < tp2:
            return blocked("stop and targets are not in order")
        if db.get_open_long_row(instrument, setup):
            return blocked("this setup already has an open trade here")

        risk_usd = round(paper_state["account_balance"] * RISK_PER_TRADE, 2)
        db.log_signal({**data, "symbol": instrument, "setup": setup})
        record_paper_signal(data)
        db.append_trade({
            "time": ct_now().strftime("%H:%M"), "date": ct_now().strftime("%Y-%m-%d %H:%M"),
            "instrument": instrument, "direction": "LONG", "timeframe": data.get("timeframe"),
            "price": price, "sl": sl, "tp1": tp1, "tp2": tp2,
            "range_high": data.get("range_high"), "range_low": data.get("range_low"),
            "lot_size": data.get("lot_size"), "setup": setup, "result": "OPEN", "pnl": 0,
            "risk_usd": risk_usd,
        })
        send_telegram(
            f"{_MASCOT}\n🟢 {head}\n"
            f"Entry: <code>{price:g}</code>\nStop: <code>{sl:g}</code>\n"
            f"Half off at 3R: <code>{tp1:g}</code>\nRest at 10R: <code>{tp2:g}</code>\n"
            f"Stop to +1R (<code>{lock:g}</code>) once <code>{trig:g}</code> trades\n"
            f"Risk: <code>${risk_usd:,.2f}</code>")
        return jsonify({"status": "approved", "risk_usd": risk_usd}), 200

    if event not in ("sl_moved", "tp1_hit", "sl_hit", "tp2_hit", "time_exit"):
        return blocked(f"unknown event {event!r}")

    row = db.get_open_long_row(instrument, setup)
    if not row:   # nothing open in the ledger: never invent a result
        print(f"[long] {event} for {instrument} {setup} with no open trade, ignored", flush=True)
        return jsonify({"status": "ignored", "reason": "no open trade"}), 200

    if event in ("sl_moved", "tp1_hit"):
        what = "3R reached: half closed, stop at +1R" if event == "tp1_hit" else "2R reached: stop moved to +1R"
        send_telegram(f"{_MASCOT}\n✅ {head}\n{what} (<code>{data.get('stop_loss')}</code>)")
        return jsonify({"status": "logged", "event": event}), 200

    try:
        r = float(data["r"])
    except (KeyError, TypeError, ValueError):
        return blocked(f"{event} without a result")
    pnl    = round(r * (row.get("risk_usd") or 0), 2)
    won    = pnl > 0
    result = {"sl_hit": "TP1" if won else "SL", "tp2_hit": "TP2",
              "time_exit": "TIME_TP" if won else "TIME_SL"}[event]
    if db.resolve_if_open(row["id"], result, pnl):
        update_paper_outcome(won=won, pnl=pnl)
        why = {"sl_hit": "Stopped in profit" if won else "Stopped out", "tp2_hit": "10R target hit",
               "time_exit": "60-day limit"}[event]
        send_telegram(f"{_MASCOT}\n{'🏆' if won else '❌'} {head}\n{why}: <code>{r:+.2f}R</code> (<code>${pnl:+,.2f}</code>)")
    return jsonify({"status": "logged", "event": event, "pnl": pnl}), 200


# ── State Endpoint ─────────────────────────────────────────

@app.route("/state", methods=["GET"])
def state():
    now = ct_now()
    wins   = paper_state.get("daily_wins",   0)
    losses = paper_state.get("daily_losses", 0)
    total  = wins + losses
    wr     = round((wins / total) * 100) if total > 0 else 0

    total_wins   = paper_state.get("total_wins",   0)
    total_losses = paper_state.get("total_losses", 0)
    total_trades = total_wins + total_losses
    total_wr     = round((total_wins / total_trades) * 100) if total_trades > 0 else 0

    paper_balance = paper_state.get("account_balance", 100000)
    model_stats = {}
    try:
        model_stats = {s["setup"]: s for s in scorecard.compute(db.load_trades(), now)["setups"]}
    except Exception as e:
        print(f"[state] model_stats failed: {e}", flush=True)

    open_count = db.open_trade_count()

    return jsonify({
        "time_ct":                now.strftime("%Y-%m-%d %H:%M:%S"),
        "paper_account_balance":  round(paper_balance, 2),
        "paper_total_pnl":        round(paper_balance - PAPER_ACCOUNT_SIZE, 2),
        "paper_daily_pnl":        round(paper_state.get("daily_pnl",    0.0), 2),
        "paper_weekly_pnl":       round(paper_state.get("weekly_pnl",   0.0), 2),
        "paper_daily_signals":    paper_state.get("daily_signals", 0),
        "paper_daily_wins":       wins,
        "paper_daily_losses":     losses,
        "paper_win_rate":         wr,
        "paper_total_wins":       total_wins,
        "paper_total_losses":     total_losses,
        "paper_total_win_rate":   total_wr,
        "paper_open_trades":      open_count,
        "paper_last_signal":      paper_state.get("last_signal"),
        "paper_trades":           db.load_recent_trades(10),
        "model_stats":            model_stats,
    }), 200


# ── Trades Endpoint ────────────────────────────────────────

@app.route("/trades", methods=["GET"])
def trades():
    return jsonify({"paper": db.load_trades()}), 200


@app.route("/scorecard", methods=["GET"])
def scorecard_view():
    return jsonify(scorecard.compute(db.load_trades(), ct_now())), 200


# ── Latest Signal Endpoint (MT5 EA polling) ─────────────────
# Polled by the FTMO MT5 EA: entry signals only, one per market and setup. The EA
# runs its own exits from live price.
SIGNAL_MAX_AGE_HOURS = 6

# Set to False to stop the FTMO EA from receiving new entries.
EA_SIGNALS_ENABLED = True

@app.route("/latest-signal", methods=["GET"])
def latest_signal():
    if not EA_SIGNALS_ENABLED:
        return jsonify({"time_ct": ct_now().strftime("%Y-%m-%d %H:%M:%S"), "longs": {}, "disabled": True}), 200
    return jsonify({
        "time_ct": ct_now().strftime("%Y-%m-%d %H:%M:%S"),
        "longs":   db.get_latest_long_signals(max_age_hours=SIGNAL_MAX_AGE_HOURS),
    }), 200


# ── News Endpoint ──────────────────────────────────────────

import urllib.request
import xml.etree.ElementTree as ET
import time as _time

_news_cache = {"data": [], "ts": 0}
NEWS_TTL = 900

YAHOO_FEEDS = [
    ("Markets",    "https://finance.yahoo.com/rss/topstories"),
    ("Gold/Comm",  "https://finance.yahoo.com/rss/industry?industry=gold"),
    ("US Indices", "https://finance.yahoo.com/rss/industry?industry=financial"),
]

def _fetch_rss(url: str, label: str, n: int = 2) -> list:
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=5) as r:
            tree = ET.parse(r)
        items = tree.findall(".//item")[:n]
        results = []
        for item in items:
            title = (item.findtext("title") or "").strip()
            link  = (item.findtext("link")  or "").strip()
            pub   = (item.findtext("pubDate") or "").strip()
            if title:
                results.append({"title": title, "link": link, "pub": pub, "category": label})
        return results
    except Exception as e:
        print(f"[news] RSS fetch failed ({label}): {e}", flush=True)
        return []

@app.route("/news", methods=["GET"])
def news():
    global _news_cache
    now = _time.time()
    if now - _news_cache["ts"] < NEWS_TTL and _news_cache["data"]:
        return jsonify({"articles": _news_cache["data"], "cached": True}), 200

    articles = []
    for label, url in YAHOO_FEEDS:
        articles += _fetch_rss(url, label, n=2)

    seen, unique = set(), []
    for a in articles:
        if a["title"] not in seen:
            seen.add(a["title"])
            unique.append(a)
        if len(unique) >= 6:
            break

    _news_cache = {"data": unique, "ts": now}
    return jsonify({"articles": unique, "cached": False}), 200


# ── Calendar Endpoint ──────────────────────────────────────

_cal_cache = {"data": [], "ts": 0}
CAL_TTL = 3600

@app.route("/calendar", methods=["GET"])
def calendar():
    global _cal_cache
    now = _time.time()
    if now - _cal_cache["ts"] < CAL_TTL and _cal_cache["data"]:
        return jsonify(_cal_cache["data"]), 200
    try:
        req = urllib.request.Request(
            "https://nfs.faireconomy.media/ff_calendar_thisweek.json",
            headers={"User-Agent": "Mozilla/5.0"}
        )
        with urllib.request.urlopen(req, timeout=10) as r:
            data = json.loads(r.read())
        _cal_cache = {"data": data, "ts": now}
        return jsonify(data), 200
    except Exception as e:
        print(f"[calendar] fetch failed: {e}", flush=True)
        if _cal_cache["data"]:
            return jsonify(_cal_cache["data"]), 200
        return jsonify([]), 200


# ── FOMC Endpoint ─────────────────────────────────────────
# Schedule published annually by the Fed — update each December for the next year.
# Rate field: update manually after each FOMC decision.

_FOMC_RATE = "4.00–4.25%"

_FOMC_MEETINGS = [
    {"dates": "Dec 8–9", "decision": "2026-12-09", "projections": True, "outcome": "HIKE"},
    {"dates": "Jan 26–27", "decision": "2027-01-27", "projections": False, "outcome": None},
    {"dates": "Mar 16–17", "decision": "2027-03-17", "projections": True, "outcome": None},
    {"dates": "Apr 27–28", "decision": "2027-04-28", "projections": False, "outcome": None},
    {"dates": "Jun 8–9", "decision": "2027-06-09", "projections": True, "outcome": None},
    {"dates": "Jul 27–28", "decision": "2027-07-28", "projections": False, "outcome": None},
    {"dates": "Sep 14–15", "decision": "2027-09-15", "projections": True, "outcome": None},
    {"dates": "Oct 26–27", "decision": "2027-10-27", "projections": False, "outcome": None},
    {"dates": "Nov 16–17", "decision": "2027-11-17", "projections": True, "outcome": None},
]

@app.route("/fomc", methods=["GET"])
def fomc():
    from datetime import date as _date
    today = _date.today().isoformat()
    meetings = []
    next_found = False
    for m in _FOMC_MEETINGS:
        is_past = m["decision"] < today
        is_next = not is_past and not next_found
        if is_next:
            next_found = True
        meetings.append({
            "dates":      m["dates"],
            "decision":   m["decision"],
            "projections": m["projections"],
            "outcome":    m["outcome"],
            "past":       is_past,
            "next":       is_next,
        })
    return jsonify({"meetings": meetings, "rate": _FOMC_RATE}), 200


# ── COT Endpoint ───────────────────────────────────────────
# Served from Postgres (cot_cache table), not fetched live -- Railway's
# outbound IP is blocked (HTTP 403) by CFTC's Socrata-hosted API, confirmed
# not a header/User-Agent issue (see project memory 2026-07-07). CFTC only
# publishes new data weekly, so cot_fetch.py runs from an unblocked
# environment (on a weekly schedule) and POSTs the refreshed payload to
# /admin/cot-update below -- see cot_fetch.py's docstring for details.

@app.route("/cot", methods=["GET"])
def cot():
    return jsonify(db.get_cot_cache()), 200


@app.route("/admin/cot-update", methods=["POST"])
def admin_cot_update():
    token = request.json.get("token") if request.is_json else None
    if token != PAPER_WEBHOOK_TOKEN:
        return jsonify({"error": "unauthorized"}), 401
    payload = request.json.get("payload")
    if not isinstance(payload, dict) or "instruments" not in payload:
        return jsonify({"error": "invalid payload"}), 400
    db.save_cot_cache(payload)
    return jsonify({"status": "saved", "count": len(payload["instruments"])}), 200


# ── Earnings Calendar Endpoint ─────────────────────────────
# Served from Postgres (earnings_cache table). Unlike COT, neither Alpha
# Vantage nor Wikipedia have shown any datacenter-IP blocking on Railway,
# so this COULD be fetched live -- served from cache anyway to keep dashboard
# loads fast (Alpha Vantage's bulk call takes ~20s) and Alpha Vantage calls
# well under its 25/day free-tier limit. earnings_fetch.py runs daily and
# POSTs the refreshed payload to /admin/earnings-update below.

@app.route("/earnings", methods=["GET"])
def earnings():
    return jsonify(db.get_earnings_cache()), 200


@app.route("/admin/earnings-update", methods=["POST"])
def admin_earnings_update():
    token = request.json.get("token") if request.is_json else None
    if token != PAPER_WEBHOOK_TOKEN:
        return jsonify({"error": "unauthorized"}), 401
    payload = request.json.get("payload")
    if not isinstance(payload, dict) or "earnings" not in payload:
        return jsonify({"error": "invalid payload"}), 400
    db.save_earnings_cache(payload)
    return jsonify({"status": "saved", "count": len(payload["earnings"])}), 200


# ── Dashboard ──────────────────────────────────────────────

@app.route("/dashboard", methods=["GET"])
def dashboard():
    dash_path = os.path.join(os.path.dirname(__file__), "dashboard.html")
    if os.path.exists(dash_path):
        return send_file(dash_path, mimetype="text/html")
    return Response("<h1>dashboard.html not found</h1>", mimetype="text/html"), 404


# ── Daily Report / Monitor ────────────────────────────────

@app.route("/report", methods=["GET"])
def report():
    """Generates a monitoring summary and sends it to Telegram. Called by scheduled cloud agent."""
    try:
        balance = paper_state.get("account_balance", 100000)
        trades  = db.load_trades()
        open_details = [
            f"{LONG_LABELS.get(t['setup'], t['setup'])} <code>{t['instrument']}</code> from <code>{t['price']:g}</code>, stop <code>{t['sl']:g}</code>"
            for t in trades if t.get("result") == "OPEN"]
        total = scorecard.compute(trades, ct_now())["total"]
        daily_pnl  = paper_state.get("daily_pnl",  0.0)
        weekly_pnl = paper_state.get("weekly_pnl", 0.0)
        open_count   = db.open_trade_count()

        # Loss limit proximity flags
        flags = []
        daily_loss  = -daily_pnl
        weekly_loss = -weekly_pnl
        from config import MAX_DAILY_LOSS, MAX_WEEKLY_LOSS
        daily_pct  = round(daily_loss  / MAX_DAILY_LOSS  * 100) if MAX_DAILY_LOSS  else 0
        weekly_pct = round(weekly_loss / MAX_WEEKLY_LOSS * 100) if MAX_WEEKLY_LOSS else 0
        if daily_pct >= 75:
            flags.append(f"⚠️ Daily loss `${daily_loss:,.0f}` is {daily_pct}% of `${MAX_DAILY_LOSS:,.0f}` limit")
        if weekly_pct >= 75:
            flags.append(f"⚠️ Weekly loss `${weekly_loss:,.0f}` is {weekly_pct}% of `${MAX_WEEKLY_LOSS:,.0f}` limit")

        open_section = "\n".join(open_details) if open_details else "None"
        flag_section = "\n".join(flags) if flags else "✅ All limits clear"

        daily_emoji  = "🟢" if daily_pnl  >= 0 else "🔴"
        weekly_emoji = "🟢" if weekly_pnl >= 0 else "🔴"

        msg = (
            f"{_MASCOT}\n"
            f"📊 <b>Daily Monitor — {ct_now().strftime('%b %d, %Y %H:%M CT')}</b>\n"
            f"━━━━━━━━━━━━━━━━━━━\n"
            f"💰 Balance: <code>${balance:,.2f}</code>\n"
            f"{daily_emoji} Daily PNL: <code>${daily_pnl:+,.2f}</code>\n"
            f"{weekly_emoji} Weekly PNL: <code>${weekly_pnl:+,.2f}</code>\n"
            f"🔄 Open Trades: <code>{open_count}</code>\n"
            f"🏆 Since {STRATEGY_START}: <code>{total['wins']}W / {total['losses']}L</code> ({total['win_rate']}% WR, {total['total_r']:+.2f}R)\n"
            f"━━━━━━━━━━━━━━━━━━━\n"
            f"<b>Open Positions:</b>\n{open_section}\n"
            f"━━━━━━━━━━━━━━━━━━━\n"
            f"<b>Risk Flags:</b>\n{flag_section}"
        )
        ok = send_telegram(msg)
        status = "report_sent" if ok else "telegram_failed"
        return jsonify({"status": status, "balance": balance, "daily_pnl": daily_pnl}), 200

    except Exception as e:
        error_msg = f"{_MASCOT}\n🔴 <b>Monitor Error</b>\nCould not generate report: <code>{e}</code>"
        send_telegram(error_msg)
        return jsonify({"status": "error", "error": str(e)}), 500


# ── Admin Reset ────────────────────────────────────────────

@app.route("/admin/reset", methods=["POST"])
def admin_reset():
    token = request.json.get("token") if request.is_json else None
    if token != PAPER_WEBHOOK_TOKEN:
        return jsonify({"error": "unauthorized"}), 401
    reset_paper_full()
    return jsonify({"status": "reset", "balance": paper_state["account_balance"]}), 200


@app.route("/admin/resolve-trade", methods=["POST"])
def admin_resolve_trade():
    """Manually resolve a single trade stuck at OPEN/UNKNOWN (e.g. a hard OANDA
    order failure logged before it, or any future case with no auto-cleanup)."""
    token = request.json.get("token") if request.is_json else None
    if token != PAPER_WEBHOOK_TOKEN:
        return jsonify({"error": "unauthorized"}), 401
    trade_id = request.json.get("trade_id")
    if not isinstance(trade_id, int):
        return jsonify({"error": "trade_id (int) required"}), 400
    result = request.json.get("result", "FAILED")
    pnl = request.json.get("pnl", 0)
    updated = db.force_resolve_trade(trade_id, result, pnl)
    if not updated:
        return jsonify({"error": f"no trade with id={trade_id}"}), 404
    return jsonify({"status": "resolved", "trade_id": trade_id, "result": result}), 200


# ── Health ─────────────────────────────────────────────────

@app.route("/", methods=["GET"])
def health():
    return jsonify({"status": "ok", "mode": "paper-trading", "strategy": "higher-low + box-break (2027)", "time": ct_now().isoformat()}), 200
