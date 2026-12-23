"""
Pure, causal quantitative feature extractors for RS-VCP-OI.
Every function strictly uses data available at or before bar close `t` (no look-ahead).
"""

import math
import statistics
from typing import Dict, Any, List, Optional, Sequence, Tuple


def compute_atr(bars: Sequence[Tuple[float, float, float, float]], period: int = 14) -> float:
    """
    Computes causal Wilder/SMA Average True Range over OHLC tuples (o, h, l, c).
    Requires at least 2 bars; uses simple mean of last `period` true ranges.
    """
    if len(bars) < 2:
        return max(0.0, bars[-1][1] - bars[-1][2]) if bars else 0.0
    trs: List[float] = []
    for i in range(1, len(bars)):
        _, h, l, _ = bars[i]
        prev_c = bars[i - 1][3]
        trs.append(max(h - l, abs(h - prev_c), abs(l - prev_c)))
    window = trs[-max(1, period):]
    return sum(window) / len(window)


def compute_tod_rvol(current_volume: float, historical_slot_volumes: Sequence[float]) -> float:
    """
    Time-of-day normalized relative volume (RVOL).
    Compares current completed bar volume against the median volume for the exact same
    intraday time slot over prior trading days (excludes current day).
    Returns 0.0 when baseline history is missing/non-positive (fail closed).
    """
    valid = [float(v) for v in historical_slot_volumes if v is not None and float(v) > 0.0]
    if not valid or current_volume <= 0.0:
        return 0.0
    baseline = statistics.median(valid)
    if baseline <= 0.0:
        return 0.0
    return round(float(current_volume) / baseline, 3)


def compute_r_factor(
    stock_return_pct: float,
    nifty_return_pct: float,
    sector_return_pct: float,
    atr_pct: float,
    tod_rvol: float,
    momentum_persistence: float,
    weights: Tuple[float, float, float, float] = (0.35, 0.25, 0.25, 0.15),
) -> Dict[str, float]:
    """
    Computes volatility-normalized causal Relative-Strength Factor (R-Factor).
    - rs_nifty: (r_stock - r_nifty) / max(atr_pct, 0.25)
    - rs_sector: (r_stock - r_sector) / max(atr_pct, 0.25)
    - vol_component: clipped log/linear score from time-of-day RVOL
    - momentum_persistence: causal fraction in [-1, +1] of recent closed bars moving with trend
    """
    denom = max(float(atr_pct), 0.25)
    rs_nifty = max(-4.0, min(4.0, (stock_return_pct - nifty_return_pct) / denom))
    rs_sector = max(-4.0, min(4.0, (stock_return_pct - sector_return_pct) / denom))
    # RVOL <= 1 -> <= 0, RVOL = 2 -> +1.0, RVOL >= 4 -> +2.0 (directional sign applied below)
    raw_vol = max(-1.0, min(2.0, tod_rvol - 1.0))
    direction = 1.0 if stock_return_pct >= 0 else -1.0
    vol_signed = raw_vol * direction if tod_rvol >= 1.0 else 0.0
    mp = max(-1.0, min(1.0, float(momentum_persistence)))

    w1, w2, w3, w4 = weights
    score = (w1 * rs_nifty) + (w2 * rs_sector) + (w3 * vol_signed) + (w4 * mp)
    return {
        "r_factor": round(score, 4),
        "rs_nifty_norm": round(rs_nifty, 4),
        "rs_sector_norm": round(rs_sector, 4),
        "rvol_component": round(vol_signed, 4),
        "momentum_persistence": round(mp, 4),
    }


def compute_bbw_compression(
    closes: Sequence[float],
    bb_period: int = 20,
    lookback: int = 60,
    std_mult: float = 2.0,
) -> Dict[str, Any]:
    """
    Computes causal Bollinger Band Width (BBW) and its percentile rank over prior `lookback` bars.
    Low percentile (<= 0.25) indicates volatility compression prior to potential expansion.
    """
    n = len(closes)
    if n < bb_period + 5:
        return {"valid": False, "bbw": 0.0, "bbw_percentile": 1.0, "is_compressed": False}

    bbws: List[float] = []
    start_idx = max(bb_period - 1, n - lookback - 1)
    for i in range(start_idx, n):
        window = closes[i - bb_period + 1:i + 1]
        mean = sum(window) / bb_period
        if mean <= 0:
            continue
        var = sum((x - mean) ** 2 for x in window) / bb_period
        sd = math.sqrt(var)
        bbws.append((2.0 * std_mult * sd) / mean)

    if len(bbws) < 5:
        return {"valid": False, "bbw": 0.0, "bbw_percentile": 1.0, "is_compressed": False}

    cur_bbw = bbws[-1]
    prior = bbws[:-1]
    pct = sum(1 for x in prior if x <= cur_bbw) / len(prior)
    return {
        "valid": True,
        "bbw": round(cur_bbw, 5),
        "bbw_percentile": round(pct, 4),
        "is_compressed": pct <= 0.25,
    }


def detect_causal_zones_and_fvg(
    ohlc_bars: Sequence[Tuple[float, float, float, float]],
    atr: float,
    max_age_bars: int = 30,
) -> Dict[str, Any]:
    """
    Objectively identifies causal ATR-normalized Fair Value Gaps (FVG) and fresh
    demand/supply zones strictly from completed bars (no visual subjectivity).
    Each tuple in ohlc_bars is (open, high, low, close).
    """
    if len(ohlc_bars) < 4 or atr <= 0:
        return {"bullish_fvg": None, "bearish_fvg": None, "fresh_demand": None, "fresh_supply": None}

    min_gap = 0.25 * atr
    bull_fvg = None
    bear_fvg = None
    n = len(ohlc_bars)

    # Scan backwards within max_age_bars for the freshest unfilled FVG
    for i in range(n - 1, max(1, n - max_age_bars - 1), -1):
        _, h1, l1, _ = ohlc_bars[i - 2]
        _, _, _, _ = ohlc_bars[i - 1]
        _, h3, l3, _ = ohlc_bars[i]
        later_lows = [b[2] for b in ohlc_bars[i + 1:]] if i + 1 < n else []
        later_highs = [b[1] for b in ohlc_bars[i + 1:]] if i + 1 < n else []

        if bull_fvg is None and (l3 - h1) >= min_gap:
            touches = sum(1 for lo in later_lows if lo <= l3 and lo >= h1)
            broken = any(b[3] < h1 for b in ohlc_bars[i + 1:])
            if not broken and touches <= 2:
                bull_fvg = {
                    "bottom": round(h1, 2),
                    "top": round(l3, 2),
                    "age_bars": n - 1 - i,
                    "touch_count": touches,
                    "width_atr": round((l3 - h1) / atr, 3),
                }
        if bear_fvg is None and (l1 - h3) >= min_gap:
            touches = sum(1 for hi in later_highs if hi >= h3 and hi <= l1)
            broken = any(b[3] > l1 for b in ohlc_bars[i + 1:])
            if not broken and touches <= 2:
                bear_fvg = {
                    "bottom": round(h3, 2),
                    "top": round(l1, 2),
                    "age_bars": n - 1 - i,
                    "touch_count": touches,
                    "width_atr": round((l1 - h3) / atr, 3),
                }
        if bull_fvg is not None and bear_fvg is not None:
            break

    # Objective base-plus-impulse demand/supply zones (impulse body >= 1.2 * ATR)
    fresh_demand = None
    fresh_supply = None
    for i in range(n - 1, max(1, n - max_age_bars - 1), -1):
        bo, bh, bl, bc = ohlc_bars[i - 1]
        io, _, _, ic = ohlc_bars[i]
        imp_body = ic - io
        if fresh_demand is None and imp_body >= (1.2 * atr) and (bh - bl) <= (1.2 * atr):
            later_closes = [b[3] for b in ohlc_bars[i + 1:]] if i + 1 < n else []
            touches = sum(1 for b in ohlc_bars[i + 1:] if b[2] <= bh and b[2] >= bl)
            if not any(c < bl for c in later_closes) and touches <= 2:
                fresh_demand = {
                    "low": round(bl, 2), "high": round(bh, 2),
                    "age_bars": n - 1 - i, "touch_count": touches,
                }
        if fresh_supply is None and (-imp_body) >= (1.2 * atr) and (bh - bl) <= (1.2 * atr):
            later_closes = [b[3] for b in ohlc_bars[i + 1:]] if i + 1 < n else []
            touches = sum(1 for b in ohlc_bars[i + 1:] if b[1] >= bl and b[1] <= bh)
            if not any(c > bh for c in later_closes) and touches <= 2:
                fresh_supply = {
                    "low": round(bl, 2), "high": round(bh, 2),
                    "age_bars": n - 1 - i, "touch_count": touches,
                }
        if fresh_demand is not None and fresh_supply is not None:
            break

    return {
        "bullish_fvg": bull_fvg,
        "bearish_fvg": bear_fvg,
        "fresh_demand": fresh_demand,
        "fresh_supply": fresh_supply,
    }


def classify_derivatives_oi(
    fut_price_chg_pct: float,
    fut_oi_chg_pct: Optional[float],
    call_oi_chg_pct: Optional[float],
    put_oi_chg_pct: Optional[float],
    snapshot_age_sec: float = 0.0,
    max_stale_sec: float = 180.0,
    is_roll_window: bool = False,
) -> Dict[str, Any]:
    """
    Classifies futures price/OI quadrant and option writer unwinding.
    Flags stale snapshots and contract-roll windows so OI drops are not misread as unwinding.
    """
    if fut_oi_chg_pct is None or snapshot_age_sec > max_stale_sec:
        return {
            "status": "UNAVAILABLE",
            "quadrant": "UNAVAILABLE",
            "call_writer_unwinding": False,
            "put_writer_unwinding": False,
            "supports_ce": False,
            "supports_pe": False,
            "stale": snapshot_age_sec > max_stale_sec,
            "roll_window": is_roll_window,
        }

    if fut_price_chg_pct >= 0.15:
        quad = "LONG_BUILDUP" if fut_oi_chg_pct >= 0.0 else "SHORT_COVERING"
    elif fut_price_chg_pct <= -0.15:
        quad = "SHORT_BUILDUP" if fut_oi_chg_pct >= 0.0 else "LONG_UNWINDING"
    else:
        quad = "NEUTRAL"

    # Suppress unwinding signals during expiry roll window
    c_unwind = (not is_roll_window) and (call_oi_chg_pct is not None and call_oi_chg_pct <= -2.0 and fut_price_chg_pct > 0)
    p_unwind = (not is_roll_window) and (put_oi_chg_pct is not None and put_oi_chg_pct <= -2.0 and fut_price_chg_pct < 0)

    return {
        "status": "OK",
        "quadrant": quad,
        "call_writer_unwinding": c_unwind,
        "put_writer_unwinding": p_unwind,
        "supports_ce": quad == "LONG_BUILDUP" or c_unwind,
        "supports_pe": quad == "SHORT_BUILDUP" or p_unwind,
        "stale": False,
        "roll_window": is_roll_window,
    }


def classify_market_regime(
    nifty_spot: float,
    nifty_vwap: float,
    nifty_ema_slope_pct: float,
    india_vix: Optional[float],
    whipsaw_crosses: int = 0,
    is_event_day: bool = False,
) -> Dict[str, Any]:
    """
    Deterministic market regime classifier.
    Outputs one of: TRENDING, RANGEBOUND, HIGH_VOL_CHOP, EVENT_RISK.
    """
    if is_event_day:
        return {"regime": "EVENT_RISK", "direction": "NONE", "allow_entries": False}

    if india_vix is not None and india_vix >= 22.0 and whipsaw_crosses >= 2:
        return {"regime": "HIGH_VOL_CHOP", "direction": "NONE", "allow_entries": False}

    if nifty_spot <= 0 or nifty_vwap <= 0:
        return {"regime": "RANGEBOUND", "direction": "NONE", "allow_entries": False}

    dist_pct = ((nifty_spot - nifty_vwap) / nifty_vwap) * 100.0
    if whipsaw_crosses >= 3 or abs(dist_pct) < 0.12 or abs(nifty_ema_slope_pct) < 0.03:
        return {"regime": "RANGEBOUND", "direction": "NONE", "allow_entries": False}

    if dist_pct >= 0.12 and nifty_ema_slope_pct > 0:
        return {"regime": "TRENDING", "direction": "BULLISH", "allow_entries": True}
    if dist_pct <= -0.12 and nifty_ema_slope_pct < 0:
        return {"regime": "TRENDING", "direction": "BEARISH", "allow_entries": True}

    return {"regime": "RANGEBOUND", "direction": "NONE", "allow_entries": False}
