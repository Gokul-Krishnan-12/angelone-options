"""
Causal NSE Equity Swing Screener (Weinstein Stage 2 + Minervini Trend Template + VCP/Pullback).
Combines real daily OHLCV technicals (Angel One ONE_DAY or Yahoo Finance v8 JSON)
with real fundamentals & quarterly results from Screener.in.
Zero fabricated prices or fake financial metrics.
"""

import time
from typing import Any, Dict, List, Optional, Tuple
import requests

from smartapi_trader.stock_options.universe import NSE_FO_STOCKS
from smartapi_trader.swing.fundamentals import fetch_stock_fundamentals, score_fundamentals
from smartapi_trader.utils.logger import logger


_UA = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36",
    "Accept": "application/json,text/plain,*/*",
}


def _sma(vals: List[float], period: int) -> Optional[float]:
    if len(vals) < period or period <= 0:
        return None
    return sum(vals[-period:]) / period


def _ema(vals: List[float], period: int) -> Optional[float]:
    if len(vals) < period or period <= 0:
        return None
    k = 2.0 / (period + 1.0)
    e = sum(vals[:period]) / period
    for v in vals[period:]:
        e = (v * k) + (e * (1.0 - k))
    return e


def _rsi(closes: List[float], period: int = 14) -> Optional[float]:
    if len(closes) < period + 1:
        return None
    deltas = [closes[i] - closes[i - 1] for i in range(-period, 0)]
    gains = sum(max(0.0, d) for d in deltas) / period
    losses = sum(max(0.0, -d) for d in deltas) / period
    if losses == 0:
        return 100.0 if gains > 0 else 50.0
    rs = gains / losses
    return round(100.0 - (100.0 / (1.0 + rs)), 1)


def _atr(bars: List[Tuple[str, float, float, float, float, float]], period: int = 14) -> float:
    if len(bars) < 2:
        return 0.0
    trs = []
    for i in range(1, len(bars)):
        _, _, h, l, _, _ = bars[i]
        pc = bars[i - 1][4]
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
    w = trs[-period:]
    return sum(w) / max(1, len(w))


def fetch_daily_ohlcv_yahoo(yahoo_symbol: str, range_str: str = "1y") -> List[Tuple[str, float, float, float, float, float]]:
    """Fetches real daily OHLCV bars via Yahoo Finance v8 chart JSON (no yfinance dep)."""
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{yahoo_symbol}"
    try:
        resp = requests.get(url, params={"range": range_str, "interval": "1d"}, headers=_UA, timeout=8)
        if resp.status_code != 200:
            return []
        payload = resp.json()
        res_list = (payload.get("chart") or {}).get("result") or []
        if not res_list:
            return []
        r0 = res_list[0]
        ts_list = r0.get("timestamp") or []
        q0 = ((r0.get("indicators") or {}).get("quote") or [{}])[0]
        opens = q0.get("open") or []
        highs = q0.get("high") or []
        lows = q0.get("low") or []
        closes = q0.get("close") or []
        vols = q0.get("volume") or []
        bars = []
        for i in range(len(ts_list)):
            o = opens[i] if i < len(opens) else None
            h = highs[i] if i < len(highs) else None
            l = lows[i] if i < len(lows) else None
            c = closes[i] if i < len(closes) else None
            v = vols[i] if i < len(vols) else 0
            if None in (o, h, l, c) or min(o, h, l, c) <= 0:
                continue
            dt_str = time.strftime("%Y-%m-%d", time.gmtime(ts_list[i]))
            bars.append((dt_str, float(o), float(h), float(l), float(c), float(v or 0.0)))
        return bars
    except Exception as e:
        logger.debug(f"[SWING_SCREENER] Daily OHLCV fetch error for {yahoo_symbol}: {e}")
        return []


def analyze_nifty_regime(nifty_bars: List[Tuple[str, float, float, float, float, float]]) -> Dict[str, Any]:
    """Classifies macro equity swing regime from NIFTY 50 daily close vs SMA50 & SMA200."""
    closes = [b[4] for b in nifty_bars]
    if len(closes) < 50:
        return {"regime": "CAUTIOUS", "summary": "Insufficient NIFTY daily history", "nifty_close": closes[-1] if closes else 0.0, "ret_3m_pct": 0.0, "ret_6m_pct": 0.0}
    c = closes[-1]
    sma50 = _sma(closes, 50) or c
    sma200 = _sma(closes, 200) if len(closes) >= 200 else (_sma(closes, 100) or sma50)
    ret_3m = ((c / closes[-63]) - 1.0) * 100.0 if len(closes) >= 64 else 0.0
    ret_6m = ((c / closes[-126]) - 1.0) * 100.0 if len(closes) >= 127 else ret_3m

    if c > sma50 and c > sma200:
        regime = "RISK_ON"
        summary = f"NIFTY {c:,.1f} > 50-DMA ({sma50:,.1f}) & 200-DMA ({sma200:,.1f})"
    elif c > sma200:
        regime = "CAUTIOUS"
        summary = f"NIFTY {c:,.1f} between 50-DMA ({sma50:,.1f}) & 200-DMA ({sma200:,.1f})"
    else:
        regime = "RISK_OFF"
        summary = f"NIFTY {c:,.1f} < 200-DMA ({sma200:,.1f}) — defensive"

    return {
        "regime": regime,
        "summary": summary,
        "nifty_close": round(c, 2),
        "sma50": round(sma50, 2),
        "sma200": round(sma200, 2),
        "ret_3m_pct": round(ret_3m, 2),
        "ret_6m_pct": round(ret_6m, 2),
    }


def evaluate_swing_technicals(
    symbol: str,
    bars: List[Tuple[str, float, float, float, float, float]],
    nifty_info: Dict[str, Any],
) -> Optional[Dict[str, Any]]:
    """
    Evaluates causal daily swing technicals:
    - Weinstein Stage 2 / Minervini trend template
    - VCP Breakout, EMA21/50 Pullback, or Stage-2 Base Breakout
    - Computes objective Buy Price/Zone, Stop-Loss, Target 1 (2R+), Target 2 (3R+)
    """
    if len(bars) < 60:
        return None

    closes = [b[4] for b in bars]
    highs = [b[2] for b in bars]
    lows = [b[3] for b in bars]
    vols = [b[5] for b in bars]

    c = closes[-1]
    o = bars[-1][1]
    h = highs[-1]
    l = lows[-1]
    sma20 = _sma(closes, 20) or c
    sma50 = _sma(closes, 50) or c
    sma150 = _sma(closes, 150) if len(closes) >= 150 else (_sma(closes, 100) or sma50)
    sma200 = _sma(closes, 200) if len(closes) >= 200 else sma150
    sma200_prev = _sma(closes[:-20], 200) if len(closes) >= 220 else sma200
    ema21 = _ema(closes, 21) or sma20
    atr14 = _atr(bars, 14)
    rsi14 = _rsi(closes, 14) or 50.0

    # Liquidity check: 20d avg traded value >= ₹5 Cr (strict institutional liquidity)
    recent20 = bars[-20:]
    avg_val_cr = (sum(b[4] * b[5] for b in recent20) / len(recent20)) / 1e7
    if avg_val_cr < 5.0:
        return None

    vol_50 = sum(vols[-51:-1]) / max(1, len(vols[-51:-1])) if len(vols) >= 10 else sum(vols) / max(1, len(vols))
    vol_ratio = round(vols[-1] / vol_50, 2) if vol_50 > 0 else 0.0

    high_52w = max(highs[-252:])
    low_52w = min(lows[-252:])
    dist_52w_high_pct = round(((c - high_52w) / high_52w) * 100.0, 2) if high_52w > 0 else 0.0
    above_52w_low_pct = round(((c - low_52w) / low_52w) * 100.0, 2) if low_52w > 0 else 0.0

    ret_3m = ((c / closes[-63]) - 1.0) * 100.0 if len(closes) >= 64 else 0.0
    ret_6m = ((c / closes[-126]) - 1.0) * 100.0 if len(closes) >= 127 else ret_3m
    rs_3m = round(ret_3m - float(nifty_info.get("ret_3m_pct") or 0.0), 2)
    rs_6m = round(ret_6m - float(nifty_info.get("ret_6m_pct") or 0.0), 2)

    # Trend template checks
    above_50 = c >= sma50 * 0.98
    above_150_200 = c > sma150 and c >= sma200 * 0.97
    ma_stack = sma50 >= sma150 * 0.98
    ma200_rising = sma200 >= sma200_prev * 0.995
    near_highs = dist_52w_high_pct >= -22.0 and above_52w_low_pct >= 18.0

    # VCP contraction metric: last 10d range vs prior 20d range
    rng_10d = max(highs[-11:-1]) - min(lows[-11:-1]) if len(bars) >= 12 else atr14 * 2
    rng_30d = max(highs[-31:-11]) - min(lows[-31:-11]) if len(bars) >= 32 else rng_10d * 1.5
    vcp_ratio = round(rng_10d / max(0.01, rng_30d), 2)

    pivot_20d = max(highs[-21:-1])
    pivot_50d = max(highs[-51:-1]) if len(bars) >= 52 else pivot_20d
    dist_ema21_pct = abs(c - ema21) / max(0.01, ema21) * 100.0
    dist_sma50_pct = abs(c - sma50) / max(0.01, sma50) * 100.0

    setup_type = None
    buy_price = round(c, 2)
    sl_anchor = min(lows[-10:])

    # Setup 1: VCP Volatility Contraction Breakout
    if near_highs and ma_stack and vcp_ratio <= 0.72 and c >= pivot_20d * 0.985 and vol_ratio >= 1.10 and rsi14 >= 52:
        setup_type = "VCP_BREAKOUT"
        buy_price = round(max(c, pivot_20d * 1.001) if c < pivot_20d else c, 2)
        sl_anchor = max(min(lows[-10:]), buy_price - (2.2 * atr14))

    # Setup 2: Stage-2 Base Breakout (near 50d high with volume confirmation)
    elif near_highs and above_150_200 and c >= pivot_50d * 0.99 and vol_ratio >= 1.25 and rs_3m >= 3.0 and rsi14 <= 78:
        setup_type = "STAGE2_BREAKOUT"
        buy_price = round(max(c, pivot_50d), 2)
        sl_anchor = max(min(lows[-12:]), buy_price - (2.2 * atr14))

    # Setup 3: Institutional 21-EMA / 50-SMA Pullback Bounce
    elif above_150_200 and ma_stack and rs_3m >= 0.0 and (dist_ema21_pct <= 2.5 or dist_sma50_pct <= 2.8) and c >= o and 40 <= rsi14 <= 66:
        setup_type = "EMA_PULLBACK"
        buy_price = round(c, 2)
        sl_anchor = max(min(lows[-8:]), min(ema21, sma50) - (0.8 * atr14))

    if setup_type is None:
        return None

    # Enforce tight swing stop-loss: between 3.0% and 8.0% below buy_price
    raw_risk = buy_price - sl_anchor
    min_risk = buy_price * 0.03
    max_risk = buy_price * 0.08
    if raw_risk <= 0:
        raw_risk = max(min_risk, 1.8 * atr14)
    clamped_risk = min(max_risk, max(min_risk, raw_risk))
    stop_loss = round(buy_price - clamped_risk, 2)
    target_1 = round(buy_price + (2.2 * clamped_risk), 2)
    target_2 = round(buy_price + (3.5 * clamped_risk), 2)
    buy_zone_low = round(buy_price * 0.992, 2)
    buy_zone_high = round(buy_price * 1.008, 2)

    # Technical score (0–100)
    t_score = 0.0
    if above_50: t_score += 12.0
    if above_150_200: t_score += 15.0
    if ma_stack: t_score += 12.0
    if ma200_rising: t_score += 8.0
    if dist_52w_high_pct >= -12.0: t_score += 12.0
    elif dist_52w_high_pct >= -22.0: t_score += 7.0
    if rs_3m >= 8.0: t_score += 16.0
    elif rs_3m >= 3.0: t_score += 11.0
    elif rs_3m >= 0.0: t_score += 6.0
    if vol_ratio >= 1.5: t_score += 12.0
    elif vol_ratio >= 1.15: t_score += 8.0
    elif vol_ratio >= 0.9: t_score += 4.0
    if setup_type == "VCP_BREAKOUT": t_score += 13.0
    elif setup_type == "STAGE2_BREAKOUT": t_score += 11.0
    else: t_score += 9.0

    return {
        "symbol": symbol,
        "setup_type": setup_type,
        "buy_price": buy_price,
        "buy_zone_low": buy_zone_low,
        "buy_zone_high": buy_zone_high,
        "stop_loss": stop_loss,
        "target_1": target_1,
        "target_2": target_2,
        "technical_score": round(min(100.0, t_score), 1),
        "technicals": {
            "close": round(c, 2),
            "bar_date": bars[-1][0],
            "sma20": round(sma20, 2),
            "ema21": round(ema21, 2),
            "sma50": round(sma50, 2),
            "sma150": round(sma150, 2),
            "sma200": round(sma200, 2),
            "rsi_14": rsi14,
            "atr_14": round(atr14, 2),
            "atr_pct": round((atr14 / c) * 100.0, 2),
            "vol_ratio_50d": vol_ratio,
            "avg_traded_val_cr": round(avg_val_cr, 1),
            "dist_52w_high_pct": dist_52w_high_pct,
            "above_52w_low_pct": above_52w_low_pct,
            "rs_3m_vs_nifty_pct": rs_3m,
            "rs_6m_vs_nifty_pct": rs_6m,
            "vcp_ratio": vcp_ratio,
            "pivot_20d": round(pivot_20d, 2),
        },
    }


class SwingScreener:
    """Scans liquid NSE F&O equities once per scheduled run using real daily OHLCV + financials/results."""

    def __init__(self, universe: Optional[Dict[str, Dict[str, Any]]] = None):
        self.universe = universe if universe is not None else NSE_FO_STOCKS

    def scan(
        self,
        max_candidates: int = 5,
        min_composite_score: float = 55.0,
        fetch_fundamentals: bool = True,
        max_symbols: Optional[int] = None,
    ) -> Dict[str, Any]:
        t0 = time.time()
        nifty_bars = fetch_daily_ohlcv_yahoo("^NSEI", range_str="1y")
        nifty_info = analyze_nifty_regime(nifty_bars)
        regime = nifty_info["regime"]

        # Active liquid NSE F&O equities
        syms = [
            s for s, m in self.universe.items()
            if m.get("is_active", True) and s.isalpha()
        ]
        if max_symbols:
            syms = syms[:max_symbols]

        tech_hits: List[Dict[str, Any]] = []
        evaluated = 0
        for sym in syms:
            bars = fetch_daily_ohlcv_yahoo(f"{sym}.NS", range_str="1y")
            if not bars:
                continue
            evaluated += 1
            hit = evaluate_swing_technicals(sym, bars, nifty_info)
            if hit:
                meta = self.universe.get(sym, {})
                hit["company_name"] = meta.get("name", sym)
                hit["sector"] = meta.get("sector", "Equities")
                tech_hits.append(hit)

        tech_hits.sort(key=lambda x: x["technical_score"], reverse=True)

        # Fetch real fundamentals & quarterly results ONLY for top technical finalists (polite & fast)
        finalists: List[Dict[str, Any]] = []
        for item in tech_hits[:12]:
            if fetch_fundamentals:
                fund = fetch_stock_fundamentals(item["symbol"])
                f_status = fund["status"]
                financials = fund["financials"]
                results = fund["results"]
                f_score, f_notes = score_fundamentals(financials, results, item.get("sector", ""))
                earnings_risk = fund.get("earnings_risk", "UNKNOWN")
            else:
                f_status = "UNAVAILABLE"
                financials, results, f_score, f_notes, earnings_risk = {}, {}, 0.0, [], "UNKNOWN"

            if f_status in ("OK", "PARTIAL"):
                composite = round((0.55 * item["technical_score"]) + (0.45 * f_score), 1)
            else:
                composite = round(item["technical_score"], 1)

            item.update({
                "fundamental_score": f_score,
                "fundamental_status": f_status,
                "fundamental_notes": f_notes,
                "composite_score": composite,
                "financials": financials,
                "results": results,
                "earnings_risk": earnings_risk,
                "market_regime": regime,
            })
            if composite >= min_composite_score:
                finalists.append(item)

        finalists.sort(key=lambda x: x["composite_score"], reverse=True)
        # Sector diversification: max 2 stocks per sector in one scan
        picked: List[Dict[str, Any]] = []
        sec_cnt: Dict[str, int] = {}
        for f in finalists:
            sec = f.get("sector", "Equities")
            if sec_cnt.get(sec, 0) >= 2:
                continue
            picked.append(f)
            sec_cnt[sec] = sec_cnt.get(sec, 0) + 1
            if len(picked) >= max_candidates:
                break

        return {
            "market_regime": regime,
            "nifty_info": nifty_info,
            "evaluated_count": evaluated,
            "passed_technical": len(tech_hits),
            "candidates": picked,
            "duration_ms": round((time.time() - t0) * 1000.0, 1),
        }
