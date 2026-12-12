#!/usr/bin/env python3
"""
cot_fetch.py -- fetches + computes the dashboard's /cot JSON payload and
POSTs it to the live server's /admin/cot-update endpoint, which stores it
in Postgres (cot_cache table).

Why this exists (2026-07-07): Railway's outbound IP is blocked (HTTP 403)
by CFTC's Socrata-hosted API -- confirmed not a header/User-Agent issue
(curl from an unrelated network succeeds instantly with zero custom
headers). Since CFTC only publishes new COT data weekly (Friday
afternoons ET), server.py's old live-fetch-per-request design was already
more real-time than the data needs. This script runs from an environment
with an unblocked IP, computes the exact same payload shape server.py's
/cot route used to compute live, and POSTs it to the server -- no live
external call to CFTC from Railway at all. (An earlier version of this
fix wrote a local cot_data.json file for Railway to serve directly, but
that file is deliberately gitignored -- a past cleanup commit removed
flat-file persistence project-wide in favor of "PostgreSQL is sole data
layer." Postgres + an authenticated POST endpoint keeps that principle
intact and avoids a redeploy just to refresh data.)

Run this after each week's CFTC release (Friday afternoon ET). Requires
these environment variables:
  PAPER_WEBHOOK_TOKEN -- same shared secret the Pine Script webhook and
                         /admin/reset use, authenticates the POST to
                         /admin/cot-update.
  OANDA_API_TOKEN      -- same OANDA demo token oanda.py uses, for the
                          position book third-source check on forex.
  EIA_API_KEY          -- free key from eia.gov/opendata/register.php,
                          for the crude oil inventory third-source check.
A weekly scheduled cloud routine handles this automatically -- see
project memory for the routine ID.

Commercial/Non-Commercial/Retail breakdown (added 2026-07-10): the
Tradingster Legacy endpoint we already call for Source 2 (NonComm)
also returns Commercial_Positions_Long/Short_All and
Nonreportable_Positions_Long/Short_All in the same response -- these
are the CFTC Legacy report's classic three-way split (Commercial =
hedgers/producers/banks, Non-Commercial = large speculators/hedge
funds, Non-Reportable = small/retail traders below CFTC's reporting
threshold). No new API call needed, just extracting fields that were
already being fetched and ignored.

Third-source checks (added 2026-07-10): CFTC TFF/Disaggregated (Source
1) and Tradingster Legacy (Source 2) are NOT independent measurements --
they're two different CFTC report formats slicing the same underlying
weekly survey of the same reporting traders. A genuinely independent
third check needs a non-CFTC data source:
  - Forex (EUR/GBP/JPY/NZD/USD): OANDA's own position book -- aggregate
    client long/short % by instrument, a real broker order book, not
    CFTC survey data.
  - BTC: Crypto Fear & Greed Index (alternative.me) -- aggregates
    volatility, momentum, social sentiment, exchange dominance.
  - CRUDE: EIA weekly U.S. crude oil ending stocks (excl. SPR, series
    WCESTUS1) -- real supply/demand fundamentals, not positioning.
  - NQ/ES/US30 and GOLD/SILVER have no viable free independent source
    (researched and ruled out 2026-07-10 -- CBOE put/call ratio has no
    live free feed, only stale archives; GLD/SLV ETF holdings have no
    working free API; CME warehouse stocks explicitly blocks automated
    access via their Terms of Use). These stay 2-source (COT only).

Field names/shape match server.py's /cot route exactly (dashboard.html's
consumer needs zero changes to existing fields): {"updated": "YYYY-MM-DD",
"instruments": [...]}. New optional fields are additive.

Asset Manager as its own source (added 2026-09-22): CFTC TFF's real-money
institutional cohort (pension funds, insurers, mutual funds) -- previously
only surfaced indirectly, as a long-side-only adding/closing signal
(mm_signal, kept unchanged for dashboard.html backward-compat) baked into
Source 2's combined Lev Fund + Asset Mgr number. Now also tracked as its
own full series -- am_idx/am_bias/am_signal/am_net_now/am_net_1wk -- the
same treatment Leveraged Funds gets, computed from asset_mgr_positions_
long/short (raw net position, not just the long-side change). TFF-only;
GOLD/SILVER/CRUDE use the Disaggregated report, which has no Asset Manager
category.
"""
from cot_rules import cot_setup
import concurrent.futures
import json
import os
import urllib.error
import urllib.request

SERVER_URL = "https://tradingbot-production-1e5a.up.railway.app"
PAPER_WEBHOOK_TOKEN = os.environ["PAPER_WEBHOOK_TOKEN"]
OANDA_API_TOKEN = os.environ["OANDA_API_TOKEN"]
EIA_API_KEY = os.environ.get("EIA_API_KEY")  # optional -- _fetch_eia_crude_stocks()'s
# caller already wraps it in try/except and degrades to None/None on failure; this was
# a hard KeyError at import time that defeated that fallback before it could run.

_COT_TFF = {
    "EUR": "099741", "GBP": "096742", "JPY": "097741", "NZD": "112741",
    "USD": "098662", "ES":  "13874%2B", "NQ": "209742", "US30": "12460%2B",
    "BTC": "133741", "VIX": "1170E1",
}
_COT_DISAGG = {"GOLD": "088691", "SILVER": "084691", "CRUDE": "067651"}
_COT_INVERT = {"VIX"}

# Bot COT symbol -> OANDA instrument, and whether the pair's "long" side
# means long the *quote* currency (JPY) rather than the base (need to invert).
_OANDA_FOREX_PAIRS = {
    "EUR": ("EUR_USD", False),
    "GBP": ("GBP_USD", False),
    "JPY": ("USD_JPY", True),   # long USD_JPY = long USD / short JPY
    "NZD": ("NZD_USD", False),
}


def _cot_get(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read())


def _cot_index(nets):
    mn, mx = min(nets), max(nets)
    rng = mx - mn or 1
    return [round(((n - mn) / rng) * 100) for n in nets]


def _lev_signal(deltas):
    if len(deltas) < 2:
        return None
    if deltas[-2] < 0 and deltas[-1] > 0:
        return "flipped"
    if len(deltas) < 4:
        return None
    w = deltas[-4:]
    avg = sum(w) / 4
    std = (sum((x - avg) ** 2 for x in w) / 4) ** 0.5 or 1
    if deltas[-1] > avg + std * 0.75:
        return "covering"
    if deltas[-1] < avg - std * 0.75:
        return "pressing"
    return None


def _mm_signal(changes):
    if len(changes) < 4:
        return None
    w = changes[-4:]
    avg = sum(w) / 4
    std = (sum((x - avg) ** 2 for x in w) / 4) ** 0.5 or 1
    if w[-1] < avg - std * 0.75:
        return "closing"
    if w[-1] > avg + std * 0.75:
        return "adding"
    return None


def _near_term(bias, delta, lev):
    d_pos = delta > 500
    d_neg = delta < -500
    if lev == "flipped":
        return "↑ REVERSAL — Shorts Covering" if bias != "Bullish" else "↓ REVERSAL — Longs Rolling"
    if lev == "covering":
        if bias == "Bearish": return "↑ Shorts Fading"
        if bias == "Bullish": return "↑ Bulls Adding"
        if d_pos: return "↑ Accumulation"
    if lev == "pressing":
        if bias == "Bearish": return "↓ Bears Pressing"
        if bias == "Bullish": return "↓ Longs Fading — Caution"
        if d_neg: return "↓ Distribution"
    if d_pos and bias == "Bearish": return "↑ Delta Improving vs Bias"
    if d_neg and bias == "Bullish": return "↓ Delta Weakening vs Bias"
    if d_pos and bias == "Bullish": return "↑ Bias + Delta Aligned"
    if d_neg and bias == "Bearish": return "↓ Bias + Delta Aligned"
    return None


def _bias(idx):
    return "Bullish" if idx >= 60 else "Bearish" if idx <= 40 else "Neutral"


def _alignment(bias1, bias2):
    if not bias1 or not bias2:
        return "unknown"
    d = {"Bullish": 1, "Neutral": 0, "Bearish": -1}
    if d[bias1] == d[bias2] and bias1 != "Neutral":
        return "confirmed"
    if d[bias1] != d[bias2]:
        return "diverge"
    return "neutral"


def _fetch_tradingster_legacy(sym_code):
    sym, code = sym_code
    try:
        rows = _cot_get(f"https://www.tradingster.com/api/cot/legacy-futures/{code}")
        rows.sort(key=lambda r: r.get("As_of_Date", ""))
        return sym, rows
    except Exception as e:
        print(f"[cot_fetch] Tradingster legacy failed {sym}: {e}", flush=True)
        return sym, []


def _comm_retail_breakdown(leg_rows, invert):
    """Commercial (hedgers) vs Non-Reportable (retail) bias, from the same
    Tradingster Legacy rows already fetched for Source 2 -- CFTC Legacy
    report's classic three-way split, just extracting fields we weren't
    using before.

    comm_idx/retail_idx and their _1wk counterparts added 2026-09-22 --
    previously this only returned bias labels, not the underlying
    percentile index, so the dashboard couldn't show a number (or feed
    the Smart Money Score below) the way cot_generate.py's PDF already
    could."""
    if len(leg_rows) < 4:
        return {"comm_net_now": None, "comm_net_1wk": None, "comm_bias": None,
                "comm_idx": None, "comm_idx_1wk": None,
                "retail_net_now": None, "retail_net_1wk": None, "retail_bias": None,
                "retail_idx": None, "retail_idx_1wk": None}

    comm_nets = [
        int(r.get("Commercial_Positions_Long_All") or 0) - int(r.get("Commercial_Positions_Short_All") or 0)
        for r in leg_rows
    ]
    retail_nets = [
        int(r.get("Nonreportable_Positions_Long_All") or 0) - int(r.get("Nonreportable_Positions_Short_All") or 0)
        for r in leg_rows
    ]
    comm_idxs = _cot_index(comm_nets)
    retail_idxs = _cot_index(retail_nets)
    if invert:
        comm_idxs = [100 - i for i in comm_idxs]
        retail_idxs = [100 - i for i in retail_idxs]

    return {
        "comm_net_now": comm_nets[-1], "comm_net_1wk": comm_nets[-2], "comm_bias": _bias(comm_idxs[-1]),
        "comm_idx": comm_idxs[-1], "comm_idx_1wk": comm_idxs[-2],
        "retail_net_now": retail_nets[-1], "retail_net_1wk": retail_nets[-2], "retail_bias": _bias(retail_idxs[-1]),
        "retail_idx": retail_idxs[-1], "retail_idx_1wk": retail_idxs[-2],
    }


WATCH_3Y_WEEKS = 156


def _watch_3y(leg_rows, hf_idx, invert):
    """3-year reading (added 2026-12-11, user request): the same cot_setup() rule
    on Commercial / Non-Commercial / Retail indexes rescaled over the last 156
    weekly Legacy rows (Larry Williams' standard lookback) instead of the full
    ~10-year Tradingster history. Hedge funds keep their usual ~70-week index.
    WATCH ONLY: the lean still comes from cot_setup (10-year). The dashboard shows
    this as a watch line when the 3-year rule finds a setup the 10-year one doesn't."""
    if len(leg_rows) < 4:
        return None, None
    rows = leg_rows[-WATCH_3Y_WEEKS:]
    def idx(prefix):
        nets = [int(r.get(prefix + "_Positions_Long_All") or 0) - int(r.get(prefix + "_Positions_Short_All") or 0)
                for r in rows]
        i = _cot_index(nets)[-1]
        return 100 - i if invert else i
    idx3 = {"comm": idx("Commercial"), "nc": idx("Noncommercial"), "retail": idx("Nonreportable"),
            "hf": hf_idx, "weeks": len(rows)}
    return idx3, cot_setup(idx3["comm"], hf_idx, idx3["nc"], idx3["retail"])


def _smart_money_score(item):
    """Weighted composite of Commercial / Asset Manager / Leveraged Funds
    (or Managed Money, for GOLD/SILVER/CRUDE) COT index vs. Retail's own
    COT index -- mirrors cot_generate.py's smart_money_score() exactly
    (same weights, same formula), added 2026-09-22 so the live dashboard
    carries the same score as the weekly PDF, not just Leveraged Funds'
    own bias. See cot_generate.py for the full weighting rationale.

    Weights: Commercial 50%, Asset Manager 30%, Leveraged Funds 20% --
    renormalized to Commercial ~71%/Leveraged Funds ~29% when Asset
    Manager is unavailable (GOLD/SILVER/CRUDE, no Asset Manager category
    in the Disaggregated report).
    """
    retail_i, retail_i1 = item.get("retail_idx"), item.get("retail_idx_1wk")
    comm_i, comm_i1 = item.get("comm_idx"), item.get("comm_idx_1wk")
    if retail_i is None or comm_i is None:
        return None, None

    am_i, am_i1 = item.get("am_idx"), item.get("am_idx_1wk")
    lev_i, lev_i1 = item.get("cot_idx"), item.get("cot_idx_1wk")
    has_am = am_i is not None

    if has_am:
        w_comm, w_am, w_lev = 0.50, 0.30, 0.20
    else:
        w_comm, w_am, w_lev = 0.50 / 0.70, 0.0, 0.20 / 0.70

    def _score(ci, ai, li, ri):
        if ri is None or ci is None or li is None:
            return None
        weighted = w_comm * ci + (w_am * ai if has_am and ai is not None else 0) + w_lev * li
        return round(weighted - ri)

    return _score(comm_i, am_i, lev_i, retail_i), _score(comm_i1, am_i1, lev_i1, retail_i1)


def _score_label(score):
    if score is None:
        return None
    if score >= 20:
        return "Bullish (Fade Retail)"
    if score <= -20:
        return "Bearish (Fade Retail)"
    return "Neutral / No Edge"


def _fetch_oanda_position_book(pair):
    req = urllib.request.Request(
        f"https://api-fxpractice.oanda.com/v3/instruments/{pair}/positionBook",
        headers={"Authorization": f"Bearer {OANDA_API_TOKEN}"},
    )
    with urllib.request.urlopen(req, timeout=15) as r:
        data = json.loads(r.read())
    buckets = data["positionBook"]["buckets"]
    long_pct = sum(float(b["longCountPercent"]) for b in buckets)
    short_pct = sum(float(b["shortCountPercent"]) for b in buckets)
    return long_pct, short_pct


def _fetch_oanda_all():
    """Returns {sym: (long_pct, short_pct)} for EUR/GBP/JPY/NZD, plus a
    synthesized USD (average of the "USD side" of the four pairs)."""
    out = {}
    for sym, (pair, invert) in _OANDA_FOREX_PAIRS.items():
        try:
            long_pct, short_pct = _fetch_oanda_position_book(pair)
            if invert:
                long_pct, short_pct = short_pct, long_pct
            out[sym] = (long_pct, short_pct)
        except Exception as e:
            print(f"[cot_fetch] OANDA position book failed {sym} ({pair}): {e}", flush=True)

    usd_sides = []
    for sym, (pair, invert) in _OANDA_FOREX_PAIRS.items():
        if sym not in out:
            continue
        long_pct, short_pct = out[sym]
        # "USD side" of each pair: JPY's pair already has USD as the base once un-inverted,
        # the rest have USD as the quote currency, so USD-long = the pair's short side.
        usd_sides.append(long_pct if invert else short_pct)
    if usd_sides:
        out["USD"] = (sum(usd_sides) / len(usd_sides), 100 - (sum(usd_sides) / len(usd_sides)))

    return out


def _fetch_fear_greed():
    data = _cot_get("https://api.alternative.me/fng/?limit=1")
    row = data["data"][0]
    return int(row["value"]), row["value_classification"]


def _fetch_eia_crude_stocks():
    url = (
        "https://api.eia.gov/v2/petroleum/stoc/wstk/data/"
        f"?api_key={EIA_API_KEY}&frequency=weekly&data[0]=value"
        "&facets[product][]=EPC0&facets[process][]=SAX&facets[duoarea][]=NUS"
        "&sort[0][column]=period&sort[0][direction]=desc&length=3"
    )
    data = _cot_get(url)
    rows = data["response"]["data"]
    now = int(rows[0]["value"])
    prev = int(rows[1]["value"])
    return now, prev


def build_payload():
    results = []

    codes_q = ",".join(f"'{c}'" for c in _COT_TFF.values())
    tff_rows = _cot_get(
        f"https://publicreporting.cftc.gov/resource/gpe5-46if.json"
        f"?$where=cftc_contract_market_code%20in({codes_q})"
        f"&$order=report_date_as_yyyy_mm_dd%20DESC&$limit=700"
    )

    disagg_q = ",".join(f"'{c}'" for c in _COT_DISAGG.values())
    disagg_rows = _cot_get(
        f"https://publicreporting.cftc.gov/resource/kh3c-gbw2.json"
        f"?$where=cftc_contract_market_code%20in({disagg_q})"
        f"&$order=report_date_as_yyyy_mm_dd%20DESC&$limit=200"
    )

    all_codes = {**_COT_TFF, **_COT_DISAGG}
    leg2 = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=13) as ex:
        for sym, rows in ex.map(_fetch_tradingster_legacy, all_codes.items()):
            leg2[sym] = rows

    try:
        oanda_pos = _fetch_oanda_all()
    except Exception as e:
        print(f"[cot_fetch] OANDA position book fetch failed entirely: {e}", flush=True)
        oanda_pos = {}

    try:
        fng_value, fng_class = _fetch_fear_greed()
    except Exception as e:
        print(f"[cot_fetch] Fear & Greed fetch failed: {e}", flush=True)
        fng_value, fng_class = None, None

    try:
        eia_now, eia_prev = _fetch_eia_crude_stocks()
    except Exception as e:
        print(f"[cot_fetch] EIA crude stocks fetch failed: {e}", flush=True)
        eia_now, eia_prev = None, None

    for sym, code in _COT_TFF.items():
        raw_code = code.replace("%2B", "+")
        rows = sorted(
            [r for r in tff_rows if r.get("cftc_contract_market_code") == raw_code],
            key=lambda r: r.get("report_date_as_yyyy_mm_dd", ""),
        )
        if len(rows) < 4:
            continue

        invert = sym in _COT_INVERT

        lev_nets = [
            int(r.get("lev_money_positions_long") or 0) - int(r.get("lev_money_positions_short") or 0)
            for r in rows
        ]
        idxs = _cot_index(lev_nets)
        if invert:
            idxs = [100 - i for i in idxs]
        idx = idxs[-1]
        bias1 = _bias(idx)

        lev_deltas = [
            int(r.get("change_in_lev_money_long") or 0) - int(r.get("change_in_lev_money_short") or 0)
            for r in rows
        ]
        if invert:
            lev_deltas = [-d for d in lev_deltas]
        weekly_delta = lev_deltas[-1]
        lev = _lev_signal(lev_deltas)

        am_changes = [int(r.get("change_in_asset_mgr_long") or 0) for r in rows]
        mm = None if invert else _mm_signal(am_changes)

        # Asset Manager (added 2026-09-22) -- own net position/COT index/bias,
        # tracked the same way as Leveraged Funds, not folded into Source 2
        # and not reduced to the long-side-only mm_signal above (which is
        # kept unchanged for dashboard.html's existing "AM adding/closing"
        # card -- these are new, additive fields, not a replacement).
        # TFF-only, no "_all" suffix (confirmed against a live API row).
        am_nets = [
            int(r.get("asset_mgr_positions_long") or 0) - int(r.get("asset_mgr_positions_short") or 0)
            for r in rows
        ]
        am_idxs = _cot_index(am_nets)
        if invert:
            am_idxs = [100 - i for i in am_idxs]
        am_idx = am_idxs[-1]
        am_bias = _bias(am_idx)
        am_deltas = [
            int(r.get("change_in_asset_mgr_long") or 0) - int(r.get("change_in_asset_mgr_short") or 0)
            for r in rows
        ]
        if invert:
            am_deltas = [-d for d in am_deltas]
        am_signal = _lev_signal(am_deltas)

        latest_date = rows[-1].get("report_date_as_yyyy_mm_dd", "")[:10]

        leg_idx = leg_bias1 = leg_lev = leg_net_now = leg_net_1wk = None
        leg_rows = leg2.get(sym, [])
        if len(leg_rows) >= 4:
            nc_nets = [
                int(r.get("Noncommercial_Positions_Long_All") or 0) - int(r.get("Noncommercial_Positions_Short_All") or 0)
                for r in leg_rows
            ]
            nc_idxs = _cot_index(nc_nets)
            if invert:
                nc_idxs = [100 - i for i in nc_idxs]
            leg_idx = nc_idxs[-1]
            leg_bias1 = _bias(leg_idx)
            nc_deltas = [nc_nets[i] - nc_nets[i - 1] for i in range(1, len(nc_nets))]
            if invert:
                nc_deltas = [-d for d in nc_deltas]
            leg_lev = _lev_signal(nc_deltas)
            leg_net_now = nc_nets[-1]
            leg_net_1wk = nc_nets[-2]

        item = {
            "sym": sym, "date": latest_date,
            "net_now": lev_nets[-1], "net_1wk": lev_nets[-2],
            "net_2wk": lev_nets[-3] if len(lev_nets) >= 3 else None,
            "weekly_delta": weekly_delta,
            "cot_idx": idx, "cot_idx_1wk": idxs[-2], "bias": bias1,
            "lev_signal": lev, "mm_signal": mm,
            "am_idx": am_idx, "am_idx_1wk": am_idxs[-2], "am_bias": am_bias, "am_signal": am_signal,
            "am_net_now": am_nets[-1], "am_net_1wk": am_nets[-2],
            "near_term": _near_term(bias1, weekly_delta, lev),
            "src1_label": "Leveraged Funds (Inverted)" if invert else "Leveraged Funds",
            "leg_idx": leg_idx, "leg_bias": leg_bias1,
            "leg_lev": leg_lev,
            "leg_net_now": leg_net_now, "leg_net_1wk": leg_net_1wk,
            "alignment": _alignment(bias1, leg_bias1),
        }
        item.update(_comm_retail_breakdown(leg_rows, invert))
        item["score"], item["score_1wk"] = _smart_money_score(item)
        item["score_label"] = _score_label(item["score"])
        # The one COT rule (cot_rules.py, 2026-10-23): a setup only when
        # Commercials are at an extreme vs. hedge funds and/or retail at the
        # opposite extreme. Same rule as the breakdown PDF; the dashboard and
        # the weekly trading plan read this field.
        item["cot_setup"] = cot_setup(item.get("comm_idx"), item.get("cot_idx"), item.get("leg_idx"),
                                      item.get("retail_idx"))
        item["idx_3y"], item["cot_setup_3y"] = _watch_3y(leg_rows, idx, invert)

        if sym in oanda_pos:
            long_pct, short_pct = oanda_pos[sym]
            item["oanda_long_pct"] = round(long_pct, 1)
            item["oanda_short_pct"] = round(short_pct, 1)
            item["oanda_bias"] = _bias(long_pct)

        if sym == "BTC" and fng_value is not None:
            item["fng_value"] = fng_value
            item["fng_classification"] = fng_class

        results.append(item)

    for sym, code in _COT_DISAGG.items():
        rows = sorted(
            [r for r in disagg_rows if r.get("cftc_contract_market_code") == code],
            key=lambda r: r.get("report_date_as_yyyy_mm_dd", ""),
        )
        if len(rows) < 4:
            continue

        mm_nets = [
            int(r.get("m_money_positions_long_all") or 0) - int(r.get("m_money_positions_short_all") or 0)
            for r in rows
        ]
        idxs = _cot_index(mm_nets)
        idx = idxs[-1]
        bias1 = _bias(idx)

        mm_deltas = [
            int(r.get("change_in_m_money_long_all") or 0) - int(r.get("change_in_m_money_short_all") or 0)
            for r in rows
        ]
        weekly_delta = mm_deltas[-1]
        lev = _lev_signal(mm_deltas)
        mm_long_changes = [int(r.get("change_in_m_money_long_all") or 0) for r in rows]
        mm = _mm_signal(mm_long_changes)

        latest_date = rows[-1].get("report_date_as_yyyy_mm_dd", "")[:10]

        leg_idx = leg_bias1 = leg_lev = leg_net_now = leg_net_1wk = None
        leg_rows = leg2.get(sym, [])
        if len(leg_rows) >= 4:
            nc_nets = [
                int(r.get("Noncommercial_Positions_Long_All") or 0) - int(r.get("Noncommercial_Positions_Short_All") or 0)
                for r in leg_rows
            ]
            nc_idxs = _cot_index(nc_nets)
            leg_idx = nc_idxs[-1]
            leg_bias1 = _bias(leg_idx)
            nc_deltas = [nc_nets[i] - nc_nets[i - 1] for i in range(1, len(nc_nets))]
            leg_lev = _lev_signal(nc_deltas)
            leg_net_now = nc_nets[-1]
            leg_net_1wk = nc_nets[-2]

        item = {
            "sym": sym, "date": latest_date,
            "net_now": mm_nets[-1], "net_1wk": mm_nets[-2],
            "net_2wk": mm_nets[-3] if len(mm_nets) >= 3 else None,
            "weekly_delta": weekly_delta,
            "cot_idx": idx, "cot_idx_1wk": idxs[-2], "bias": bias1,
            "lev_signal": lev, "mm_signal": mm,
            "near_term": _near_term(bias1, weekly_delta, lev),
            "src1_label": "Mgd Money",
            "leg_idx": leg_idx, "leg_bias": leg_bias1,
            "leg_lev": leg_lev,
            "leg_net_now": leg_net_now, "leg_net_1wk": leg_net_1wk,
            "alignment": _alignment(bias1, leg_bias1),
        }
        item.update(_comm_retail_breakdown(leg_rows, invert=False))
        item["score"], item["score_1wk"] = _smart_money_score(item)
        item["score_label"] = _score_label(item["score"])
        # The one COT rule (cot_rules.py, 2026-10-23): a setup only when
        # Commercials are at an extreme vs. hedge funds and/or retail at the
        # opposite extreme. Same rule as the breakdown PDF; the dashboard and
        # the weekly trading plan read this field.
        item["cot_setup"] = cot_setup(item.get("comm_idx"), item.get("cot_idx"), item.get("leg_idx"),
                                      item.get("retail_idx"))
        item["idx_3y"], item["cot_setup_3y"] = _watch_3y(leg_rows, idx, False)

        if sym == "CRUDE" and eia_now is not None:
            change = eia_now - eia_prev
            item["eia_stocks_now"] = eia_now
            item["eia_stocks_1wk"] = eia_prev
            item["eia_bias"] = "Bullish" if change < -2000 else "Bearish" if change > 2000 else "Neutral"

        results.append(item)

    latest = max((r["date"] for r in results if r.get("date")), default="")
    return {"updated": latest, "instruments": results}


def main():
    payload = build_payload()
    body = json.dumps({"token": PAPER_WEBHOOK_TOKEN, "payload": payload}).encode()
    req = urllib.request.Request(
        f"{SERVER_URL}/admin/cot-update",
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            resp = json.loads(r.read())
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"POST /admin/cot-update failed => HTTP {e.code}: {e.read().decode()}")
    print(f"[cot_fetch] computed {len(payload['instruments'])} instruments, updated={payload['updated']!r} "
          f"-- server response: {resp}")


if __name__ == "__main__":
    main()
