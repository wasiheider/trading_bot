//+------------------------------------------------------------------+
//| FTMO_Signal_EA.mq5                                                |
//|                                                                    |
//| Polls the trading_bot Railway server's GET /latest-signal for     |
//| entry signals (14 instruments, see BotSymbols below) and trades    |
//| them on the FTMO MT5 account.                                      |
//|                                                                    |
//| Trades two long-only setups from pine_script_2027.pine:            |
//|   hl_long  = Higher Low, box_long = Box Break (replaced v7 on      |
//|   2026-12-19).                                                     |
//| Entry at market, skipped if price is more than InpMaxEntryDriftR   |
//| from the signal. Stop and 10R target sit at the broker. The EA     |
//| closes half at 3R, moves the stop to +1R once 2R trades, and closes|
//| after InpMaxHoldBars H1 bars. Each setup has its own magic number  |
//| (base +1 / +2), so one symbol can hold both on a hedging account.  |
//|                                                                    |
//| Drawdown guardrail, just inside FTMO's $500 daily / $1,000 overall |
//| limits on this $10K account (user 2026-12-19): blocks new entries  |
//| and force-closes every EA position/order the moment daily loss hits|
//| $450 or overall loss hits $900, then halts until restarted.        |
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
input double InpRiskPercent    = 0.5;       // % of account balance risked per trade, every symbol ($50 on a $10K account)
input int    InpMagicNumber    = 20260704;
input int    InpMaxSlippagePts = 20;

// FTMO $10K eval account drawdown guardrail -- $450 / $900 since 2026-12-19
// (was $250 / $500), leaving a margin under FTMO's $500 daily / $1,000 overall.
// On breach: all EA positions/pending orders are force-closed and the
// EA halts permanently (requires manual restart to resume).
input double InpDailyLossLimit   = 450;   // USD, resets each trading day
input double InpOverallLossLimit = 900;   // USD, from account inception balance
input int    InpDailyResetHourServer = 22; // server-time hour for 6pm ET/5pm CT daily reset (server clock confirmed ~= UTC 2026-07-04; this is 22 during US daylight time, shifts to 23 if the broker server doesn't observe US DST when it ends)

// Broker symbol name overrides -- FTMO eval account uses a ".sim" suffix on
// every symbol (confirmed 2026-07-04). If this changes on a funded/live
// account, edit these back to match Market Watch.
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
input string InpSymbolMap_GBPJPY = "GBPJPY.sim";
input string InpSymbolMap_EURJPY = "EURJPY.sim";

// Time exit (2026-10-08): close any EA position still open this many H1
// bars after it filled, every setup -- matches the Pine script's max_hold_bars
// so FTMO doesn't keep holding a trade the paper strategy already closed. 0 = off.
input int    InpMaxHoldBars = 1440;  // ~60 trading days of H1 bars (user 2026-10-18: caps swap costs + smaller drawdown; 3-yr replay +21.4R, DD -13.1R). 0 = off

// Min-lot tolerance (2026-10-08, user call): when the risk-sized lot rounds
// below the broker minimum, still take the trade at the minimum lot if that
// risks no more than this % over the budget (US100 0.1-lot min skipped a
// $50.34-risk signal vs a $49.17 budget). Anything further over is skipped.
input double InpMinLotOveragePct = 10.0;

input double InpMaxEntryDriftR  = 0.25;  // skip if price is further than this from the signal price (x the stop distance)

CTrade trade;

#define BOT_SYMBOL_COUNT 14
string BotSymbols[BOT_SYMBOL_COUNT] = {
   "GBPUSD", "USDJPY", "EURNZD", "NZDUSD", "USDCAD",
   "XAUUSD", "XAGUSD", "US100", "US30", "US500", "USOIL", "BTCUSD",
   "GBPJPY", "EURJPY"
};
string LongSetups[2] = { "hl_long", "box_long" };   // magic = InpMagicNumber + 1 / + 2

bool IsOurMagic(long magic) { return magic >= InpMagicNumber && magic <= InpMagicNumber + 2; }

//+------------------------------------------------------------------+
string BrokerSymbolFor(string botSymbol)
  {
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
   if(botSymbol == "GBPJPY") return InpSymbolMap_GBPJPY;
   if(botSymbol == "EURJPY") return InpSymbolMap_EURJPY;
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
      if(PositionSelectByTicket(ticket) && IsOurMagic(PositionGetInteger(POSITION_MAGIC)))
         trade.PositionClose(ticket);
     }
   for(int i = OrdersTotal() - 1; i >= 0; i--)
     {
      ulong ticket = OrderGetTicket(i);
      if(OrderSelect(ticket) && IsOurMagic(OrderGetInteger(ORDER_MAGIC)))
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
   ManageLongs();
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

   PollLongs(json);
  }

//+------------------------------------------------------------------+
//| Long setups: entries                                               |
//+------------------------------------------------------------------+
void PollLongs(string json)
  {
   for(int s = 0; s < BOT_SYMBOL_COUNT; s++)
      for(int k = 0; k < 2; k++)
        {
         string slot  = BotSymbols[s] + "_" + LongSetups[k];
         string block = ExtractSymbolBlock(json, slot);
         if(block == "") continue;
         long signalId = JsonInt(block, "signal_id");
         if(signalId <= GetLastSeenId(slot)) continue;
         // false = market closed (5pm ET break): leave it unseen and try again next
         // poll, until the server stops sending it. Everything else is final.
         if(TryEnterLong(BotSymbols[s], k, block))
            SetLastSeenId(slot, signalId);
        }
  }

// True if this setup already has a trade on the symbol. On a netting account a
// second trade would merge into the first, so there any trade of ours blocks.
bool HasLong(string brokerSymbol, long magic)
  {
   bool hedging = AccountInfoInteger(ACCOUNT_MARGIN_MODE) == ACCOUNT_MARGIN_MODE_RETAIL_HEDGING;
   for(int i = 0; i < PositionsTotal(); i++)
     {
      ulong ticket = PositionGetTicket(i);
      if(!PositionSelectByTicket(ticket) || PositionGetString(POSITION_SYMBOL) != brokerSymbol) continue;
      long m = PositionGetInteger(POSITION_MAGIC);
      if(m == magic || (!hedging && IsOurMagic(m))) return true;
     }
   return false;
  }

bool TryEnterLong(string botSymbol, int setupIdx, string block)
  {
   string setup = LongSetups[setupIdx];
   string sym   = BrokerSymbolFor(botSymbol);
   long   magic = InpMagicNumber + 1 + setupIdx;
   if(!SymbolSelect(sym, true))
     {
      Print("Cannot select symbol ", sym, " (", botSymbol, ") -- check the InpSymbolMap_* inputs. Signal skipped.");
      return true;
     }
   if(HasLong(sym, magic)) { Print("Skipping ", botSymbol, " ", setup, ": trade already open."); return true; }

   double entry = JsonNum(block, "entry_price");
   double sl    = JsonNum(block, "stop_loss");
   double tp1   = JsonNum(block, "tp1");
   double tp2   = JsonNum(block, "tp2");
   double trig  = JsonNum(block, "sl_lock_trigger");
   double lock  = JsonNum(block, "sl_lock_to");
   if(JsonStr(block, "direction") != "LONG" || sl <= 0 || entry <= sl || lock <= entry || trig <= lock || tp1 <= trig || tp2 <= tp1)
     {
      Print("Bad ", setup, " signal for ", botSymbol, ", skipped: ", block);
      return true;
     }

   double ask = SymbolInfoDouble(sym, SYMBOL_ASK);
   if(ask <= 0) return false;   // no quote yet
   double drift = (ask - entry) / (entry - sl);
   if(MathAbs(drift) > InpMaxEntryDriftR)
     {
      Print("Skipping ", botSymbol, " ", setup, ": price ", ask, " is ", DoubleToString(drift, 2), "R from the signal price ", entry);
      return true;
     }

   double lots = ComputeLotSize(botSymbol, sym, ask - sl);
   if(lots <= 0) { Print("No valid lot size for ", botSymbol, " ", setup); return true; }

   int digits = (int)SymbolInfoInteger(sym, SYMBOL_DIGITS);
   trade.SetExpertMagicNumber(magic);
   trade.SetDeviationInPoints(InpMaxSlippagePts);
   trade.SetTypeFillingBySymbol(sym);
   bool ok   = trade.Buy(lots, sym, 0, NormalizeDouble(sl, digits), NormalizeDouble(tp2, digits), "ftmo_ea_" + setup);
   uint code = trade.ResultRetcode();
   trade.SetExpertMagicNumber(InpMagicNumber);
   if(code == TRADE_RETCODE_MARKET_CLOSED) return false;
   if(!ok || (code != TRADE_RETCODE_DONE && code != TRADE_RETCODE_DONE_PARTIAL))
     {
      Print("Buy failed for ", botSymbol, " ", setup, ": ", trade.ResultRetcodeDescription(), " -- signal skipped.");
      return true;
     }

   string id = (string)trade.ResultOrder();   // = position ticket for a new market position
   GlobalVariableSet("ftmo_ea_n_tp1_"  + id, tp1);
   GlobalVariableSet("ftmo_ea_n_trig_" + id, trig);
   GlobalVariableSet("ftmo_ea_n_lock_" + id, lock);
   GlobalVariablesFlush();
   Print("Bought ", setup, " ", sym, " lots=", lots, " @ ", ask, " stop=", sl, " half at ", tp1, " rest at ", tp2, " ticket=", id);
   return true;
  }

//+------------------------------------------------------------------+
//| Long setups: stop to +1R once 2R trades, half off at 3R.           |
//| The stop and the 10R target sit at the broker.                    |
//+------------------------------------------------------------------+
void ManageLongs()
  {
   for(int i = PositionsTotal() - 1; i >= 0; i--)
     {
      ulong ticket = PositionGetTicket(i);
      if(!PositionSelectByTicket(ticket)) continue;
      long magic = PositionGetInteger(POSITION_MAGIC);
      if(magic != InpMagicNumber + 1 && magic != InpMagicNumber + 2) continue;

      string id = (string)ticket;
      if(!GlobalVariableCheck("ftmo_ea_n_tp1_" + id) || !GlobalVariableCheck("ftmo_ea_n_trig_" + id) || !GlobalVariableCheck("ftmo_ea_n_lock_" + id))
        {
         Print("*** Ticket ", id, " has no saved levels: only its broker stop and target are working. Manage it by hand. ***");
         continue;
        }
      double tp1  = GlobalVariableGet("ftmo_ea_n_tp1_"  + id);
      double trig = GlobalVariableGet("ftmo_ea_n_trig_" + id);
      double lock = GlobalVariableGet("ftmo_ea_n_lock_" + id);
      string sym  = PositionGetString(POSITION_SYMBOL);
      double bid  = SymbolInfoDouble(sym, SYMBOL_BID);
      double vol  = PositionGetDouble(POSITION_VOLUME);
      double sl   = PositionGetDouble(POSITION_SL);
      double tp   = PositionGetDouble(POSITION_TP);
      if(bid <= 0) continue;

      // Remember that a level traded, so a failed order is tried again next time.
      // Reading the flags also keeps MT5 from deleting them after 4 idle weeks.
      string dueKey = "ftmo_ea_n_due_" + id, halfKey = "ftmo_ea_n_half_" + id;
      if(bid >= trig && !GlobalVariableCheck(dueKey)) GlobalVariableSet(dueKey, 1);
      bool due    = GlobalVariableCheck(dueKey)  && GlobalVariableGet(dueKey)  == 1;
      bool halved = GlobalVariableCheck(halfKey) && GlobalVariableGet(halfKey) == 1;

      if(!halved && bid >= tp1)
        {
         double step = SymbolInfoDouble(sym, SYMBOL_VOLUME_STEP);
         double vmin = SymbolInfoDouble(sym, SYMBOL_VOLUME_MIN);
         if(step <= 0) step = 0.01;
         double half = NormalizeDouble(MathFloor(vol * 0.5 / step + 1e-9) * step, 2);
         if(half < vmin - 1e-9)   // smallest lot cannot be split: take the whole trade at 3R
           {
            if(trade.PositionClose(ticket)) Print(sym, " ticket ", id, ": 3R reached, lot too small to split, closed in full.");
            continue;
           }
         if(trade.PositionClosePartial(ticket, half))
           {
            GlobalVariableSet(halfKey, 1);
            Print(sym, " ticket ", id, ": 3R reached, closed ", half, " of ", vol, " lots.");
           }
         else
            Print(sym, " ticket ", id, ": half close failed: ", trade.ResultRetcodeDescription());
        }

      if(due)
        {
         double newSL = NormalizeDouble(lock, (int)SymbolInfoInteger(sym, SYMBOL_DIGITS));
         if(sl >= newSL - SymbolInfoDouble(sym, SYMBOL_POINT) / 2) continue;   // already there
         if(bid <= newSL)         // price fell back before the stop could be moved
           {
            if(trade.PositionClose(ticket)) Print(sym, " ticket ", id, ": back at +1R before the stop moved, closed.");
           }
         else if(trade.PositionModify(ticket, newSL, tp))
            Print(sym, " ticket ", id, ": 2R reached, stop moved to ", newSL, " (+1R).");
         else
            Print(sym, " ticket ", id, ": stop move failed: ", trade.ResultRetcodeDescription());
        }
     }
  }

//+------------------------------------------------------------------+
//| Generic risk-based position sizing -- uses the broker's own       |
//| tick value/size for the symbol, so it works uniformly across      |
//| forex, indices, metals, oil and crypto without per-instrument     |
//| hardcoded pip values.                                             |
//+------------------------------------------------------------------+
double ComputeLotSize(string botSymbol, string brokerSymbol, double slDistance)
  {
   double balance = AccountInfoDouble(ACCOUNT_BALANCE);

   double riskMoney = balance * InpRiskPercent / 100.0;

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
//| Time exit: close a position    once InpMaxHoldBars H1 bars have   |
//| opened since its fill (weekends have no bars, so they don't count)|
//+------------------------------------------------------------------+
void ManageTimeExits()
  {
   if(InpMaxHoldBars <= 0) return;
   for(int i = PositionsTotal() - 1; i >= 0; i--)
     {
      ulong ticket = PositionGetTicket(i);
      if(!PositionSelectByTicket(ticket)) continue;
      if(!IsOurMagic(PositionGetInteger(POSITION_MAGIC))) continue;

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
