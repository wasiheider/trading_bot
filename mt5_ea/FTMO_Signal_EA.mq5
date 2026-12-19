//+------------------------------------------------------------------+
//| FTMO_Signal_EA.mq5                                                |
//|                                                                    |
//| Polls the trading_bot Railway server's GET /latest-signal for     |
//| entry signals (13 non-micro instruments, same set as the paper    |
//| bot) and trades them on the FTMO MT5 account.                     |
//|                                                                    |
//| Exit management is entirely local, driven by live broker price:   |
//|   - At entry: SL = signal stop_loss, TP = signal tp2 (broker-side |
//|     safety net for both floor and ceiling, works even if this EA  |
//|     is not running).                                              |
//|   - While running: at TP1, close 50%. Since v7 (2026-09-28) the   |
//|     SL stays at the original stop after TP1 -- breakeven move and |
//|     trailing are off by default (InpBreakevenAtTP1/InpTrailEnabled).|
//|   - No dependency on the server after the entry signal arrives.   |
//|                                                                    |
//| v7 (2026-10-02): range_rev is ALSO single-target -- Pine sends the |
//| 1:3 TP as "tp1" with no "tp2", plus sl_lock_trigger / sl_lock_to.  |
//| Broker TP = tp1. Once live price reaches the trigger (1:2), the EA |
//| moves the SL to the lock level (1:1) once -- see ManageSlLocks().  |
//| Lock levels are stored as R-multiples so they stay right even when |
//| the entry falls back to a market order at a different price.       |
//| mid_cont keeps two targets (50% at tp1, rest at tp2, SL unmoved).  |
//|                                                                    |
//| 2026-10-17: range_rev with a "tp2" (opposite range extreme) closes |
//| tp1_close_pct (90%) at tp1 (1:3), broker TP = tp2 for the runner,  |
//| and the runner's SL sits at the 1:1 lock after TP1. A range_rev   |
//| signal without tp2 stays single-target at tp1.                     |
//|                                                                    |
//| EXCEPTION -- box_break (Entry E) signals are single-target: Pine  |
//| never sends a tp2 for them (s_tp2 := na, full close at tp1, no    |
//| partial/trail split). Broker TP is set to tp1 directly and no     |
//| local tp1-partial-close bookkeeping is registered for these       |
//| trades -- the broker's own TP order handles the full exit.        |
//| (Bug found live 2026-09-17: USOIL box_break short -- JsonNum()    |
//| returns 0 for the absent "tp2" key, which the old code then used  |
//| as a real price, producing an invalid negative TP on the market-  |
//| order fallback and, more importantly, mismanaging every box_break |
//| trade that *did* get placed as if it were a two-target trade.)    |
//|                                                                    |
//| If the pending (limit/stop) entry order is rejected -- typically  |
//| because price already ran past the level between signal detection |
//| and order placement (poll delay + request round-trip) -- falls    |
//| back to an immediate market order with the same SL/TP, matching   |
//| oanda.py's existing fallback for the paper bot. Confirmed live     |
//| 2026-07-05: a SellLimit on US500.sim was rejected [invalid price]  |
//| with no fallback before this fix was added.                       |
//|                                                                    |
//| Drawdown guardrail (independent of and tighter than FTMO's real   |
//| $500 daily / $1,000 overall limits on this $10K eval account, for |
//| this first live run): blocks new entries and force-closes every   |
//| EA position/order the moment daily loss hits $250 or overall loss |
//| hits $500, then halts permanently until manually restarted.       |
//|                                                                    |
//| SETUP REQUIRED before running:                                    |
//|   1. Tools > Options > Expert Advisors > "Allow WebRequest for    |
//|      listed URL" -> add the Railway URL (see InpServerURL).       |
//|   2. InpSymbolMap_* inputs default to the ".sim" suffix used on   |
//|      the FTMO eval account (confirmed 2026-07-04). Re-check these |
//|      if running on a different account/broker where names differ.|
//|   3. Confirmed on a HEDGING account (each filled order creates a  |
//|      new, independently-tracked position) -- FTMO account 600063135|
//|      verified in Hedge mode 2026-07-04. Re-verify if switching     |
//|      accounts.                                                     |
//+------------------------------------------------------------------+
#include <Trade\Trade.mqh>

input string InpServerURL      = "https://tradingbot-production-1e5a.up.railway.app/latest-signal";
input int    InpPollSeconds    = 30;
input double InpRiskPercent    = 0.5;       // % of account balance risked per trade, every symbol except US100/US500 ($50 on a $10K account)
input double InpRiskPercentIndex = 1.0;     // % risked on US100 and US500 (user 2026-12-19: at 0.5% the min lot skipped their wide-stop reversals)
input int    InpMagicNumber    = 20260704;
input int    InpMaxSlippagePts = 20;
input int    InpPendingExpiryMinutes = 30;  // pending LIMIT/STOP orders cancel if unfilled this long (was end-of-day; late fills on a stale price context were diverging badly from paper's modeled entry -- see 2026-09-11 analysis)

// FTMO $10K eval account drawdown guardrail -- deliberately tighter than the
// account's real limits ($500 daily / $1,000 overall) for this first live
// run. On breach: all EA positions/pending orders are force-closed and the
// EA halts permanently (requires manual restart to resume).
input double InpDailyLossLimit   = 250;   // USD, resets each trading day
input double InpOverallLossLimit = 500;   // USD, from account inception balance
input int    InpDailyResetHourServer = 22; // server-time hour for 6pm ET/5pm CT daily reset (server clock confirmed ~= UTC 2026-07-04; this is 22 during US daylight time, shifts to 23 if the broker server doesn't observe US DST when it ends)

// Broker symbol name overrides -- FTMO eval account uses a ".sim" suffix on
// every symbol (confirmed 2026-07-04). If this changes on a funded/live
// account, edit these back to match Market Watch.
input string InpSymbolMap_EURUSD = "EURUSD.sim";
input string InpSymbolMap_GBPUSD = "GBPUSD.sim";
input string InpSymbolMap_USDJPY = "USDJPY.sim";
input string InpSymbolMap_EURNZD = "EURNZD.sim";
input string InpSymbolMap_NZDUSD = "NZDUSD.sim";
input string InpSymbolMap_USDCAD = "USDCAD.sim";
input string InpSymbolMap_XAUUSD = "XAUUSD.sim";
input string InpSymbolMap_XAGUSD = "XAGUSD.sim";
input string InpSymbolMap_US100  = "US100.sim";
input string InpSymbolMap_US30   = "US30.sim";
input string InpSymbolMap_US500  = "US500.sim";
input string InpSymbolMap_USOIL  = "USOIL.sim";
input string InpSymbolMap_BTCUSD = "BTCUSD.sim";

// v7 (2026-09-28): SL stays at the original stop after TP1, matching the
// paper strategy -- both off by default, kept as toggles for rollback to v5.
input bool   InpBreakevenAtTP1 = false;
input bool   InpTrailEnabled   = false;

// Trailing rule (only when InpTrailEnabled): SL stays at breakeven until peak
// reaches 1.5R, only then locks to 1R and trails 0.5R behind peak from there.
input double InpTrailArmR   = 1.5;
input double InpTrailGapR   = 0.5;

// v7 time exit (2026-10-08): close any EA position still open this many H1
// bars after it filled, every setup -- matches the Pine script's max_hold_bars
// so FTMO doesn't keep holding a trade the paper strategy already closed. 0 = off.
input int    InpMaxHoldBars = 1440;  // ~60 trading days of H1 bars (user 2026-10-18: caps swap costs + smaller drawdown; 3-yr replay +21.4R, DD -13.1R). 0 = off

// Min-lot tolerance (2026-10-08, user call): when the risk-sized lot rounds
// below the broker minimum, still take the trade at the minimum lot if that
// risks no more than this % over the budget (US100 0.1-lot min skipped a
// $50.34-risk signal vs a $49.17 budget). Anything further over is skipped.
input double InpMinLotOveragePct = 10.0;

CTrade trade;

#define BOT_SYMBOL_COUNT 13
string BotSymbols[BOT_SYMBOL_COUNT] = {
   "EURUSD", "GBPUSD", "USDJPY", "EURNZD", "NZDUSD", "USDCAD",
   "XAUUSD", "XAGUSD", "US100", "US30", "US500", "USOIL", "BTCUSD"
};

//+------------------------------------------------------------------+
string BrokerSymbolFor(string botSymbol)
  {
   if(botSymbol == "EURUSD") return InpSymbolMap_EURUSD;
   if(botSymbol == "GBPUSD") return InpSymbolMap_GBPUSD;
   if(botSymbol == "USDJPY") return InpSymbolMap_USDJPY;
   if(botSymbol == "EURNZD") return InpSymbolMap_EURNZD;
   if(botSymbol == "NZDUSD") return InpSymbolMap_NZDUSD;
   if(botSymbol == "USDCAD") return InpSymbolMap_USDCAD;
   if(botSymbol == "XAUUSD") return InpSymbolMap_XAUUSD;
   if(botSymbol == "XAGUSD") return InpSymbolMap_XAGUSD;
   if(botSymbol == "US100")  return InpSymbolMap_US100;
   if(botSymbol == "US30")   return InpSymbolMap_US30;
   if(botSymbol == "US500")  return InpSymbolMap_US500;
   if(botSymbol == "USOIL")  return InpSymbolMap_USOIL;
   if(botSymbol == "BTCUSD") return InpSymbolMap_BTCUSD;
   return botSymbol;
  }

//+------------------------------------------------------------------+
//| Minimal JSON extraction -- schema is fixed/known (this server's   |
//| own response shape), so hand-rolled parsing is fine here.         |
//+------------------------------------------------------------------+
string ExtractSymbolBlock(string json, string symbol)
  {
   string key = "\"" + symbol + "\":";
   int pos = StringFind(json, key);
   if(pos < 0) return "";
   int i = pos + StringLen(key);
   int len = StringLen(json);
   while(i < len && StringGetCharacter(json, i) == ' ') i++;
   if(i >= len || StringGetCharacter(json, i) != '{') return ""; // null or missing
   int depth = 0, start = i, endPos = -1;
   for(; i < len; i++)
     {
      ushort c = StringGetCharacter(json, i);
      if(c == '{') depth++;
      else if(c == '}')
        {
         depth--;
         if(depth == 0) { endPos = i; break; }
        }
     }
   if(endPos < 0) return "";
   return StringSubstr(json, start, endPos - start + 1);
  }

string JsonStr(string block, string key)
  {
   string k = "\"" + key + "\":\"";
   int pos = StringFind(block, k);
   if(pos < 0) return "";
   int start = pos + StringLen(k);
   int endPos = StringFind(block, "\"", start);
   if(endPos < 0) return "";
   return StringSubstr(block, start, endPos - start);
  }

double JsonNum(string block, string key)
  {
   string k = "\"" + key + "\":";
   int pos = StringFind(block, k);
   if(pos < 0) return 0;
   int start = pos + StringLen(k);
   int len = StringLen(block);
   int i = start;
   while(i < len)
     {
      ushort c = StringGetCharacter(block, i);
      if((c >= '0' && c <= '9') || c == '-' || c == '.') i++;
      else break;
     }
   return StringToDouble(StringSubstr(block, start, i - start));
  }

long JsonInt(string block, string key) { return (long)JsonNum(block, key); }

//+------------------------------------------------------------------+
//| Last-seen signal ID per symbol -- persisted via GlobalVariables   |
//| (terminal-scoped, survives EA restarts).                          |
//+------------------------------------------------------------------+
long GetLastSeenId(string botSymbol)
  {
   string key = "ftmo_ea_lastid_" + botSymbol;
   if(GlobalVariableCheck(key)) return (long)GlobalVariableGet(key);
   return 0;
  }

void SetLastSeenId(string botSymbol, long id)
  {
   GlobalVariableSet("ftmo_ea_lastid_" + botSymbol, (double)id);
  }

//+------------------------------------------------------------------+
//| Drawdown guardrail -- daily and overall loss limits, independent   |
//| of and tighter than FTMO's actual account rules for this first    |
//| live run. Equity-based (includes floating PNL), checked every     |
//| timer tick, before anything else runs.                             |
//+------------------------------------------------------------------+
bool IsHalted()
  {
   return GlobalVariableCheck("ftmo_ea_halted") && GlobalVariableGet("ftmo_ea_halted") == 1;
  }

void CheckDailyReset()
  {
   MqlDateTime t;
   TimeToStruct(TimeCurrent(), t);
   int todayMarker = t.year * 1000 + t.day_of_year;
   int tradingDayMarker = (t.hour < InpDailyResetHourServer) ? todayMarker - 1 : todayMarker;

   int lastMarker = GlobalVariableCheck("ftmo_ea_trading_day") ? (int)GlobalVariableGet("ftmo_ea_trading_day") : -1;
   if(tradingDayMarker != lastMarker)
     {
      GlobalVariableSet("ftmo_ea_trading_day", tradingDayMarker);
      GlobalVariableSet("ftmo_ea_daily_start_equity", AccountInfoDouble(ACCOUNT_EQUITY));
      Print("New trading day (marker=", tradingDayMarker, "), daily start equity=", AccountInfoDouble(ACCOUNT_EQUITY));
     }
  }

bool DrawdownBreached()
  {
   double equity = AccountInfoDouble(ACCOUNT_EQUITY);

   double dailyStart = GlobalVariableCheck("ftmo_ea_daily_start_equity")
                        ? GlobalVariableGet("ftmo_ea_daily_start_equity") : equity;
   double dailyLoss = dailyStart - equity;
   if(dailyLoss >= InpDailyLossLimit)
     {
      Print("*** DAILY LOSS LIMIT BREACHED: $", dailyLoss, " >= $", InpDailyLossLimit, " ***");
      return true;
     }

   if(!GlobalVariableCheck("ftmo_ea_start_balance"))
      GlobalVariableSet("ftmo_ea_start_balance", AccountInfoDouble(ACCOUNT_BALANCE));
   double overallStart = GlobalVariableGet("ftmo_ea_start_balance");
   double overallLoss = overallStart - equity;
   if(overallLoss >= InpOverallLossLimit)
     {
      Print("*** OVERALL LOSS LIMIT BREACHED: $", overallLoss, " >= $", InpOverallLossLimit, " ***");
      return true;
     }

   return false;
  }

void CloseAllAndHalt()
  {
   for(int i = PositionsTotal() - 1; i >= 0; i--)
     {
      ulong ticket = PositionGetTicket(i);
      if(PositionSelectByTicket(ticket) && PositionGetInteger(POSITION_MAGIC) == InpMagicNumber)
         trade.PositionClose(ticket);
     }
   for(int i = OrdersTotal() - 1; i >= 0; i--)
     {
      ulong ticket = OrderGetTicket(i);
      if(OrderSelect(ticket) && OrderGetInteger(ORDER_MAGIC) == InpMagicNumber)
         trade.OrderDelete(ticket);
     }
   GlobalVariableSet("ftmo_ea_halted", 1);
   Print("=== DRAWDOWN LIMIT BREACHED: ALL POSITIONS/ORDERS CLOSED, EA HALTED. Manual restart required. ===");
  }

//+------------------------------------------------------------------+
int OnInit()
  {
   EventSetTimer(InpPollSeconds);
   Print("FTMO_Signal_EA initialized. Polling ", InpServerURL, " every ", InpPollSeconds, "s.");
   Print("Reminder: URL must be whitelisted under Tools > Options > Expert Advisors > Allow WebRequest.");
   if(IsHalted())
      Print("*** EA IS HALTED from a prior drawdown breach. Remove and re-add the EA (or reset ftmo_ea_halted global variable) to resume. ***");
   return(INIT_SUCCEEDED);
  }

void OnDeinit(const int reason) { EventKillTimer(); }

void OnTimer()
  {
   if(IsHalted()) return; // permanently stopped after a breach -- requires manual intervention

   CheckDailyReset();
   if(DrawdownBreached())
     {
      CloseAllAndHalt();
      return;
     }

   PollSignals();
   ManageOpenPositions();
   ManageSlLocks();
   ManageTimeExits();
  }

//+------------------------------------------------------------------+
//| Poll the server and act on any new signal per instrument          |
//+------------------------------------------------------------------+
void PollSignals()
  {
   string headers = "";
   char post[];
   char result[];
   string resultHeaders;
   ResetLastError();
   int res = WebRequest("GET", InpServerURL, headers, 5000, post, result, resultHeaders);
   if(res == -1)
     {
      Print("WebRequest failed, error ", GetLastError(),
            " -- is the URL whitelisted in Tools > Options > Expert Advisors?");
      return;
     }
   if(res != 200)
     {
      Print("Server returned HTTP ", res);
      return;
     }
   string json = CharArrayToString(result);

   for(int s = 0; s < BOT_SYMBOL_COUNT; s++)
     {
      string botSymbol = BotSymbols[s];
      string block = ExtractSymbolBlock(json, botSymbol);
      if(block == "") continue; // null / no recent signal

      long signalId = JsonInt(block, "signal_id");
      if(signalId <= GetLastSeenId(botSymbol)) continue; // already handled

      SetLastSeenId(botSymbol, signalId); // mark seen immediately, even if entry fails below
      TryEnter(botSymbol, block);
     }
  }

//+------------------------------------------------------------------+
//| Attempt to place an entry for a new signal                        |
//+------------------------------------------------------------------+
void TryEnter(string botSymbol, string block)
  {
   string brokerSymbol = BrokerSymbolFor(botSymbol);
   if(!SymbolSelect(brokerSymbol, true))
     {
      Print("Cannot select symbol ", brokerSymbol, " (bot symbol ", botSymbol,
            ") -- check InpSymbolMap_* inputs match your broker's Market Watch names.");
      return;
     }

   if(HasOpenExposure(brokerSymbol))
     {
      Print("Skipping ", botSymbol, " (", brokerSymbol, "): exposure already open -- one position/pending order per instrument.");
      return;
     }

   string direction = JsonStr(block, "direction");
   string setup      = JsonStr(block, "setup");
   double entryPrice = JsonNum(block, "entry_price");
   double stopLoss   = JsonNum(block, "stop_loss");
   double tp1        = JsonNum(block, "tp1");
   double tp2        = JsonNum(block, "tp2");
   if(entryPrice <= 0 || stopLoss <= 0 || tp1 <= 0) { Print("Bad signal data for ", botSymbol); return; }

   bool isLong = (direction == "LONG");
   double slDistance = MathAbs(entryPrice - stopLoss);
   if(slDistance <= 0) { Print("Zero SL distance for ", botSymbol); return; }

   // box_break and v7 range_rev are single-target (Pine sends no tp2) -- use
   // tp1 as the real, only take-profit rather than the phantom 0 JsonNum()
   // returns for the missing "tp2" key. Any signal without a tp2 is treated
   // the same way as a safety net.
   bool isBoxBreak     = (setup == "box_break");
   bool isSingleTarget = isBoxBreak || tp2 <= 0;
   double orderTP      = isSingleTarget ? tp1 : tp2;

   double lots = ComputeLotSize(botSymbol, brokerSymbol, slDistance, setup);
   if(lots <= 0) { Print("Computed zero lot size for ", botSymbol); return; }

   int digits = (int)SymbolInfoInteger(brokerSymbol, SYMBOL_DIGITS);
   entryPrice = NormalizeDouble(entryPrice, digits);
   stopLoss   = NormalizeDouble(stopLoss, digits);
   orderTP    = NormalizeDouble(orderTP, digits);

   datetime expiration = TimeCurrent() + InpPendingExpiryMinutes * 60;
   string comment = "ftmo_ea_" + setup;
   trade.SetExpertMagicNumber(InpMagicNumber);
   trade.SetDeviationInPoints(InpMaxSlippagePts);

   bool ok;
   if(isBoxBreak)
      ok = isLong
         ? trade.BuyStop(lots, entryPrice, brokerSymbol, stopLoss, orderTP, ORDER_TIME_SPECIFIED, expiration, comment)
         : trade.SellStop(lots, entryPrice, brokerSymbol, stopLoss, orderTP, ORDER_TIME_SPECIFIED, expiration, comment);
   else
      ok = isLong
         ? trade.BuyLimit(lots, entryPrice, brokerSymbol, stopLoss, orderTP, ORDER_TIME_SPECIFIED, expiration, comment)
         : trade.SellLimit(lots, entryPrice, brokerSymbol, stopLoss, orderTP, ORDER_TIME_SPECIFIED, expiration, comment);

   if(!ok)
     {
      // Pending order rejected -- most likely price already ran past the level
      // by the time this executed (signal detected -> poll delay -> request
      // round-trip). Same fallback oanda.py already uses for the paper bot:
      // retry immediately as a market order.
      //
      // Re-anchor SL/TP to the CURRENT market price rather than reusing the
      // original (now-stale) absolute levels -- if price ran far enough to
      // reject the pending order, the original orderTP can end up on the
      // wrong side of the new fill price, which MT5 rejects as [Invalid
      // stops] (found live, 2026-07-23: US500 SellLimit rejected [Invalid
      // price], market fallback then rejected [Invalid stops] using the
      // stale tp2). Preserve the original risk distance and reward distance
      // so position sizing (computed from slDistance) and R:R stay correct.
      Print("Pending order failed for ", botSymbol, ": ", trade.ResultRetcodeDescription(),
            " -- falling back to market order.");
      double tpDistance   = MathAbs(orderTP - entryPrice);
      double currentPrice = isLong
         ? SymbolInfoDouble(brokerSymbol, SYMBOL_ASK)
         : SymbolInfoDouble(brokerSymbol, SYMBOL_BID);
      double marketSL = NormalizeDouble(isLong ? currentPrice - slDistance : currentPrice + slDistance, digits);
      double marketTP = NormalizeDouble(isLong ? currentPrice + tpDistance : currentPrice - tpDistance, digits);
      ok = isLong
         ? trade.Buy(lots, brokerSymbol, 0, marketSL, marketTP, comment)
         : trade.Sell(lots, brokerSymbol, 0, marketSL, marketTP, comment);
      if(!ok)
        {
         Print("Market order fallback also failed for ", botSymbol, ": ", trade.ResultRetcodeDescription());
         return;
        }
     }

   ulong orderTicket = trade.ResultOrder();
   if(!isSingleTarget)
     {
      GlobalVariableSet("ftmo_ea_tp1_" + (string)orderTicket, tp1);
      // range_rev runner (2026-10-17): close tp1_close_pct at TP1, runner SL at the 1:1 lock.
      if(setup == "range_rev")
        {
         double pct = JsonNum(block, "tp1_close_pct");
         GlobalVariableSet("ftmo_ea_tp1pct_" + (string)orderTicket, pct > 0 ? pct / 100.0 : 0.9);
        }
     }
   // v7 range_rev SL lock, stored as R-multiples of the signal's own risk.
   if(setup == "range_rev")
     {
      double lockTrig = JsonNum(block, "sl_lock_trigger");
      double lockTo   = JsonNum(block, "sl_lock_to");
      if(lockTrig > 0 && lockTo > 0)
        {
         GlobalVariableSet("ftmo_ea_locktrig_" + (string)orderTicket, MathAbs(lockTrig - JsonNum(block, "entry_price")) / slDistance);
         GlobalVariableSet("ftmo_ea_lockto_"   + (string)orderTicket, MathAbs(lockTo   - JsonNum(block, "entry_price")) / slDistance);
        }
     }
   // box_break: no tp1-partial GlobalVariable registered -- ManageOpenPositions()
   // skips any ticket without one (see its GlobalVariableCheck(tp1Key) guard), so
   // the broker's own TP order (= tp1, the single real target) handles the full
   // close with zero local partial-close/breakeven/trail intervention.
   Print("Placed ", direction, " ", setup, " order for ", botSymbol, " (", brokerSymbol,
         ") @ ", entryPrice, " lots=", lots, " ticket=", orderTicket);
  }

//+------------------------------------------------------------------+
//| True if we already have an open position or pending order on     |
//| this symbol (enforces one position per instrument).               |
//+------------------------------------------------------------------+
bool HasOpenExposure(string brokerSymbol)
  {
   for(int i = 0; i < PositionsTotal(); i++)
     {
      ulong ticket = PositionGetTicket(i);
      if(PositionSelectByTicket(ticket)
         && PositionGetInteger(POSITION_MAGIC) == InpMagicNumber
         && PositionGetString(POSITION_SYMBOL) == brokerSymbol)
        {
         Print("HasOpenExposure(", brokerSymbol, "): blocked by open POSITION ticket ", ticket);
         return true;
        }
     }
   for(int i = 0; i < OrdersTotal(); i++)
     {
      ulong ticket = OrderGetTicket(i);
      if(OrderSelect(ticket)
         && OrderGetInteger(ORDER_MAGIC) == InpMagicNumber
         && OrderGetString(ORDER_SYMBOL) == brokerSymbol)
        {
         Print("HasOpenExposure(", brokerSymbol, "): blocked by pending ORDER ticket ", ticket,
               " type=", EnumToString((ENUM_ORDER_TYPE)OrderGetInteger(ORDER_TYPE)));
         return true;
        }
     }
   return false;
  }

//+------------------------------------------------------------------+
//| Generic risk-based position sizing -- uses the broker's own       |
//| tick value/size for the symbol, so it works uniformly across      |
//| forex, indices, metals, oil and crypto without per-instrument     |
//| hardcoded pip values.                                             |
//+------------------------------------------------------------------+
double ComputeLotSize(string botSymbol, string brokerSymbol, double slDistance, string setup)
  {
   double balance = AccountInfoDouble(ACCOUNT_BALANCE);

   // US100/US500 use InpRiskPercentIndex (2026-12-19, user call), everything
   // else InpRiskPercent. Mid Continuation is a smaller range play: half.
   double riskPct   = (botSymbol == "US100" || botSymbol == "US500") ? InpRiskPercentIndex : InpRiskPercent;
   if(setup == "mid_cont") riskPct *= 0.5;
   double riskMoney = balance * riskPct / 100.0;

   double tickValue = SymbolInfoDouble(brokerSymbol, SYMBOL_TRADE_TICK_VALUE);
   double tickSize  = SymbolInfoDouble(brokerSymbol, SYMBOL_TRADE_TICK_SIZE);
   if(tickValue <= 0 || tickSize <= 0) return 0;

   double lossPerLot = (slDistance / tickSize) * tickValue;
   if(lossPerLot <= 0) return 0;

   double lots = riskMoney / lossPerLot;

   double volStep = SymbolInfoDouble(brokerSymbol, SYMBOL_VOLUME_STEP);
   double volMin  = SymbolInfoDouble(brokerSymbol, SYMBOL_VOLUME_MIN);
   double volMax  = SymbolInfoDouble(brokerSymbol, SYMBOL_VOLUME_MAX);
   lots = MathFloor(lots / volStep) * volStep;

   // If the risk-sized lot is below the broker's minimum tradeable size,
   // do NOT force it up to volMin -- that silently risks more than
   // InpRiskPercent (found on XAGUSD, 2026-07-22: forced 0.01 min lot risked
   // well more than the intended $25 on the $10K Phase 2 account). Skip the
   // signal instead; a missed trade is preferable to an oversized one.
   if(lots < volMin)
     {
      double minLotRisk = volMin * lossPerLot;
      if(minLotRisk <= riskMoney * (1.0 + InpMinLotOveragePct / 100.0))
        {
         Print("Min lot ", volMin, " on ", brokerSymbol, " risks $", DoubleToString(minLotRisk, 2),
               " vs $", DoubleToString(riskMoney, 2), " budget -- within ",
               DoubleToString(InpMinLotOveragePct, 0), "% tolerance, taking it.");
         return NormalizeDouble(volMin, 2);
        }
      Print("Skipping ", brokerSymbol, ": broker minimum lot ", volMin,
            " would risk $", DoubleToString(minLotRisk, 2), " vs $",
            DoubleToString(riskMoney, 2), " budget (over the "+DoubleToString(InpMinLotOveragePct, 0)+"% tolerance) -- signal skipped, not oversized.");
      return 0;
     }

   lots = MathMin(volMax, lots);
   return NormalizeDouble(lots, 2);
  }

//+------------------------------------------------------------------+
//| v7 range_rev SL lock: once live price reaches the trigger R (1:2),|
//| move the SL to the lock R (1:1) one time. Broker TP (1:3) stays.  |
//+------------------------------------------------------------------+
void ManageSlLocks()
  {
   for(int i = 0; i < PositionsTotal(); i++)
     {
      ulong ticket = PositionGetTicket(i);
      if(!PositionSelectByTicket(ticket)) continue;
      if(PositionGetInteger(POSITION_MAGIC) != InpMagicNumber) continue;

      string trigKey = "ftmo_ea_locktrig_" + (string)ticket;
      string doneKey = "ftmo_ea_lockdone_" + (string)ticket;
      if(!GlobalVariableCheck(trigKey) || GlobalVariableCheck(doneKey)) continue;

      string sym   = PositionGetString(POSITION_SYMBOL);
      bool isLong  = PositionGetInteger(POSITION_TYPE) == POSITION_TYPE_BUY;
      double entry = PositionGetDouble(POSITION_PRICE_OPEN);
      double curSL = PositionGetDouble(POSITION_SL);
      double curTP = PositionGetDouble(POSITION_TP);

      // Original SL = the SL on the first pass (nothing else moves a range_rev SL).
      string origKey = "ftmo_ea_lockorig_" + (string)ticket;
      if(!GlobalVariableCheck(origKey)) GlobalVariableSet(origKey, curSL);
      double R = MathAbs(entry - GlobalVariableGet(origKey));
      if(R <= 0) continue;

      double trigR = GlobalVariableGet(trigKey);
      double toR   = GlobalVariableCheck("ftmo_ea_lockto_" + (string)ticket) ? GlobalVariableGet("ftmo_ea_lockto_" + (string)ticket) : 1.0;
      double price = isLong ? SymbolInfoDouble(sym, SYMBOL_BID) : SymbolInfoDouble(sym, SYMBOL_ASK);
      double profitR = isLong ? (price - entry) / R : (entry - price) / R;
      if(profitR < trigR) continue;

      int digits = (int)SymbolInfoInteger(sym, SYMBOL_DIGITS);
      double newSL = NormalizeDouble(isLong ? entry + toR * R : entry - toR * R, digits);
      if(trade.PositionModify(ticket, newSL, curTP))
        {
         GlobalVariableSet(doneKey, 1);
         Print("SL lock: ", sym, " ticket ", ticket, " reached ", DoubleToString(profitR, 2),
               "R, SL moved to ", newSL, " (", DoubleToString(toR, 2), "R)");
        }
      else
         Print("SL lock modify failed for ticket ", ticket, ": ", trade.ResultRetcodeDescription());
     }
  }

//+------------------------------------------------------------------+
//| v7 time exit: close a position once InpMaxHoldBars H1 bars have   |
//| opened since its fill (weekends have no bars, so they don't count)|
//+------------------------------------------------------------------+
void ManageTimeExits()
  {
   if(InpMaxHoldBars <= 0) return;
   for(int i = PositionsTotal() - 1; i >= 0; i--)
     {
      ulong ticket = PositionGetTicket(i);
      if(!PositionSelectByTicket(ticket)) continue;
      if(PositionGetInteger(POSITION_MAGIC) != InpMagicNumber) continue;

      string sym      = PositionGetString(POSITION_SYMBOL);
      datetime opened = (datetime)PositionGetInteger(POSITION_TIME);
      int held = iBarShift(sym, PERIOD_H1, opened, false);
      if(held < InpMaxHoldBars) continue;   // -1 (history not loaded yet) also waits

      if(trade.PositionClose(ticket))
         Print("Time exit: ", sym, " ticket ", ticket, " closed after ", held, " H1 bars");
      else
         Print("Time exit close failed for ticket ", ticket, ": ", trade.ResultRetcodeDescription());
     }
  }

//+------------------------------------------------------------------+
//| Local exit management: TP1 partial close + breakeven + trailing.  |
//| Runs every OnTimer(); never depends on the server.                |
//+------------------------------------------------------------------+
void ManageOpenPositions()
  {
   for(int i = 0; i < PositionsTotal(); i++)
     {
      ulong ticket = PositionGetTicket(i);
      if(!PositionSelectByTicket(ticket)) continue;
      if(PositionGetInteger(POSITION_MAGIC) != InpMagicNumber) continue;

      string sym   = PositionGetString(POSITION_SYMBOL);
      bool isLong  = PositionGetInteger(POSITION_TYPE) == POSITION_TYPE_BUY;
      double entry = PositionGetDouble(POSITION_PRICE_OPEN);
      double curSL = PositionGetDouble(POSITION_SL);
      double curTP = PositionGetDouble(POSITION_TP);
      double vol   = PositionGetDouble(POSITION_VOLUME);
      double bid   = SymbolInfoDouble(sym, SYMBOL_BID);
      double ask   = SymbolInfoDouble(sym, SYMBOL_ASK);
      double exitPrice = isLong ? bid : ask; // price we'd realize on a close right now

      string tp1Key = "ftmo_ea_tp1_" + (string)ticket;
      if(!GlobalVariableCheck(tp1Key)) continue; // not one of ours / not yet initialized
      double tp1 = GlobalVariableGet(tp1Key);

      string phaseKey = "ftmo_ea_phase_" + (string)ticket;
      string origSlKey = "ftmo_ea_origsl_" + (string)ticket;
      string peakKey   = "ftmo_ea_peak_" + (string)ticket;

      int phase = GlobalVariableCheck(phaseKey) ? (int)GlobalVariableGet(phaseKey) : 0;
      double origSL = GlobalVariableCheck(origSlKey) ? GlobalVariableGet(origSlKey) : curSL;
      if(!GlobalVariableCheck(origSlKey)) GlobalVariableSet(origSlKey, origSL);

      int digits = (int)SymbolInfoInteger(sym, SYMBOL_DIGITS);

      if(phase == 0)
        {
         bool tp1Hit = isLong ? (bid >= tp1) : (ask <= tp1);
         if(!tp1Hit) continue;

         string pctKey = "ftmo_ea_tp1pct_" + (string)ticket;
         double frac   = GlobalVariableCheck(pctKey) ? GlobalVariableGet(pctKey) : 0.5;
         double volMin = SymbolInfoDouble(sym, SYMBOL_VOLUME_MIN);
         double volStep = SymbolInfoDouble(sym, SYMBOL_VOLUME_STEP);
         if(volStep <= 0) volStep = 0.01;
         double closeVol = NormalizeDouble(MathFloor(vol * frac / volStep + 1e-9) * volStep, 2);
         // range_rev: if the runner left over would be below the broker's min
         // lot, TP1 closes the whole position (TP1 is the main target).
         if(frac > 0.5 && vol - closeVol < volMin - 1e-9)
           {
            trade.PositionClose(ticket);
            continue;
           }
         if(closeVol >= volMin && closeVol < vol)
           {
            trade.PositionClosePartial(ticket, closeVol);
           }

         // range_rev runner: make sure the SL is at the 1:1 lock (normally already
         // there from ManageSlLocks at 1:2; covers a gap straight through to TP1).
         string lockToKey = "ftmo_ea_lockto_" + (string)ticket;
         if(GlobalVariableCheck(pctKey) && GlobalVariableCheck(lockToKey))
           {
            string lockOrigKey = "ftmo_ea_lockorig_" + (string)ticket;
            double R0 = MathAbs(entry - (GlobalVariableCheck(lockOrigKey) ? GlobalVariableGet(lockOrigKey) : origSL));
            double lockSL = NormalizeDouble(isLong ? entry + GlobalVariableGet(lockToKey) * R0 : entry - GlobalVariableGet(lockToKey) * R0, digits);
            bool tighter = isLong ? (lockSL > curSL) : (lockSL < curSL);
            if(R0 > 0 && tighter && trade.PositionModify(ticket, lockSL, curTP))
               GlobalVariableSet("ftmo_ea_lockdone_" + (string)ticket, 1);
           }

         if(InpBreakevenAtTP1)
           {
            double breakeven = NormalizeDouble(entry, digits);
            trade.PositionModify(ticket, breakeven, curTP); // keep tp2 as broker TP unchanged
           }

         GlobalVariableSet(phaseKey, 1);
         GlobalVariableSet(peakKey, exitPrice);
         continue;
        }

      // phase 1: trailing
      if(!InpTrailEnabled) continue;
      double peak = GlobalVariableCheck(peakKey) ? GlobalVariableGet(peakKey) : exitPrice;
      if(isLong && exitPrice > peak) { peak = exitPrice; GlobalVariableSet(peakKey, peak); }
      if(!isLong && exitPrice < peak) { peak = exitPrice; GlobalVariableSet(peakKey, peak); }

      double R = MathAbs(entry - origSL);
      if(R <= 0) continue;
      double profitR = isLong ? (peak - entry) / R : (entry - peak) / R;

      // SL stays at breakeven (set at TP1, below) until peak actually reaches
      // 1.5R -- do NOT lock to 1R just because profitR crossed 1.0R, since
      // peak is initialized to the TP1 fill price itself, so profitR is
      // already ~1.0R the moment this phase begins. Locking there put the SL
      // right at the current market price the instant TP1 fired, so ordinary
      // tick noise stopped the remaining 50% out at ~1R almost every time,
      // before price ever got a chance to prove it could reach 1.5R -- unlike
      // Pine's paper-side logic, which leaves it at breakeven through that
      // whole 1.0R-1.5R window. Found + fixed 2026-09-11.
      double newSL = curSL;
      if(profitR >= InpTrailArmR)
         newSL = isLong ? peak - InpTrailGapR * R : peak + InpTrailGapR * R;

      newSL = NormalizeDouble(newSL, digits);
      bool improves = isLong ? (newSL > curSL) : (newSL < curSL);
      if(improves) trade.PositionModify(ticket, newSL, curTP);
     }
  }
