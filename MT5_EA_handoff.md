# MT5 EA Integration — Handoff (July 3, 2026)

> **Outdated (2026-12-19):** the bot now trades only Higher Low and Box Break longs. See `CLAUDE.md`. What follows describes the old v5 bot.

## Context
Building an MQL5 Expert Advisor that polls the existing Railway trading bot for
signals and executes trades on the FTMO MT5 account (OANDA partnership). This
picks up from a claude.ai chat session — full troubleshooting/setup history is
there if needed, but the essentials are below.

---

## MT5 Desktop Login Issue — RESOLVED (root cause identified)

- Home PCs (all of them) fail to connect MT5 desktop to FTMO's
  `OANDA-Prop Trader` server with error `'600063135': no connection to
  OANDA-Prop Trader`, while MT5 web/mobile both work fine.
- Confirmed via a throwaway Azure Windows VM (East US) that MT5 desktop
  connects cleanly from a clean cloud environment — login, master password,
  and FTMO's server side are all fine.
- **Root cause: home network/AT&T gateway level block**, not FTMO or
  credentials. Leading suspects: AT&T ActiveArmor, or the gateway's
  "Firewall Advanced" / "Packet Filter" settings (both currently `On` per
  the gateway's Firewall Status page).
- **Still TODO:** get the AT&T BGW210-700 Device Access Code (printed on a
  sticker on the physical router, IP `192.168.1.254`) to actually open
  Firewall Advanced / Packet Filter and test disabling them, then retry
  MT5 desktop login on a home PC.
- Until that's resolved, MT5 desktop + EA development for Track 1 can
  continue on a cloud VM / eventual VPS (AccuWeb ~$8/mo or MyForexVPS
  Silver ~$12/mo were the budget options previously discussed) rather than
  a home PC.

## MT5 Setup State (on the test Azure VM)

- FTMO account `600063135`, server `OANDA-Prop Trader`, connects
  successfully — confirmed logged in and streaming live prices.
- Note: this test session showed **"Hedge"** mode in the title bar, while
  an earlier home-PC screenshot showed **"Netting"** — **needs verification**
  this is the same real evaluation account and not a different demo,
  before building EA logic that assumes one netting/hedging behavior.
- `Tools > Options > Expert Advisors > Allow WebRequest for listed URL` —
  added `https://tradingbot-production-1e5a.up.railway.app`.
- **Still TODO:** enable the **Algo Trading** toggle in the MT5 toolbar
  (was not yet confirmed on before the session ended).

---

## CRITICAL ARCHITECTURE FINDING — blocks EA build until addressed

Reviewed the existing `trading_bot` repo's `CLAUDE.md` and `README.md`.
The current system is a **paper-trading POC**, not designed for EA polling:

```
TradingView (Pine Script v5, 15M bars)
      │ POST /webhook/paper
      ▼
Railway Flask bot (server.py) ──► OANDA Demo API (executes directly)
      └──► Telegram notifications
```

- The bot is a **receiver + direct executor**, not a signal store an
  external client can poll.
- Docs explicitly state: *"Prop firm trades are placed manually using the
  bot's signals as confirmation"* — automation via EA was never part of
  the original design.
- **There is no existing endpoint an MT5 EA can poll** for a
  buy/sell/hold signal. Existing endpoints are: `/`, `/dashboard`,
  `/state`, `/trades`, `/report`, `/news`, `/calendar`,
  `POST /webhook/paper`, `POST /admin/reset` — none fit the EA's need.

### Next build step
Add a new endpoint (proposed: `GET /latest-signal`) to `server.py` +
`db.py` that:
1. Stores/exposes the most recent TradingView webhook signal
   (already arriving at `/webhook/paper`) in EA-parseable JSON, e.g.:
   ```json
   {
     "symbol": "EURUSD",
     "direction": "LONG",
     "setup": "bos",
     "entry_price": 1.08500,
     "stop_loss": 1.08200,
     "tp1": 1.08800,
     "tp2": 1.09100,
     "signal_id": "...",
     "timestamp": "..."
   }
   ```
2. Includes a way for the EA to mark a signal "consumed" (or a
   monotonic `signal_id`/timestamp the EA tracks locally) so it doesn't
   re-trade the same signal on every poll.
3. Should follow existing repo conventions — all DB reads/writes go
   through `db.py` only (per `CLAUDE.md` constraint #6), and respect the
   OANDA-only `INSTRUMENT_MAP` forex-pair constraint noted in the docs
   (constraint #3) — though note the EA will trade a **different account
   entirely** (FTMO via MT5), so this may warrant its own signal table or
   at minimum should not be conflated with OANDA-demo trade state.

### Open design questions for next session
- Does `/latest-signal` return *all* instruments' latest signals, or does
  the EA need to filter by symbol itself (since MT5/FTMO will likely only
  trade a subset, not all 12 TradingView charts)?
- Netting vs. Hedge mode on the real FTMO account (needs confirming) —
  affects how the EA should size/manage positions when a new signal
  arrives while a position is already open.
- Daily/weekly risk limits in `risk.py` ($500/trade, $4k daily, $10k
  weekly) are calibrated for the $100k OANDA demo account — FTMO's real
  eval account has different sizing/rules and will need separate
  position-sizing logic in the EA itself, not inherited from `risk.py`.

---

## Parallel Track (TopstepX / futures) — unaffected by this session
No changes this session. Still pending: daily loss guardrail logic and
MGC vs MNQ instrument decision. See prior memory for full details.
