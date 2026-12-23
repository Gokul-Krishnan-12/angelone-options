"""
Unified Causal RS-VCP-OI Strategy Engine (Deterministic Entry & Exit Spec).
All hypotheses and thresholds are explicit, configurable, and testable via ablation.
"""

from dataclasses import dataclass, field
from datetime import time as dt_time
from typing import Dict, Any, List, Optional, Tuple
from smartapi_trader.strategy.rs_vcp_oi.quant_features import (
    compute_r_factor,
    compute_bbw_compression,
    detect_causal_zones_and_fvg,
    classify_derivatives_oi,
    classify_market_regime,
)
from smartapi_trader.strategy.rs_vcp_oi.option_selector import OptionCandidate, select_option_contract


@dataclass
class RSVCPConfig:
    morning_start: dt_time = dt_time(9, 30)
    morning_end: dt_time = dt_time(10, 30)
    afternoon_start: dt_time = dt_time(13, 30)
    afternoon_end: dt_time = dt_time(15, 0)
    eod_square_off: dt_time = dt_time(15, 10)
    min_r_factor: float = 0.85
    min_rvol: float = 1.50
    max_bbw_percentile: float = 0.25
    require_oi_confirmation: bool = True
    expected_move_atr_mult: float = 1.50
    initial_premium_sl_pct: float = 0.25
    trail_activation_r: float = 1.0
    trail_distance_r: float = 0.8
    time_stop_mins: float = 60.0
    time_stop_min_r: float = 0.5
    max_hold_mins: float = 120.0
    min_reward_to_friction: float = 3.0


@dataclass
class TradeSignalPlan:
    symbol: str
    direction: str  # "CE" or "PE"
    setup_type: str  # "VCP_ORB" or "PULLBACK_RETEST"
    r_factor: float
    regime: str
    option: Dict[str, Any]
    entry_price: float
    initial_stop_loss: float
    underlying_invalidation: float
    max_hold_mins: float
    time_stop_mins: float
    diagnostics: Dict[str, Any] = field(default_factory=dict)


def _in_entry_window(now_time: dt_time, cfg: RSVCPConfig) -> bool:
    return (cfg.morning_start <= now_time <= cfg.morning_end) or (cfg.afternoon_start <= now_time <= cfg.afternoon_end)


def evaluate_rs_vcp_oi_setup(
    symbol: str,
    now_time_ist: dt_time,
    spot: float,
    vwap: float,
    orb_high: float,
    orb_low: float,
    completed_ohlc: List[Tuple[float, float, float, float]],
    atr: float,
    atr_pct: float,
    stock_return_pct: float,
    nifty_return_pct: float,
    sector_return_pct: float,
    tod_rvol: float,
    momentum_persistence: float,
    nifty_spot: float,
    nifty_vwap: float,
    nifty_ema_slope_pct: float,
    india_vix: Optional[float],
    fut_price_chg_pct: float,
    fut_oi_chg_pct: Optional[float],
    call_oi_chg_pct: Optional[float],
    put_oi_chg_pct: Optional[float],
    option_candidates: List[OptionCandidate],
    snapshot_age_sec: float = 0.0,
    is_roll_window: bool = False,
    whipsaw_crosses: int = 0,
    is_event_day: bool = False,
    trade_date: Optional[str] = None,
    cfg: Optional[RSVCPConfig] = None,
) -> Tuple[Optional[TradeSignalPlan], List[str]]:
    """
    Runs the full deterministic causal RS-VCP-OI funnel.
    Returns (TradeSignalPlan_or_None, reasons).
    """
    c = cfg or RSVCPConfig()
    reasons: List[str] = []

    if not _in_entry_window(now_time_ist, c):
        return None, [f"Outside entry windows (current={now_time_ist.strftime('%H:%M')})"]

    regime_info = classify_market_regime(
        nifty_spot=nifty_spot,
        nifty_vwap=nifty_vwap,
        nifty_ema_slope_pct=nifty_ema_slope_pct,
        india_vix=india_vix,
        whipsaw_crosses=whipsaw_crosses,
        is_event_day=is_event_day,
    )
    if not regime_info["allow_entries"]:
        return None, [f"Regime gate blocked: {regime_info['regime']}"]

    direction = "CE" if regime_info["direction"] == "BULLISH" else "PE"
    if tod_rvol < c.min_rvol:
        return None, [f"RVOL {tod_rvol:.2f} < min {c.min_rvol:.2f}"]

    rf = compute_r_factor(
        stock_return_pct=stock_return_pct,
        nifty_return_pct=nifty_return_pct,
        sector_return_pct=sector_return_pct,
        atr_pct=atr_pct,
        tod_rvol=tod_rvol,
        momentum_persistence=momentum_persistence,
    )
    aligned_r = rf["r_factor"] if direction == "CE" else -rf["r_factor"]
    if aligned_r < c.min_r_factor:
        return None, [f"Aligned R-Factor {aligned_r:.2f} < min {c.min_r_factor:.2f}"]

    if len(completed_ohlc) < 6 or atr <= 0:
        return None, ["Insufficient completed candles or invalid ATR"]

    closes = [b[3] for b in completed_ohlc]
    last_close = closes[-1]
    bbw = compute_bbw_compression(closes)
    zones = detect_causal_zones_and_fvg(completed_ohlc, atr)

    setup_type = None
    invalidation = 0.0
    if direction == "CE":
        if last_close > orb_high and last_close > vwap and bbw.get("bbw_percentile", 1.0) <= c.max_bbw_percentile:
            setup_type = "VCP_ORB"
            invalidation = max(vwap, orb_high - 0.35 * atr)
        elif last_close > vwap and (zones["fresh_demand"] or zones["bullish_fvg"]):
            z = zones["fresh_demand"] or zones["bullish_fvg"]
            z_low = z.get("low", z.get("bottom", vwap))
            z_high = z.get("high", z.get("top", vwap))
            if z_low <= completed_ohlc[-1][2] <= z_high + 0.3 * atr and last_close > completed_ohlc[-1][0]:
                setup_type = "PULLBACK_RETEST"
                invalidation = min(vwap, z_low)
    else:
        if last_close < orb_low and last_close < vwap and bbw.get("bbw_percentile", 1.0) <= c.max_bbw_percentile:
            setup_type = "VCP_ORB"
            invalidation = min(vwap, orb_low + 0.35 * atr)
        elif last_close < vwap and (zones["fresh_supply"] or zones["bearish_fvg"]):
            z = zones["fresh_supply"] or zones["bearish_fvg"]
            z_low = z.get("low", z.get("bottom", vwap))
            z_high = z.get("high", z.get("top", vwap))
            if z_low - 0.3 * atr <= completed_ohlc[-1][1] <= z_high and last_close < completed_ohlc[-1][0]:
                setup_type = "PULLBACK_RETEST"
                invalidation = max(vwap, z_high)

    if setup_type is None:
        return None, ["No causal VCP/ORB or fresh pullback/retest trigger confirmed"]

    oi_info = classify_derivatives_oi(
        fut_price_chg_pct=fut_price_chg_pct,
        fut_oi_chg_pct=fut_oi_chg_pct,
        call_oi_chg_pct=call_oi_chg_pct,
        put_oi_chg_pct=put_oi_chg_pct,
        snapshot_age_sec=snapshot_age_sec,
        is_roll_window=is_roll_window,
    )
    if c.require_oi_confirmation:
        if direction == "CE" and not oi_info["supports_ce"]:
            return None, [f"Derivatives OI gate blocked CE: quadrant={oi_info['quadrant']}"]
        if direction == "PE" and not oi_info["supports_pe"]:
            return None, [f"Derivatives OI gate blocked PE: quadrant={oi_info['quadrant']}"]

    expected_move = atr * c.expected_move_atr_mult
    selected, opt_rejections = select_option_contract(
        candidates=option_candidates,
        spot=spot,
        option_type=direction,
        expected_underlying_move=expected_move,
        max_hold_mins=c.max_hold_mins,
        min_reward_to_friction=c.min_reward_to_friction,
        trade_date=trade_date,
    )
    if selected is None:
        reasons.extend(opt_rejections or ["No liquid ATM/1-ITM option passed friction gate"])
        return None, reasons

    entry_price = float(selected["ask"])
    initial_sl = round(max(0.05, entry_price * (1.0 - c.initial_premium_sl_pct)), 2)

    return TradeSignalPlan(
        symbol=symbol.upper(),
        direction=direction,
        setup_type=setup_type,
        r_factor=aligned_r,
        regime=regime_info["regime"],
        option=selected,
        entry_price=entry_price,
        initial_stop_loss=initial_sl,
        underlying_invalidation=round(invalidation, 2),
        max_hold_mins=c.max_hold_mins,
        time_stop_mins=c.time_stop_mins,
        diagnostics={"r_factor_detail": rf, "bbw": bbw, "oi": oi_info, "zones": zones},
    ), []


def should_exit_position(
    now_time_ist: dt_time,
    elapsed_mins: float,
    entry_price: float,
    current_bid: float,
    peak_bid: float,
    stop_loss: float,
    underlying_spot: float,
    underlying_invalidation: float,
    direction: str,
    cfg: Optional[RSVCPConfig] = None,
) -> Tuple[bool, str, float]:
    """
    Deterministic exit engine returning (should_exit, reason, updated_stop_loss).
    Never assumes linear option payoff; uses executable bid-side quote.
    """
    c = cfg or RSVCPConfig()
    unit_risk = max(0.05, entry_price * c.initial_premium_sl_pct)
    cur_r = (current_bid - entry_price) / unit_risk
    peak_r = (peak_bid - entry_price) / unit_risk

    new_sl = stop_loss
    if peak_r >= c.trail_activation_r:
        trail_candidate = round(entry_price + ((peak_r - c.trail_distance_r) * unit_risk), 2)
        if trail_candidate > new_sl:
            new_sl = trail_candidate

    if now_time_ist >= c.eod_square_off:
        return True, "EOD_SQUARE_OFF_1510", new_sl
    if current_bid <= new_sl:
        return True, "PREMIUM_STOP_OR_TRAIL_HIT", new_sl
    if underlying_invalidation > 0 and underlying_spot > 0:
        if direction.upper() == "CE" and underlying_spot < underlying_invalidation:
            return True, "UNDERLYING_STRUCTURE_INVALIDATED", new_sl
        if direction.upper() == "PE" and underlying_spot > underlying_invalidation:
            return True, "UNDERLYING_STRUCTURE_INVALIDATED", new_sl
    if elapsed_mins >= c.max_hold_mins:
        return True, "MAX_HOLD_DURATION_EXCEEDED", new_sl
    if elapsed_mins >= c.time_stop_mins and cur_r < c.time_stop_min_r:
        return True, "TIME_STOP_STALLED", new_sl
    return False, "", new_sl
