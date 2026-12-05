"""
Deterministic Market Regime Classifier.
Gates strategy permissions so option buying is blocked in balanced/choppy regimes.
"""

from typing import Literal

MarketRegime = Literal[
    "TREND_DISPLACEMENT",
    "LIQUIDITY_SWEEP_REVERSAL",
    "BALANCED_RANGE",
    "EXTREME_VOL_OR_EXPIRY_CHOP"
]


class MarketRegimeClassifier:
    """Classifies current market state from ADX, VIX, Initial Balance, and Futures CVD."""

    @staticmethod
    def classify(
        adx_15m: float,
        india_vix: float,
        outside_initial_balance: bool,
        cvd_zscore: float,
        is_sweep_reclaim: bool = False,
        is_0dte_pinned: bool = False
    ) -> MarketRegime:
        if india_vix > 26.0 or is_0dte_pinned:
            return "EXTREME_VOL_OR_EXPIRY_CHOP"
        if is_sweep_reclaim and abs(cvd_zscore) >= 1.0:
            return "LIQUIDITY_SWEEP_REVERSAL"
        if outside_initial_balance and adx_15m >= 22.0 and abs(cvd_zscore) >= 0.8 and 10.5 <= india_vix <= 24.5:
            return "TREND_DISPLACEMENT"
        return "BALANCED_RANGE"

