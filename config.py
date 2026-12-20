import os
from dotenv import load_dotenv

load_dotenv()

# ── Telegram ──────────────────────────────────────────────
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
TELEGRAM_CHAT_ID   = os.getenv("TELEGRAM_CHAT_ID")

# ── Anthropic ─────────────────────────────────────────────
ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY")
CLAUDE_MODEL      = "claude-sonnet-4-20250514"

# ── Paper Trading ─────────────────────────────────────────
PAPER_WEBHOOK_TOKEN = os.getenv("PAPER_WEBHOOK_TOKEN")
PAPER_ACCOUNT_SIZE  = float(os.getenv("PAPER_ACCOUNT_SIZE", "100000"))

# ── OANDA ─────────────────────────────────────────────────
OANDA_API_TOKEN  = os.getenv("OANDA_API_TOKEN")
OANDA_ACCOUNT_ID = os.getenv("OANDA_ACCOUNT_ID")
OANDA_BASE_URL   = os.getenv("OANDA_BASE_URL", "https://api-fxpractice.oanda.com")

# ── PickMyTrade (Apex Trader Funding via Tradovate) ────────
# Separate real-money account -- no shared state with risk.py/paper_state.
PICKMYTRADE_TOKEN      = os.getenv("PICKMYTRADE_TOKEN", "")
PICKMYTRADE_ACCOUNT_ID = os.getenv("PICKMYTRADE_ACCOUNT_ID", "")

# ── Risk ──────────────────────────────────────────────────
RISK_PER_TRADE = 0.005   # 0.5% per trade ($500 on $100k)

# ── Strategy (pine_script_2027.pine), replaced v7 on 2026-12-19 ──
STRATEGY_START = "2026-12-20"   # dashboard and scorecard count trades from here
# setup -> markets it may trade. Longs only, RISK_PER_TRADE each. One open trade
# per setup and market, so a market on both lists can hold two trades.
LONG_SETUPS = {
    "hl_long": {   # Higher Low
        "USDCAD", "XAUUSD", "NZDUSD", "GBPJPY", "BTCUSD", "EURJPY", "EURNZD",
        "GBPUSD", "US30", "USOIL", "USDJPY", "US500", "XAGUSD", "US100",
    },
    "box_long": {  # Box Break
        "US100", "US500", "US30", "XAUUSD", "XAGUSD", "BTCUSD", "USDJPY", "GBPUSD",
    },
}

# ── Loss levels flagged in the daily report ───────────────
MAX_DAILY_LOSS  = 4000.0  # $4,000 daily loss (4% of $100k)
MAX_WEEKLY_LOSS = 10000.0  # $10,000 weekly loss (10% of $100k)

# ── Stale OPEN cleanup ─────────────────────────────────────
# Trades can stay open 1440 1H bars (~60 trading days, ~85 calendar days), so a
# row is only stale once it is older than that.
STALE_OPEN_HOURS = 100 * 24
