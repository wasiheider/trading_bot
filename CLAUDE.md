# CLAUDE.md — Trading Bot Project Brief

This file is loaded automatically by Claude Code. Read it fully before making any changes.

---

## What This Project Is

A TradingView-driven trading bot with a long-only strategy of two setups, **Higher Low** and **Box Break** (replaced v7 on 2026-12-19). The bot keeps a paper ledger; the FTMO MT5 EA reads the same signals and trades them on the FTMO account. The bot itself places no broker orders.

**Zero local machine dependency.** Everything runs in the cloud. Deleting the local folder has no effect on the live system.

---

## Full System Architecture

### Where Everything Lives

| Component | Platform | Always On? | Local Required? |
|-----------|----------|-----------|----------------|
| Bot runtime (Flask) | Railway | ✅ 24/7 | ❌ No |
| Source code | GitHub (`wasiheider/trading_bot`) | ✅ | ❌ No |
| Database | Railway PostgreSQL | ✅ 24/7 | ❌ No |
| Env vars / secrets | Railway Variables | ✅ | ❌ No |
| TradingView alerts | TradingView cloud | ✅ 24/7 | ❌ No |
| Order execution | FTMO MT5 EA (polls `/latest-signal`) | while MT5 runs | ❌ No |
| Notifications | Telegram | ✅ | ❌ No |
| Daily monitor agent | GitHub Actions cron (`.github/workflows/daily-report.yml`) | ✅ 7am CT | ❌ No |
| CLAUDE.md / README | GitHub (repo root) | ✅ | ❌ No |

### Signal Flow

```
TradingView (cloud, 1H bar close)
        │  HTTPS POST /webhook/paper
        ▼
Railway Flask Bot  ──────────────────────► Railway PostgreSQL
(tradingbot-production-1e5a.up.railway.app)   (trades / bot_state / signals)
        │
        ├──► GET /latest-signal  ◄── FTMO MT5 EA (entries only)
        └──► Telegram        →  every trade event
```

### Daily Monitoring Flow

```
GitHub Actions cron (7am CT daily — .github/workflows/daily-report.yml)
        │  GET /report
        ▼
Railway Flask Bot  →  Telegram (balance, PNL, W/L, risk flags)
```

### Deploy Flow

```
Local edit  →  git push  →  GitHub (paper-trading branch)  →  Railway auto-deploy (~2 min)
```

### Railway Project (`heartfelt-serenity / production`)

```
┌──────────────────────┐     ┌──────────────────────┐
│  trading_bot         │◄───►│  Postgres            │
│  Flask app · Online  │     │  PostgreSQL · Online  │
└──────────────────────┘     └──────────────────────┘
DATABASE_URL auto-injected from Postgres into trading_bot
```

---

## Deployment

- **Live bot:** `tradingbot-production-1e5a.up.railway.app`
- **Branch deployed:** `paper-trading`
- **GitHub:** `github.com/wasiheider/trading_bot`
- **Dashboard:** `/dashboard`

Push to `paper-trading` → Railway auto-deploys.

---

## File Map

| File | Role |
|------|------|
| `main.py` | Entry point — scheduler (midnight reset, weekly summary, heartbeat) + Flask |
| `server.py` | Flask app — all endpoints, webhook handler, `/report` monitor |
| `db.py` | PostgreSQL layer — all CRUD for trades, bot_state, signals tables |
| `risk.py` | Paper balance and daily/weekly P&L counters, backed by PostgreSQL |
| `oanda.py`, `pickmytrade.py` | Not used by the bot since 2026-12-19. Apex support confirmed automated entry breaks their agreement (ticket #1628893): never re-enable the PickMyTrade relay without their written approval |
| `config.py` | All environment variables and risk constants |
| `notifier.py` | Telegram send helper — `parse_mode: HTML` |
| `logger.py` | Legacy SQLite schema — not actively wired into current flow |
| `pine_script_2027.pine` | **Active Pine Script** (tag 12/19) — 1H charts, 14 markets |
| `archive/` | Retired Pine scripts (v5, v7), reference only |
| `dashboard.html` | Single-file live dashboard served at `/dashboard` |
| `scorecard.py` | Results per setup since `STRATEGY_START` — shared by `GET /scorecard`, the dashboard and the Friday Telegram scorecard |
| `generate_architecture_pdf.py` | Generates `Trading_Bot_Architecture.pdf` — run locally |
| `CLAUDE.md` | This file — auto-loaded by Claude Code |
| `README.md` | Public project documentation |

---

## Strategy — Higher Low + Box Break (current, 2026-12-19)

`pine_script_2027.pine` on **1H** charts with OANDA prices. Longs only, 0.5% risk per trade. The only strategy the bot trades. Range = high/low of the last 90 closed Daily bars, with a switch to the 250-day extreme after a 2-pivot break.

- **Higher Low (`hl_long`, 14 markets):** 4H close above the last 4H swing high off the range low (swing in the lower half) → pullback of at least 50% of the move → the pullback holds above the range low → 1H close above the last 1H swing high inside the pullback. Stop 0.1 ATR under the higher low. Needs at least 1R of room to the range high.
- **Box Break (`box_long`, 8 markets):** 1H close above the range high, once per leg. Stop 3 × ATR(14), or the range low if closer.
- **Exits (both):** half off at 3R, rest at 10R, stop to +1R once 2R trades, closed after 1440 1H bars.
- **Markets:** `LONG_SETUPS` in `config.py`. Both setups: US100, US500, US30, XAUUSD, XAGUSD, BTCUSD, USDJPY, GBPUSD. Higher Low only: USOIL, USDCAD, NZDUSD, EURNZD, EURJPY, GBPJPY. USDCHF, EURUSD and AUDUSD were dropped (user).
- **Positions:** one open trade per setup and market, so one market can hold one of each.
- **Ledger:** entries store `trades.risk_usd`; final P&L = Pine's `r` × `risk_usd`. Events: `entry_filled`, `sl_moved`, `tp1_hit` (half off, trade stays open), `sl_hit`, `tp2_hit`, `time_exit`.
- **Old alerts:** anything without `setup` = `hl_long` / `box_long` is ignored by `/webhook/paper`.
- **10-year test (2017–2026, spread included, before swap):** Higher Low 493 trades +177.4R, Box Break 330 trades +162.4R. Scripts in `data/v7_replay/` (local only). The local paper tracker in `C:\Users\jsult\ClaudeAutomation\PaperTracker` runs the same rules.

## COT rule (2026-10-23, all COT outputs)

User: "we never follow retail or hedge funds. we look for extremes when Commercials are on one side and hedge funds and/or retail are towards other extreme." `cot_rules.py` `cot_setup()` is the ONE rule, used by the weekly breakdown PDF (`cot_generate.py`), the `/cot` dashboard payload (`cot_fetch.py`, field `cot_setup`, shown on the dashboard card) and the weekly trading plan (`ClaudeAutomation\TradingCOT\trade_plan_prompt.txt` reads `cot_setup` from `/cot`):
- **Bullish setup:** Commercial COT Index >= 80 and hedge funds (Leveraged Funds/Managed Money OR Non-Commercial) and/or Retail <= 20. Mirror for Bearish (<= 20 vs >= 80). Lean with the Commercials.
- **Anything else: no COT edge.** Hedge-fund/retail direction, covering streaks, CONFIRMED badges and the Smart Money Score are context only, never a lean. No "conflicted"/"split" categories.
Change thresholds only in `cot_rules.py` (EXTREME_HI / EXTREME_LO).
- **3-year watch line (2026-12-11, user request):** `cot_fetch.py` `_watch_3y()` adds `idx_3y` and `cot_setup_3y` to `/cot` -- the same rule with Commercial / Non-Commercial / Retail rescaled over the last 156 Legacy weeks (hedge funds unchanged, ~70 weeks). The dashboard card shows "WATCH: <signal> on 3-yr lookback (not a lean)" only when it finds a setup the 10-year `cot_setup` doesn't. Same watch line in the breakdown PDF (`cot_generate.py` `watch_3y()`/`watch_of()`: per-instrument "this week" text + a "3-year watch" Key theme) and the weekly trading plan (`trade_plan_prompt.txt` section "3-YEAR WATCH LINE"). **Watch only -- `cot_setup` (10-year) still decides every lean** in the dashboard, breakdown PDF and trading plan.

## Data Storage — Railway PostgreSQL

All persistent data lives in Railway PostgreSQL. `DATABASE_URL` is auto-injected.

| Table | Contents |
|-------|----------|
| `trades` | Full trade ledger — every entry, exit, PNL, OANDA trade ID |
| `bot_state` | Daily/weekly PNL, balance, win/loss counters (single row, id=1) |
| `signals` | Every incoming TradingView webhook — full pipeline trace |

**All DB operations go through `db.py`.** Never write directly to tables from other modules.

**Startup sequence (critical):** `db.init_db()` is called at the top of both `main.py` and `server.py` before `risk` is imported. `risk.py` loads state from DB at module level — tables must exist first.

**Stale trade cleanup:** every 6h `db.delete_stale_opens()` deletes OPEN/UNKNOWN rows older than `STALE_OPEN_HOURS` (100 days).

`data/trades.db` (SQLite), `trades.json`, and `state.json` are legacy — no longer used.

---

## API Endpoints

| Endpoint | Method | Notes |
|----------|--------|-------|
| `/` | GET | Health |
| `/dashboard` | GET | Serves `dashboard.html` |
| `/state` | GET | Balance, P&L, open trades, stats per setup |
| `/trades` | GET | Full trade ledger from PostgreSQL |
| `/scorecard` | GET | Results per setup since `STRATEGY_START` and this week |
| `/report` | GET | Daily monitor — sends Telegram summary; called by GitHub Actions cron at 7am CT |
| `/news` | GET | Yahoo Finance RSS (15-min cache) |
| `/calendar` | GET | ForexFactory calendar (1-hour cache) |
| `/webhook/paper` | POST | TradingView signal receiver — entries + lifecycle events |
| `/admin/reset` | POST | Full state reset — requires `PAPER_WEBHOOK_TOKEN` |
| `/admin/resolve-trade` | POST | Manually resolve a single trade stuck at `OPEN`/`UNKNOWN` — `{token, trade_id, result?, pnl?}`, requires `PAPER_WEBHOOK_TOKEN`. Added 2026-07-20 after a hard OANDA order failure left a trade permanently stuck (see Known Gaps) |
| `/latest-signal` | GET | Latest entry per market and setup under `longs`, keyed like `US100_hl_long`; polled by the FTMO EA. `EA_SIGNALS_ENABLED = False` stops new EA entries |

---

## MT5 EA (FTMO account, added 2026-07-04)

`mt5_ea/FTMO_Signal_EA.mq5` polls `GET /latest-signal` every 30s and trades both setups on the FTMO account.

- **Entry:** at market, skipped if price is more than `InpMaxEntryDriftR` (0.25R) from the signal. Retried only while the market is closed.
- **Exits:** stop and 10R target sit at the broker. The EA closes half at 3R (all of it if the lot cannot be split), moves the stop to +1R once 2R trades, and closes after 1440 H1 bars.
- **Magic numbers:** base +1 = Higher Low, base +2 = Box Break. Needs a hedging account (confirmed 2026-07-04) to hold both on one symbol.
- **Loss limits:** $450 a day / $900 total (FTMO: $500 / $1,000), then it halts until restarted.
- **Setup:** whitelist the Railway URL in MT5 and check the `InpSymbolMap_*` names. GBPJPY.sim and EURJPY.sim are not confirmed yet.

---

## Environment Variables (Railway — never commit)

| Variable | Value / Notes |
|----------|--------------|
| `DATABASE_URL` | Auto-injected from Postgres service |
| `OANDA_API_TOKEN` | OANDA demo API key |
| `OANDA_ACCOUNT_ID` | `101-001-39435783-001` |
| `OANDA_BASE_URL` | `https://api-fxpractice.oanda.com` |
| `TELEGRAM_BOT_TOKEN` | Telegram bot token |
| `TELEGRAM_CHAT_ID` | Telegram chat ID |
| `PAPER_WEBHOOK_TOKEN` | Shared secret — must match Pine Script token input |
| `PAPER_ACCOUNT_SIZE` | `100000` |

| `ANTHROPIC_API_KEY` | Reserved for future Claude integration |

---

## Automation Summary

| Function | Trigger | Automated? |
|----------|---------|-----------|
| Signal detection | TradingView 1H bar close | ✅ Fully automated |
| Webhook delivery | TradingView alert fires | ✅ Fully automated |
| Exit tracking (paper ledger) | TradingView lifecycle alert | ✅ Fully automated |
| Telegram notifications | Every trade event | ✅ Fully automated |
| Daily PNL reset | Midnight CT (scheduler) | ✅ Fully automated |
| Weekly PNL reset | Monday midnight CT | ✅ Fully automated |
| Weekly summary | Friday 3:50pm CT (scheduler) | ✅ Fully automated |
| Scorecard (Telegram) | Friday 4:00pm CT (scheduler, `main.py`) | ✅ Fully automated |
| Daily monitor report | 7am CT (GitHub Actions cron) | ✅ Fully automated |
| Database persistence | Every trade / state change | ✅ Fully automated |
| Code deployment | git push to paper-trading | ✅ Fully automated |
| FTMO trade entry and exits | MT5 EA | ✅ While MT5 runs |
| Apex trade entry | Not allowed by Apex | ⚠️ Manual — always |
| TradingView alert setup | When Pine Script is updated | ⚠️ Manual — one-time per update |

---

## Pine Script Setup (TradingView)

- **Active script:** `pine_script_2027.pine`
- **Chart timeframe:** 1H, OANDA prices
- **Alert condition:** "Any alert() function call" — Once Per Bar Close
- **Webhook URL:** `https://tradingbot-production-1e5a.up.railway.app/webhook/paper`
- **Token input:** must match `PAPER_WEBHOOK_TOKEN`. Blank = alerts off
- **Charts (14):** US100, US500, US30, XAUUSD, XAGUSD, BTCUSD, USDJPY, GBPUSD, USOIL, USDCAD, NZDUSD, EURNZD, EURJPY, GBPJPY

When updating Pine Script: reload on all 14 charts and recreate alerts.

---

## Deploy Timing Warning

Every push to `paper-trading` triggers a Railway redeploy (~2 min downtime). TradingView does **not** retry missed webhooks. Any lifecycle webhook that fires during the restart window is permanently lost — the trade will eventually be marked UNKNOWN.

**Avoid pushing to `paper-trading` during active trading hours while trades may be open:**
- US indices (US100, US500, US30): 9:30am–4:00pm CT
- Gold/Silver/Oil: nearly 24/7 — push during low-volatility hours (e.g. 5–6pm CT)
- Bitcoin: 24/7 — push during overnight CT hours if possible


---

## Critical Constraints — Do Not Violate

1. **`request.get_json(force=True, silent=True)`** in webhook handler. TradingView does not always send `Content-Type: application/json` — using `request.json` causes silent 415 failures.

2. **`db.init_db()` before `from risk import ...`** in both `main.py` and `server.py`. Risk loads state from DB at module level — order matters.

3. **`db.py` is the only DB interface.** All reads/writes go through it. Never use raw psycopg2 calls in other modules.


4. **Telegram `parse_mode` is HTML.** All `send_telegram()` calls must use HTML formatting (`<b>`, `<code>`) not Markdown (`*`, `` ` ``).

---

## Telegram Mascot

All Telegram messages are prefixed with `🩷👑🤖👑🩷` — intentional (daughter's crowned robot design). Do not remove it.

---

## Known Gaps / What's Next

- **`logger.py`** — legacy SQLite file, not wired in; candidate for removal or full PostgreSQL migration
