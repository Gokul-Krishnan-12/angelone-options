"""
Black-Scholes Greeks & Friction-Adjusted Option Contract Selector.
Enforces:
- ATM / 1-step ITM preference (|delta| in [0.50, 0.65])
- E-4 physical-settlement blackout for single-stock options
- Real bid/ask spread, OI, volume, and IV percentile guards
- Date-aware round-trip cost + spread + slippage + expected theta gate
"""

import math
from dataclasses import dataclass
from typing import Dict, Any, List, Optional, Tuple
from smartapi_trader.utils.charges import calculate_round_trip_option_breakeven_pts


def _norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def _norm_pdf(x: float) -> float:
    return math.exp(-0.5 * x * x) / math.sqrt(2.0 * math.pi)


def bs_price_and_greeks(
    spot: float,
    strike: float,
    time_to_expiry_years: float,
    iv: float,
    rate: float = 0.065,
    option_type: str = "CE",
) -> Dict[str, float]:
    """Computes European Black-Scholes option price and Greeks (theta per calendar day, vega per 1% IV)."""
    t = max(time_to_expiry_years, 1e-6)
    sigma = max(iv, 1e-4)
    s = max(spot, 1e-6)
    k = max(strike, 1e-6)
    sqrt_t = math.sqrt(t)

    d1 = (math.log(s / k) + (rate + 0.5 * sigma * sigma) * t) / (sigma * sqrt_t)
    d2 = d1 - sigma * sqrt_t
    is_call = option_type.upper() == "CE"

    if is_call:
        price = s * _norm_cdf(d1) - k * math.exp(-rate * t) * _norm_cdf(d2)
        delta = _norm_cdf(d1)
        theta_annual = (
            -(s * _norm_pdf(d1) * sigma) / (2.0 * sqrt_t)
            - rate * k * math.exp(-rate * t) * _norm_cdf(d2)
        )
    else:
        price = k * math.exp(-rate * t) * _norm_cdf(-d2) - s * _norm_cdf(-d1)
        delta = _norm_cdf(d1) - 1.0
        theta_annual = (
            -(s * _norm_pdf(d1) * sigma) / (2.0 * sqrt_t)
            + rate * k * math.exp(-rate * t) * _norm_cdf(-d2)
        )

    gamma = _norm_pdf(d1) / (s * sigma * sqrt_t)
    vega_per_1pct = (s * _norm_pdf(d1) * sqrt_t) / 100.0
    return {
        "price": round(max(0.0, price), 4),
        "delta": round(delta, 4),
        "gamma": round(gamma, 6),
        "theta_per_day": round(theta_annual / 365.0, 4),
        "vega_per_1pct": round(vega_per_1pct, 4),
    }


def implied_volatility_bs(
    market_price: float,
    spot: float,
    strike: float,
    time_to_expiry_years: float,
    option_type: str = "CE",
    rate: float = 0.065,
) -> Optional[float]:
    """Solves implied volatility via bounded bisection; returns None if quote violates intrinsic bounds."""
    if market_price <= 0 or spot <= 0 or strike <= 0 or time_to_expiry_years <= 0:
        return None
    intrinsic = max(0.0, spot - strike) if option_type.upper() == "CE" else max(0.0, strike - spot)
    if market_price < intrinsic * 0.99:
        return None

    low, high = 0.02, 2.50
    for _ in range(40):
        mid = 0.5 * (low + high)
        val = bs_price_and_greeks(spot, strike, time_to_expiry_years, mid, rate, option_type)["price"]
        if abs(val - market_price) < 0.01:
            return round(mid, 4)
        if val < market_price:
            low = mid
        else:
            high = mid
    return round(0.5 * (low + high), 4)


@dataclass
class OptionCandidate:
    tradingsymbol: str
    symboltoken: str
    strike: float
    option_type: str
    expiry: str
    dte_days: int
    lot_size: int
    bid: float
    ask: float
    ltp: float
    oi: int
    volume: int
    iv_percentile: Optional[float] = None
    delta: Optional[float] = None
    gamma: Optional[float] = None
    theta_per_day: Optional[float] = None
    vega_per_1pct: Optional[float] = None


def select_option_contract(
    candidates: List[OptionCandidate],
    spot: float,
    option_type: str,
    expected_underlying_move: float,
    max_hold_mins: float = 45.0,
    min_dte_days: int = 5,
    max_spread_pct: float = 1.0,
    min_oi: int = 50000,
    min_volume: int = 1000,
    min_premium: float = 15.0,
    max_iv_percentile: float = 70.0,
    delta_band: Tuple[float, float] = (0.50, 0.65),
    min_reward_to_friction: float = 3.0,
    slippage_pts_round_trip: float = 0.20,
    trade_date: Optional[str] = None,
) -> Tuple[Optional[Dict[str, Any]], List[str]]:
    """
    Selects the highest-quality liquid ATM / 1-ITM option that passes every hard gate.
    Returns (selected_dict_or_None, rejection_reasons).
    """
    opt_t = option_type.upper()
    rejections: List[str] = []
    scored: List[Tuple[float, Dict[str, Any]]] = []

    for c in candidates:
        if c.option_type.upper() != opt_t:
            continue
        if c.dte_days < min_dte_days:
            rejections.append(f"{c.tradingsymbol}: DTE {c.dte_days} < {min_dte_days} (E-4 physical settlement guard)")
            continue
        if c.bid <= 0 or c.ask <= 0 or c.ask < c.bid:
            rejections.append(f"{c.tradingsymbol}: invalid bid/ask ({c.bid}/{c.ask})")
            continue
        mid = 0.5 * (c.bid + c.ask)
        spread = c.ask - c.bid
        spread_pct = (spread / mid) * 100.0 if mid > 0 else 999.0
        if spread_pct > max_spread_pct:
            rejections.append(f"{c.tradingsymbol}: spread {spread_pct:.2f}% > {max_spread_pct:.2f}%")
            continue
        if c.ask < min_premium:
            rejections.append(f"{c.tradingsymbol}: premium ₹{c.ask:.2f} < min ₹{min_premium:.2f}")
            continue
        if c.oi < min_oi or c.volume < min_volume:
            rejections.append(f"{c.tradingsymbol}: illiquid (OI={c.oi}, Vol={c.volume})")
            continue
        if c.iv_percentile is not None and c.iv_percentile > max_iv_percentile:
            rejections.append(f"{c.tradingsymbol}: IVP {c.iv_percentile:.1f} > {max_iv_percentile:.1f}")
            continue

        # Compute Black-Scholes Greeks when missing
        t_years = max(c.dte_days, 1) / 365.0
        iv_val = implied_volatility_bs(mid, spot, c.strike, t_years, opt_t)
        greeks = bs_price_and_greeks(spot, c.strike, t_years, iv_val, option_type=opt_t) if iv_val else None

        abs_delta = abs(c.delta) if c.delta is not None else (abs(greeks["delta"]) if greeks else None)
        theta_day = c.theta_per_day if c.theta_per_day is not None else (greeks["theta_per_day"] if greeks else 0.0)
        gamma_val = c.gamma if c.gamma is not None else (greeks["gamma"] if greeks else 0.0)
        vega_val = c.vega_per_1pct if c.vega_per_1pct is not None else (greeks["vega_per_1pct"] if greeks else 0.0)

        if abs_delta is None or not (delta_band[0] <= abs_delta <= delta_band[1]):
            rejections.append(f"{c.tradingsymbol}: |delta|={abs_delta} outside {delta_band}")
            continue

        # Date-aware statutory + spread + slippage + expected theta friction gate
        be_pts = calculate_round_trip_option_breakeven_pts(
            entry_price=c.ask,
            quantity=c.lot_size,
            spread_pts=spread,
            slippage_pts_round_trip=slippage_pts_round_trip,
            exchange="NFO",
            trade_date=trade_date,
        )
        hold_days = max_hold_mins / 375.0  # NSE trading session ~375 mins
        expected_theta_cost = abs(theta_day) * hold_days
        total_friction_pts = be_pts + expected_theta_cost
        expected_opt_gain = (expected_underlying_move * abs_delta) + (0.5 * gamma_val * (expected_underlying_move ** 2))

        if total_friction_pts <= 0 or expected_opt_gain < (min_reward_to_friction * total_friction_pts):
            rejections.append(
                f"{c.tradingsymbol}: expected gain ₹{expected_opt_gain:.2f} < "
                f"{min_reward_to_friction:.1f}x friction ₹{total_friction_pts:.2f}"
            )
            continue

        # Rank: prefer tightest spread, delta near 0.57, and highest reward/friction
        rank_score = (expected_opt_gain / total_friction_pts) - (spread_pct * 2.0) - (abs(abs_delta - 0.57) * 5.0)
        scored.append((rank_score, {
            "tradingsymbol": c.tradingsymbol,
            "symboltoken": c.symboltoken,
            "strike": c.strike,
            "option_type": opt_t,
            "expiry": c.expiry,
            "dte_days": c.dte_days,
            "lot_size": c.lot_size,
            "bid": c.bid,
            "ask": c.ask,
            "mid": round(mid, 2),
            "spread_pct": round(spread_pct, 3),
            "oi": c.oi,
            "volume": c.volume,
            "iv": iv_val,
            "iv_percentile": c.iv_percentile,
            "delta": round(abs_delta if opt_t == "CE" else -abs_delta, 4),
            "gamma": round(gamma_val, 6),
            "theta_per_day": round(theta_day, 4),
            "vega_per_1pct": round(vega_val, 4),
            "breakeven_pts": round(be_pts, 3),
            "expected_theta_cost_pts": round(expected_theta_cost, 3),
            "expected_option_gain_pts": round(expected_opt_gain, 3),
            "reward_to_friction": round(expected_opt_gain / total_friction_pts, 2),
        }))

    if not scored:
        return None, rejections
    scored.sort(key=lambda x: x[0], reverse=True)
    return scored[0][1], rejections
