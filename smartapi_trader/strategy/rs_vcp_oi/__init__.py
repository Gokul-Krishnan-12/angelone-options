"""
RS-VCP-OI Flagship Deterministic Stock Options Buying Engine.

Combines strictly causal components:
- Stage 0: Session, Market Regime & E-4 Physical-Settlement Guards
- Stage 1: Time-of-Day Normalized RVOL & Volatility-Normalized R-Factor
- Stage 2: VCP/ATR Compression, Causal ORB / Pullback & Demand/Supply Zones
- Stage 3: Futures Price/OI Quadrant & ATM Option Writer Unwinding
- Stage 4: Greeks-Aware ATM/1-ITM Option Selection + Friction-Adjusted Expectancy Gate
- Stage 5: Optional Non-Blocking Secondary AI Conviction Filter
"""

from smartapi_trader.strategy.rs_vcp_oi.quant_features import (
    compute_atr,
    compute_tod_rvol,
    compute_r_factor,
    compute_bbw_compression,
    detect_causal_zones_and_fvg,
    classify_derivatives_oi,
    classify_market_regime,
)
from smartapi_trader.strategy.rs_vcp_oi.option_selector import (
    OptionCandidate,
    bs_price_and_greeks,
    implied_volatility_bs,
    select_option_contract,
)
from smartapi_trader.strategy.rs_vcp_oi.ai_conviction_filter import (
    AIConvictionResult,
    validate_ai_conviction_json,
    apply_ai_size_modifier,
    evaluate_with_ai_filter,
)
from smartapi_trader.strategy.rs_vcp_oi.engine import (
    RSVCPConfig,
    TradeSignalPlan,
    evaluate_rs_vcp_oi_setup,
    should_exit_position,
)

__all__ = [
    "compute_atr",
    "compute_tod_rvol",
    "compute_r_factor",
    "compute_bbw_compression",
    "detect_causal_zones_and_fvg",
    "classify_derivatives_oi",
    "classify_market_regime",
    "OptionCandidate",
    "bs_price_and_greeks",
    "implied_volatility_bs",
    "select_option_contract",
    "AIConvictionResult",
    "validate_ai_conviction_json",
    "apply_ai_size_modifier",
    "evaluate_with_ai_filter",
    "RSVCPConfig",
    "TradeSignalPlan",
    "evaluate_rs_vcp_oi_setup",
    "should_exit_position",
]
