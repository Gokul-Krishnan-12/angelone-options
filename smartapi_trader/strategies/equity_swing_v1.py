"""
Strategy C: Institutional Cash Swing Trading (3-15 Day Hold, CNC).
Combines [CONFIRMED_EXCHANGE] NSE Delivery % (>=50%) / Bulk-Block accumulation
with Anchored VWAP reclaim and 1.5x Daily ATR structural stop.
"""

from typing import Dict, Any, Optional


class EquitySwingStrategy:
    """Evaluates daily institutional accumulation + Anchored VWAP reclaim."""

    @staticmethod
    def evaluate_daily_setup(
        close: float,
        anchored_vwap: float,
        daily_atr: float,
        delivery_pct_3d_avg: float,
        volume_ratio_20d: float,
        rs_vs_nifty_20d: float,
        has_high_event_risk: bool = False
    ) -> Optional[Dict[str, Any]]:
        if has_high_event_risk or daily_atr <= 0 or anchored_vwap <= 0:
            return None
        if delivery_pct_3d_avg >= 50.0 and close > anchored_vwap and volume_ratio_20d >= 1.4 and rs_vs_nifty_20d > 0:
            sl = round(close - (1.5 * daily_atr), 2)
            risk = close - sl
            if risk <= 0:
                return None
            return {
                "direction": "LONG",
                "entry_price": round(close, 2),
                "stop_loss": sl,
                "target_1": round(close + risk * 2.0, 2),
                "target_2": round(close + risk * 3.2, 2),
                "setup_type": "CONFIRMED_DELIVERY_AVWAP_SWING"
            }
        return None

