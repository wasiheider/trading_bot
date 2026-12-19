# CLAUDE.md — Trading Bot Project Brief

This file is loaded automatically by Claude Code. Read it fully before making any changes.

---

## What This Project Is

A TradingView-to-OANDA **paper trading bot** validating a Wyckoff range strategy. The goal is to build a track record on OANDA demo before manually trading the same signals on prop firm accounts (FTMO / TPT Apex). Prop firms have no order API — automated execution is OANDA demo only. This is a POC, not a production trading system.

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
| Order execution | OANDA Demo API | ✅ 24/7 | ❌ No |
| Notifications | Telegram | ✅ | ❌ No |
| Daily monitor agent | GitHub Actions cron (`.github/workflows/daily-report.yml`) | ✅ 7am CT | ❌ No |
| CLAUDE.md / README | GitHub (repo root) | ✅ | ❌ No |

### Signal Flow

```
TradingView (cloud, 15M bar close)
        │  HTTPS POST /webhook/paper
        ▼
Railway Flask Bot  ──────────────────────► Railway PostgreSQL
(tradingbot-production-1e5a.up.railway.app)   (trades / bot_state / signals)
        │
        ├──► OANDA Demo API  →  order placed / closed (forex only)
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
- **OANDA demo account:** `101-001-39435783-001` — forex pairs only

Push to `paper-trading` → Railway auto-deploys.

---

## File Map

| File | Role |
|------|------|
| `main.py` | Entry point — scheduler (midnight reset, weekly summary, heartbeat) + Flask |
| `server.py` | Flask app — all endpoints, webhook handler, `/report` monitor |
| `db.py` | PostgreSQL layer — all CRUD for trades, bot_state, signals tables |
| `risk.py` | Position sizing, PNL limit checks, in-memory `paper_state` backed by PostgreSQL |
| `oanda.py` | OANDA REST API — place/close orders, open trades, account summary |
| `config.py` | All environment variables and risk constants |
| `notifier.py` | Telegram send helper — `parse_mode: HTML` |
| `logger.py` | Legacy SQLite schema — not actively wired into current flow |
| `pine_script_paper_v7.pine` | **Active Pine Script** — load on all 13 × 1H TV charts |
| `pine_script_paper_v5.pine` | Retired 2026-09-28 — kept for rollback |
| `pine_script_paper_v4.pine` | Retired — kept for reference only |
| `dashboard.html` | Single-file live dashboard served at `/dashboard` |
| `scorecard.py` | v7 per-setup scorecard (since 2026-09-28) — shared by `GET /scorecard`, the dashboard's v7 Scorecard card, and the Friday Telegram scorecard |
| `generate_architecture_pdf.py` | Generates `Trading_Bot_Architecture.pdf` — run locally |
| `CLAUDE.md` | This file — auto-loaded by Claude Code |
| `README.md` | Public project documentation |

---

## Strategy — v7 (current, 2026-09-28)

`pine_script_paper_v7.pine`, loaded on **1H** charts (signals suppressed on any other timeframe). **Moved from 4H to 1H on 2026-10-02 (user: "move everything to 1 Hour")**: every entry trigger, tap, and candle rule below runs on 1H candles/swings; only the range is Daily. Read "4H" in the bullets below as 1H. Replaces every v5 entry model; v5 file kept untouched for rollback.

- **No Range Reversal on Gold/Silver (2026-10-18, `rev_off_syms` default "XAUUSD,XAGUSD"):** 3-yr replay: Gold 11 straight losing top-of-range shorts in the bull run (-10.1R), Silver -6.2R; total +7.0R -> +24.0R, both halves ~+12R, maxDD -21 -> -16R. Box Break / Mid Continuation still trade the metals.
- **BOS level (2026-12-19, CURRENT, tag 12/19 -- supersedes every "floor that held" / frozen-BOS note below):** BOS = the LATEST confirmed 4H 5-bar swing of the current leg that sits 15-40% of the range from the extreme (last lower high for longs at the low, last higher low for shorts at the high). When the leg sweeps to a new range low/high, that side stays active from the new extreme instead of resetting. Replay `data/v7_replay/var2.py` (variant E): +33.0R -> +45.9R over 2023-10..2026-12, before swap. `trade_from` default moved to 2026-12-20 17:00 CT so charts load flat.
- **Counter-leg reversals (2026-10-18, `rev_counter_leg` default ON):** a reversal can now also fire at the extreme opposite the latest leg (e.g. a long at the range low after a top rejection). BOS = most recent 4H 5-bar swing formed since price was last in the other zone, within `bos_min_depth`..`bos_max_depth` (15-40%) of the range from the extreme; entry on a 1H close through it; same SL/exits. 3-yr replay (scratchpad v8sim.py, 12 OANDA instruments, costs): reversals -2.2R -> +3.3R, total +3.8R -> +7.0R. Also tested and NOT adopted: MC block vs recent BOS (MC fired 2x in 3 yrs, no effect), RR cap / retest entry / structural TP (all ~-12R worse).
- **Range Reversal exits (2026-10-17, CURRENT -- supersedes "single TP at 1:3" below):** TP1 at 1:3 closes `tp1_close_pct` (90%); the runner targets the OPPOSITE range extreme (`tp2`) with its SL at the 1:1 lock (user 10/17: 1:1, not entry). 1:2 -> 1:1 lock before TP1 unchanged. No runner (100% at TP1, no `tp2` key sent) when the opposite extreme is not beyond TP1. A runner stopped at 1:1 sends no `sl_hit` (server already booked the trade at tp1_hit; server/OANDA still close 100% at tp1_hit as before). FTMO EA: range_rev with tp2 is two-target -- partial close by `tp1_close_pct` (default 0.9), runner SL at the 1:1 lock, broker TP = tp2; runner below min lot -> full close at TP1.
- **Range (2026-10-17, CURRENT -- supersedes the 10/09 and 10/14 range bullets below) = the most significant leg:** highest high / lowest low of the last `range_lookback` (90, user 10/17; was 80) closed Daily bars; consolidations inside are a range within the range and ignored (user marked SOXS 73.30/28.46, US100 31,360/27,060, SPY 780/730 -- all match; also matches the 10/14 XAG/XAU/USDCAD/NZDUSD levels). `leg_side` = whichever extreme is newer. Manual text box now defaults to empty (overrides only). Known trade-off: an extreme older than 90 Daily bars rolls off and the range shrinks to the next one. **2-pivot break (10/17, AVGO):** once Daily closes break the two most recent Daily pivot lows (`major_piv_len` 5) and the range low was made after them, the range low becomes the major low = lowest low of `major_lookback` (250) Daily bars (AVGO 334.61 -> ~290, the 3/30 origin of the ATH rally); mirror for highs. Extreme time stays the recent one (leg_side/BOS follow the breakdown). On 10/16 data only AVGO is affected.
- **Range (reworked 2026-10-09) = the latest leg:** a 4H swing (`bos_pivot_len` **5**) or Daily swing beyond the current range high is a new extreme → it becomes the range high and the range low becomes the latest confirmed Daily swing low (`pivot_len` 2) = where that leg started; mirror for a new low. Swings inside the range change nothing. Verified against the user's levels: NQ 31,616.5 / 30,356.75, USDCAD 1.42939 / 1.37598, XAGUSD 62.0885 / 58.5045. Frozen while a trade is open; no entries while price is >30% of range beyond it. A new range resets zone state, taps, and box-break flags. Input titles were renamed 10/09 so charts pick up the new defaults instead of saved values.
- **Taps are market structure, not candles:** a top tap = a confirmed 4H swing high (`bos_pivot_len` 3) in the top 10% zone or above the range high; another only counts after a 4H swing low forms below the top zone. Bottom mirrors. Used by Mid Continuation's < 2 taps rule.
- **Range Reversal (`setup: "range_rev"`, model F):** price wicks into the top zone (10% of range) → highest high since entering = reversal wick → 4H close breaks below the **structural** swing low (`bos_pivot_len` 3, must sit in the upper half). **BOS (2026-10-10) = "the floor that held": `bos_low` = the LOWEST 4H swing low since the range high that pulled back ≥ `bos_min_depth` (15%) of the range** — shallow dips inside the consolidation are ignored (USDCAD 1.42378 = 10.5% ignored → 1.42061 = 16.4%; NQ 31,143 = 37%). Any 1H close below it breaks structure and freezes it until the range high changes, trade or not (NQ stays 31,143 after 10/8). **2026-10-14: the BOS must sit within `bos_max_depth` (40%) of the extreme** -- a deeper floor is mid-range and isn't traded (US500 10/14 shorted a BOS 50% deep, i.e. the middle of the range). Only the latest leg's side is drawn/traded (`leg_side`); long BOS mirrors from the range low. Same logic on every instrument. 1H taps use their own `tap_pivot_len` 3. Longs mirror with `bos_high` / lower lows → SHORT at the BOS bar close. Mirror image at the bottom for LONG. SL = reversal wick + 0.1×ATR(14). **Exits changed 2026-10-02:** single TP at 1:3, full close, no partials; once price reaches 1:2 the SL moves to 1:1 (locks 1R). Entry alert sends the 1:3 target as `tp1` with no `tp2` (box_break shape) plus `sl_lock_trigger`/`sl_lock_to`; a close at the locked 1:1 is reported as `tp1_hit`, a full target as `tp2_hit`.
- **Range (2026-10-14, user levels):** auto range logic unchanged (latest leg). Tried "keep the leg origin on same-direction extensions" (95f8b90) and REVERTED: it only looked right on a 3-month replay -- on real chart history ranges spread across whole trends (US500 6735-7853, Gold 3942-5239, Silver 54.8-121.7). **Manual override (10/14c):** one `Manual ranges` text box, one `SYMBOL=high/low` line per symbol (default: USDCAD, NZDUSD, XAUUSD, XAGUSD), matched against the chart's symbol -- the user runs ONE TradingView layout and switches symbols from the watchlist, so per-chart number inputs applied the same levels to every symbol. Listed symbols replace the auto range; others stay auto. Within 1% of the range from an extreme = a touch; the BOS floor/ceiling is searched from the FIRST touch of that extreme since price last visited the other one (USDCAD keeps 1.42061), and whichever extreme was touched last sets leg_side. Manual levels per user: USDCAD 1.37598-1.42992, NZDUSD 0.55846-0.598, XAUUSD 3959.8-4697.1, XAGUSD 54.776-71.18; auto is correct on US500, US100, EURUSD, EURNZD. Inputs are per chart and must be updated by hand when structure changes.
- **Box Break (`setup: "box_break"`, model E):** 4H close above Daily range high → LONG, below range low → SHORT. SL = opposite range wall **capped at 3×ATR(14)** (`bb_sl_atr_cap`, 2026-10-08 — the uncapped wall gave a 7,000-pt US100 stop that kept the chart in one trade for weeks, blocking every signal), single 1:1 target, full close. **One per side per LEG (2026-10-14):** any 1H close through a wall uses that side up, traded or not, and a range that only extends further in the leg's direction (new 4H lows in a selloff) does NOT re-arm it -- the old per-range reset re-sold every new low after a small bounce (EURUSD 5 shorts in a row 9/29-10/14, NZDUSD 7, XAGUSD 6; box breaks -4R over 38 trades since 8/20). Replay of 8 OANDA markets 8/20-10/14: current rules 47 trades -1.2R -> with both fixes 13 trades +2.4R.
- **Time exit = 1440 1H bars (~60 trading days), 2026-10-18 (switched from 2160/90 same day: smaller drawdown -13.1R vs -15.5R, total +21.4R vs +22.3R, within noise)** (user: swap fees add up on long holds; briefly off 10/17). 3-yr replay: no limit +24.0R, 90d +22.3R, 60d +21.4R, 30d +10.5R (replay has no swap costs, so the real gap is smaller). `max_hold_bars` / EA `InpMaxHoldBars` default 1440. Old note: **Time exit (all three setups, 2026-10-08):** any trade still open 120 1H bars after entry (`max_hold_bars`, 0 = off) is closed at market and sent as `event: "time_exit"`; the server records it as `TIME_TP` / `TIME_SL` by realized PNL (win/loss checks key off "TP"/"SL" in the result). FTMO EA mirrors it with `InpMaxHoldBars` = 120 H1 bars since fill (`ManageTimeExits()`).
- **Start date (2026-10-08):** `trade_from` input (default 2026-10-08 00:00 CT) — no entries on bars before it, so a freshly loaded chart is FLAT and never inherits a historical position that blocks live signals or sends lifecycle alerts for trades the server never saw. Move it back only to backtest.
- **Mid Continuation (`setup: "mid_cont"`, model G):** price comes from the top zone, a 4H candle wicks to/through the 50% mid but closes back above it (candle 1), only while the top has < 2 completed 4H taps (a tap = a separate 4H visit into the 10% zone). The next 4H candle must close above candle 1's high → LONG at its close. Mirror from the bottom → SHORT. A 4H close through the mid cancels until that boundary is revisited. SL beyond the wick of candles 1–2 + 0.1×ATR. TP1 1:1 (50%), TP2 1:2, SL stays put. **Risk 0.25%.**
- **Risk:** flat 0.5% on every instrument except Mid Continuation at 0.25% (paper: `RISK_PER_TRADE` / `MID_CONT_RISK_PER_TRADE` in `config.py`, applied per setup in `handle_paper_signal`; FTMO EA `InpRiskPercent` 0.5, halved for `mid_cont`; US100/US500 2x bump removed; 1% on both was tried and reverted 2026-12-19: the extra US100 reversals it let through FTMO's min lot were -4.1R/10 trades in the 3-yr replay). GBPUSD/AUDUSD/GBPJPY still skipped (input toggle).
- v5-only filters (COT hard-block, volume, US500 NY-AM, Commercial/Retail block, session windows) are **not** in v7.
- FTMO EA: `InpBreakevenAtTP1` / `InpTrailEnabled` both default false to match. **v7 support added 2026-10-02:** `range_rev` is single-target (broker TP = `tp1` = 1:3; any signal with no `tp2` is treated the same), and `ManageSlLocks()` moves the SL to `sl_lock_to` (1:1) once live price reaches `sl_lock_trigger` (1:2), stored per ticket as R-multiples so a market-order fallback stays correct. `mid_cont` keeps 50% at tp1 / rest at tp2. Compiles clean (0 errors/0 warnings, OANDA MetaEditor). Still receives nothing while `/latest-signal` is disabled (`EA_SIGNALS_ENABLED`).
- **Server enforces 1H-only:** `handle_paper_signal` rejects any entry whose `timeframe` isn't `"60"` (`V7_TIMEFRAME` in `server.py`) with a "Paper Signal Blocked" Telegram — catches leftover v5 15M alerts. TP/SL lifecycle events are not affected.

## COT rule (2026-10-23, all COT outputs)

User: "we never follow retail or hedge funds. we look for extremes when Commercials are on one side and hedge funds and/or retail are towards other extreme." `cot_rules.py` `cot_setup()` is the ONE rule, used by the weekly breakdown PDF (`cot_generate.py`), the `/cot` dashboard payload (`cot_fetch.py`, field `cot_setup`, shown on the dashboard card) and the weekly trading plan (`ClaudeAutomation\TradingCOT\trade_plan_prompt.txt` reads `cot_setup` from `/cot`):
- **Bullish setup:** Commercial COT Index >= 80 and hedge funds (Leveraged Funds/Managed Money OR Non-Commercial) and/or Retail <= 20. Mirror for Bearish (<= 20 vs >= 80). Lean with the Commercials.
- **Anything else: no COT edge.** Hedge-fund/retail direction, covering streaks, CONFIRMED badges and the Smart Money Score are context only, never a lean. No "conflicted"/"split" categories.
Change thresholds only in `cot_rules.py` (EXTREME_HI / EXTREME_LO).
- **3-year watch line (2026-12-11, user request):** `cot_fetch.py` `_watch_3y()` adds `idx_3y` and `cot_setup_3y` to `/cot` -- the same rule with Commercial / Non-Commercial / Retail rescaled over the last 156 Legacy weeks (hedge funds unchanged, ~70 weeks). The dashboard card shows "WATCH: <signal> on 3-yr lookback (not a lean)" only when it finds a setup the 10-year `cot_setup` doesn't. Same watch line in the breakdown PDF (`cot_generate.py` `watch_3y()`/`watch_of()`: per-instrument "this week" text + a "3-year watch" Key theme) and the weekly trading plan (`trade_plan_prompt.txt` section "3-YEAR WATCH LINE"). **Watch only -- `cot_setup` (10-year) still decides every lean** in the dashboard, breakdown PDF and trading plan.

## Strategy — v5 (retired 2026-09-28, kept for reference)

### Range — 4H Pivot-Anchored
- `ta.pivothigh/low` with `pivot_len=10` on 4H via `request.security("240", ...)`
- Levels lock once both sides established (`range_locked = true`) and stay fixed
- Range resets only when price closes beyond boundary by 30% of range size (`range_broken`)
- When range first locks: `high_zone_touches` and `low_zone_touches` initialised to 1 each

### Quality Gate (all 3 required)
1. **Boundary touches ≥ 3** — combined H+L, wick-based
2. **Mid crosses ≥ 3** — settled side by `close`; wicks trigger the count
3. **1H swing pattern** — 3 legs alternating up/down (pivot_high → pivot_low → pivot_high, or the reverse), each leg ≥ 4 × 1H bars (`swing_down_bars`/`swing_up_bars`, `f_swing_quality()`). Variable is still named `m30_swing_ok` in code (leftover from an earlier design) despite pulling the 60-min timeframe.

### Entry Models

| Model | Setup field | Signal | Status |
|-------|------------|--------|--------|
| A — BOS + Rejection | `"bos"` or `""` | 15M BOS near boundary → retest → rejection candle | **Disabled** (`entry_a_enabled = false`) |
| B — Spring / Upthrust | `"spring"` / `"upthrust"` | Wick beyond boundary closes back inside; deferred entry | **Enabled 2026-07-18**, with Volume Confirmation (quiet wick + loud BOS) and COT Hard-Block (TradingView `LibraryCOT`) filters — see below |
| C — BOS + RSI Divergence | `"bos_div"` | Same as A + RSI divergence at retest (30–70); priority over A | **GBPUSD + USDCAD only** (`is_gbpusd or is_usdcad`, USDCAD added 2026-07-21) — was net-negative on USDJPY/US500/US30/EURNZD/EURUSD in backtest, strongly positive on GBPUSD |
| D — Mid BOS + Retest | `"mid_bos"` | 15M structural BOS, near-mid filter disabled 2026-08-13 → retest | Active. Blocked: XAGUSD, USOIL, BTCUSD, GBPUSD, AUDUSD, GBPJPY. Near-mid filter and XAUUSD NY-session block both disabled 2026-08-13 — see below |
| E — Box Break | `"box_break"` | NY session close beyond pre-session box boundary | Active, unchanged |

**Entry B filters (added 2026-07-18, backtested and approved — see `project_trading_bot.md` memory "Wyckoff/Livermore v6 backtest" section for full detail):**
- **Volume Confirmation**: requires below-average volume (`< 0.8x` 20-period SMA) on the Spring/Upthrust detection wick, and above-average volume (`> 1.2x`) on the BOS confirmation bar. OANDA forex "volume" is tick-count, not true financial volume — a real activity proxy, not literal order-flow.
- **COT Hard-Block**: blocks a Spring (long) if TradingView's native COT read for that instrument is bearish (Larry Williams percentile ≤40), blocks an Upthrust (short) if bullish (≥60). Neutral COT never blocks. Uses TradingView's official `LibraryCOT` (`import TradingView/LibraryCOT/6`), same CFTC codes as `cot_fetch.py`. USDJPY direction is inverted (JPY is the COT currency but sits in the quote position); EURNZD combines both legs (blocks if either EUR or NZD disagrees).
- Deliberately **not** applied to Spring/Upthrust: the HTF trend filter and the cause-and-effect TP2 cap that exist in the experimental `pine_script_paper_v6.pine` fork — those were evaluated but not ported, scope was Volume + COT only.

**Entry D — near-mid structural filter (`use_d_near_mid_filter` input, default off — disabled 2026-08-13, user call):** when enabled, required the BOS swing level to sit within ±35% of range height from the range midpoint before counting as a "mid_bos" candidate at all. Toggle and 35% threshold kept in the script for reference / easy re-enable, not deleted.

**Entry D — XAUUSD New York session block (added 2026-08-01, `use_d_xau_ny_block` input, default off — disabled 2026-08-13, user call):** when enabled, blocks Entry D (both long and short) on XAUUSD only, during 07:00–12:00 America/Chicago (`_d_xau_ny_block`). Based on trade-log analysis of mid_bos on XAUUSD/MGC: **17% win rate / –$2,444.97 combined** inside that window vs. **67% win rate / +$1,611.58 combined** everywhere else, scoped to XAUUSD specifically since US500/US100 were net winners for Entry D in the same window. Toggle kept for reference / easy re-enable, not deleted.

### Universal Entry Gates (apply to every model, long and short alike)

On top of the Quality Gate above and each model's own filters, every signal (A/B/C/D/E) must also clear all of the following:
- **One open position per instrument** — `no_position` (`strategy.opentrades == 0`)
- **ATR volatility filter** — `atr_ok`: current ATR(14) must be above its rolling `atr_avg_len`-period average; skippable via `use_atr_filter` input
- **Range integrity** — `not range_broken`: no new entries while price is in the process of breaking the range
- **Valid risk/RR** — the computed SL must produce a nonzero risk distance (`long_rr_ok`/`short_rr_ok`, and the equivalent per-model checks `d_long_rr_ok`/`d_short_rr_ok`, `_ee_l_rr_ok`/`_ee_s_rr_ok`, `_sp_rr_ok`, `_ut_rr_ok`) — an invalid stop suppresses the signal even if every structural condition fires

### OANDA Order Types (forex entries only)

All entry prices are `close` of the 15M signal bar. By the time the webhook arrives, a new bar has opened. Order types are chosen to avoid chasing and improve fill quality:

| Setup | OANDA Order Type | Time In Force | Rationale |
|-------|-----------------|---------------|-----------|
| `bos`, `bos_div`, `spring`, `upthrust`, `mid_bos` | **LIMIT** at `entry_price` | GFD | Enter at the confirmation close or better; if price runs without retesting, order expires |
| `box_break` | **STOP** at `entry_price` | GFD | Enter only if price confirms at or above the breakout close; protects against false breaks |
| Limit rejected (price already past level) | **MARKET** fallback | — | Logged in Railway console; fills at current market |

Pending orders (not yet filled at signal time) show as "⏳ LIMIT ORDER PENDING" or "⏳ STOP ORDER PENDING" in Telegram.

**`GFD` is valid for LIMIT and STOP orders only — never use it with MARKET orders** (OANDA returns HTTP 400 `TIME_IN_FORCE_INVALID`).

### TP / SL
- **TP1** @ 1:1 RR → close 50% + SL moves to breakeven
- **TP2** @ 1:3 RR → close remaining 50%
- **Trailing SL** after TP1: at 1.5R → move to 1R, then trail 0.5R behind peak

### Risk
- `$500` per trade (`RISK_PER_TRADE = 0.005`)
- Daily loss limit: `$4,000` | Weekly loss limit: `$10,000`
- One open position per instrument at a time

---

## Instruments

| Instrument | OANDA Execution | Telegram + Log only |
|-----------|:--------------:|:-------------------:|
| EURUSD, GBPUSD, USDJPY, EURNZD, NZDUSD, USDCAD | ✅ | — |
| XAUUSD, XAGUSD, US100, US30, US500, USOIL, BTCUSD | — | ✅ |

CFDs, metals, and indices are not on this OANDA demo account type. Do not add to `INSTRUMENT_MAP`.

USDCAD added 2026-07-21 — Entry C (expanded from GBPUSD-only) + Entry D active on it; paper-bot only at first, **added to the FTMO EA's instrument list 2026-07-31** (see `MT5 EA` section below) so the EA now trades the same 13 instruments as the paper bot. AUDUSD and GBPJPY were tested the same day and explicitly excluded from every entry model (C/D/B) in the Pine script — never added anywhere in this table, `INSTRUMENT_MAP`, or `PAPER_INSTRUMENT_CONFIG`.

### Micro Futures Mirroring

Micro futures (MNQ, MES, MYM, MGC, MCL) do not have their own signal generation. They previously ran a separate, less mature TradingView chart/script (the TopstepX/futures track) that frequently disagreed in direction with the proven v5 script — e.g. MNQ went long into a falling market that US100's script correctly read as short, 3 straight SL losses (found 2026-07-03).

As of `MICRO_MIRROR_MAP` in `server.py`, each micro instrument mirrors its parent CFD instrument's signal instead:

| Parent (signal source) | Micro (mirrored) |
|---|---|
| US100 | MNQ |
| US500 | MES |
| US30  | MYM |
| XAUUSD | MGC |
| USOIL | MCL |

- `webhook_paper()` **ignores** any webhook arriving directly for a micro symbol (`MICRO_MIRROR_TARGETS`) — those charts' alerts should be turned off in TradingView, but are ignored server-side as a backstop either way.
- When the parent's entry signal or lifecycle event (`tp1_hit`/`tp2_hit`/`sl_hit`) is processed, `handle_paper_signal`/`handle_paper_lifecycle` recurse once with a copy of the payload with `symbol`/`instrument` swapped to the micro symbol — same direction/entry/SL/TP/setup, independently sized via the micro's own `PAPER_INSTRUMENT_CONFIG` entry in `risk.py`, independently blocked by `db.has_open_trade()` per instrument.
- Mirrored trades' PNL reuses the parent's realized PNL dollar figure directly (both are risk-normalized to the same `$` target via `RISK_PER_TRADE`, so this is a good approximation, not an exact re-derivation from tick data).
- Mirrored trades post to the **same shared** `paper_state` account balance/daily/weekly PNL as every other instrument — this was a deliberate choice, not an oversight.

---

## Data Storage — Railway PostgreSQL

All persistent data lives in Railway PostgreSQL. `DATABASE_URL` is auto-injected.

| Table | Contents |
|-------|----------|
| `trades` | Full trade ledger — every entry, exit, PNL, OANDA trade ID |
| `bot_state` | Daily/weekly PNL, balance, win/loss counters (single row, id=1) |
| `signals` | Every incoming TradingView webhook — full pipeline trace |

**All DB operations go through `db.py`.** Never write directly to tables from other modules.

**Startup sequence (critical):** `db.init_db()` is called at the top of both `main.py` and `server.py` before `risk` is imported. `risk.py` loads state from DB at module level — tables must exist first.

**Stale trade cleanup:** On startup, `db.close_stale_non_forex_opens()` marks any OPEN record with no `oanda_trade_id` for a non-forex instrument as `UNKNOWN`. These are log-only trades whose lifecycle webhooks were never received.

`data/trades.db` (SQLite), `trades.json`, and `state.json` are legacy — no longer used.

---

## API Endpoints

| Endpoint | Method | Notes |
|----------|--------|-------|
| `/` | GET | Health — `{"status":"ok","strategy":"v5"}` |
| `/dashboard` | GET | Serves `dashboard.html` |
| `/state` | GET | Balance, PNL, open trades, per-model stats (A/B/C/D) |
| `/trades` | GET | Full trade ledger from PostgreSQL |
| `/scorecard` | GET | v7 stats per setup (range_rev, 4H box_break, mid_cont) since 2026-09-28 + this week: W/L, win %, avg R, PF, P&L |
| `/report` | GET | Daily monitor — sends Telegram summary; called by GitHub Actions cron at 7am CT |
| `/news` | GET | Yahoo Finance RSS (15-min cache) |
| `/calendar` | GET | ForexFactory calendar (1-hour cache) |
| `/webhook/paper` | POST | TradingView signal receiver — entries + lifecycle events |
| `/admin/reset` | POST | Full state reset — requires `PAPER_WEBHOOK_TOKEN` |
| `/admin/resolve-trade` | POST | Manually resolve a single trade stuck at `OPEN`/`UNKNOWN` — `{token, trade_id, result?, pnl?}`, requires `PAPER_WEBHOOK_TOKEN`. Added 2026-07-20 after a hard OANDA order failure left a trade permanently stuck (see Known Gaps) |
| `/latest-signal` | GET | Latest entry signal per instrument (13 non-micro instruments, same set as the paper bot), polled by the FTMO MT5 EA — see below. Disabled 2026-09-28 for a paper-only evaluation, **re-enabled 2026-10-02** (`EA_SIGNALS_ENABLED = True` in `server.py`) once the EA had v7 support. Set to False to stop FTMO entries |

---

## MT5 EA (FTMO account, added 2026-07-04)

`mt5_ea/FTMO_Signal_EA.mq5` polls `GET /latest-signal` and trades the same 13 instruments as the paper bot on the FTMO MT5 account (separate from the OANDA-demo paper account above — no shared state, no shared risk limits). Full spec/history in `MT5_EA_handoff.md` at repo root.

- **Entry-only polling.** The EA never polls for TP1/TP2/SL lifecycle events — exit management is 100% local, driven by the EA watching live broker price. This was a deliberate choice: Pine Script's lifecycle webhooks lag real price by up to 15 min (bar-close driven) and could be missed entirely if a poll cycle or the server has any hiccup, which is an acceptable risk for the paper account's PNL tracking but not for a real funded eval account.
- **Broker-side safety net:** every order sets SL = signal's `stop_loss` and TP = signal's `tp2` at placement time. Even if the EA process crashes, the position still has a hard floor and ceiling enforced by the broker.
- **While running**, the EA improves on that: closes 50% at TP1 + moves SL to breakeven, then trails (1.5R → lock 1R, then 0.5R behind peak) — matching the v5 strategy's documented TP/SL behavior, computed locally from live price, not from a server poll.
- **Position sizing** is broker-generic (uses `SYMBOL_TRADE_TICK_VALUE`/`SYMBOL_TRADE_TICK_SIZE`, not hardcoded pip values like `risk.py`) — works uniformly across forex/indices/metals/oil/crypto and scales to whatever the live FTMO account balance actually is. `InpRiskPercent` input, default 0.5% (matches the paper bot's $500/$100K convention).
- **Signal tracking is local-only** (MT5 `GlobalVariable`, last-seen `signal_id` per instrument) — server stays stateless, no "consumed" endpoint.
- **Assumes a Hedging account** (not Netting) — the code relies on the filled order's ticket carrying through to the resulting position for per-ticket state (TP1 price, phase, trailing peak, stored as `GlobalVariable`s keyed by ticket). Confirm FTMO account `600063135` is in Hedge mode before running live (still an open item — see Known Gaps).
- **Setup required before running:** whitelist the Railway URL under Tools > Options > Expert Advisors > Allow WebRequest; edit the `InpSymbolMap_*` inputs to match this specific broker's actual Market Watch symbol names (may differ from the bot's names, e.g. `US100` vs `US100.cash`).
- Micro futures (MNQ/MES/MYM/MGC/MCL) are intentionally excluded — same reasoning as the paper bot's mirroring, no point double-trading the same underlying signal.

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
| Signal detection | TradingView 15M bar close | ✅ Fully automated |
| Webhook delivery | TradingView alert fires | ✅ Fully automated |
| Risk check + sizing | Every incoming signal | ✅ Fully automated |
| OANDA order placement | Signal approved | ✅ Fully automated |
| TP1/TP2/SL management | TradingView lifecycle alert | ✅ Fully automated |
| Telegram notifications | Every trade event | ✅ Fully automated |
| Daily PNL reset | Midnight CT (scheduler) | ✅ Fully automated |
| Weekly PNL reset | Monday midnight CT | ✅ Fully automated |
| Weekly summary | Friday 3:50pm CT (scheduler) | ✅ Fully automated |
| v7 scorecard (Telegram) | Friday 4:00pm CT (scheduler, `main.py`) | ✅ Fully automated |
| Daily monitor report | 7am CT (GitHub Actions cron) | ✅ Fully automated |
| Database persistence | Every trade / state change | ✅ Fully automated |
| Code deployment | git push to paper-trading | ✅ Fully automated |
| Prop firm trade entry | FTMO/Apex have no API | ⚠️ Manual — always |
| TradingView alert setup | When Pine Script is updated | ⚠️ Manual — one-time per update |

---

## Pine Script Setup (TradingView)

- **Active script:** `pine_script_paper_v7.pine` (v5 retired 2026-09-28)
- **Chart timeframe:** 1H on all instruments (v7, since 2026-10-02)
- **Alert condition:** "Any alert() function call" — Once Per Bar Close
- **Webhook URL:** `https://tradingbot-production-1e5a.up.railway.app/webhook/paper`
- **Token input:** must match `PAPER_WEBHOOK_TOKEN` Railway env var
- **Active charts (13):** EURUSD, GBPUSD, USDJPY, EURNZD, NZDUSD, XAUUSD, XAGUSD, US100, US30, US500, USOIL, BTCUSD, USDCAD (USDCAD alert added 2026-07-21; now on both the paper bot and the FTMO EA as of 2026-07-31)

When updating Pine Script: reload on all 13 charts and recreate alerts.

---

## Deploy Timing Warning

Every push to `paper-trading` triggers a Railway redeploy (~2 min downtime). TradingView does **not** retry missed webhooks. Any TP1/TP2/SL lifecycle webhook for a non-forex trade (US100, US500, US30, USOIL, XAUUSD, XAGUSD, BTCUSD) that fires during the restart window is permanently lost — the trade will eventually be marked UNKNOWN.

**Avoid pushing to `paper-trading` during active trading hours when non-forex positions may be open:**
- US indices (US100, US500, US30): 9:30am–4:00pm CT
- Gold/Silver/Oil: nearly 24/7 — push during low-volatility hours (e.g. 5–6pm CT)
- Bitcoin: 24/7 — push during overnight CT hours if possible

Forex trades are unaffected (OANDA manages their TP/SL independently of webhooks).

---

## Critical Constraints — Do Not Violate

1. **Never reset `mid_crosses` in expansion or `range_broken` blocks.** Causes perpetual 0 on volatile instruments. Counter only resets on chart load. (Lesson: v4 Jun 9 2026 — three debugging iterations.)

2. **Spring/Upthrust zone uses `range_high[1]` / `range_low[1]`** (prior bar). On live bars, `request.security` immediately incorporates the current bar's wick — using current bar causes signals to never fire live.

3. **OANDA forex pairs only.** `INSTRUMENT_MAP` in `oanda.py` contains 5 forex pairs. Non-forex → Telegram + log only, never reaches `place_order()`.

4. **`request.get_json(force=True, silent=True)`** in webhook handler. TradingView does not always send `Content-Type: application/json` — using `request.json` causes silent 415 failures.

5. **`db.init_db()` before `from risk import ...`** in both `main.py` and `server.py`. Risk loads state from DB at module level — order matters.

6. **`db.py` is the only DB interface.** All reads/writes go through it. Never use raw psycopg2 calls in other modules.

7. **Position sizing outputs integer units for forex.** `_UNITS_PER_LOT` in `oanda.py` is `1` for all pairs — do not change it.

8. **Telegram `parse_mode` is HTML.** All `send_telegram()` calls must use HTML formatting (`<b>`, `<code>`) not Markdown (`*`, `` ` ``).

---

## Telegram Mascot

All Telegram messages are prefixed with `🩷👑🤖👑🩷` — intentional (daughter's crowned robot design). Do not remove it.

---

## Known Gaps / What's Next

- **Entry D in `model_stats`** — `/state` maps `"mid_bos"` → model D now, but dashboard HTML analytics `setupToModel` may still need updating
- **`logger.py`** — legacy SQLite file, not wired in; candidate for removal or full PostgreSQL migration
- **No automatic cleanup for stuck forex trades** — `close_stale_non_forex_opens()`/`delete_stale_non_forex_opens()` in `db.py` are both explicitly scoped to non-forex only. A forex trade stuck at `OPEN` (whether from an unfilled GFD limit that never expires, or — fixed 2026-07-20 for this one specific trigger — a hard OANDA order-placement failure, which now logs `"FAILED"` instead) has no automatic timeout and will permanently block `db.has_open_trade()` for that instrument until manually cleared via `POST /admin/resolve-trade`. The GFD-limit-expiry trigger is still open; only the order-failure trigger is fixed.
