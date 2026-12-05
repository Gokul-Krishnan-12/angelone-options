"""
Strategy B: Intraday Institutional Equity Cash (MIS) Breakout & AVWAP Retest.
Eliminates stock-option theta bleed and 0.15% option sell STT by trading
top-50 liquid F&O equities in Cash (0.025% sell STT, tight <0.05% spreads).
"""

from typing import Dict, Any, List, Optional


class IntradayEquityAVWAPStrategy:
    """Evaluates compression breakout + low-volume pullback retest to VWAP/breakout level."""

    def __init__(self, risk_per_trade_pct: float = 0.01, max_rr: float = 2.0):
        self.risk_per_trade_pct = risk_per_trade_pct
        self.max_rr = max_rr

    @staticmethod
    def evaluate_bar_sequence(
        bars: List[Dict[str, Any]],
        ifs_score: float,
        sector_breadth_pct: float = 60.0,
        data_integrity_ok: bool = True
    ) -> Optional[Dict[str, Any]]:
        """
        Expects chronological 5m/15m bars with keys: open, high, low, close, volume, vwap, atr.
        Returns a deterministic spot-anchored trade plan or None.
        """
        if not data_integrity_ok or len(bars) < 12 or abs(ifs_score) < 55.0:
            return None

        cur = bars[-1]
        prev = bars[-2]
        atr = float(cur.get("atr", 0.0) or 0.0)
        vwap = float(cur.get("vwap", 0.0) or 0.0)
        if atr <= 0 or vwap <= 0:
            return None

        avg_vol = sum(float(b["volume"]) for b in bars[-11:-1]) / 10.0
        if avg_vol <= 0:
            return None

        # Long: breakout above recent 10-bar high on >= 1.6x vol, or clean VWAP retest
        recent_high = max(float(b["high"]) for b in bars[-11:-2])
        recent_low = min(float(b["low"]) for b in bars[-11:-2])

        if ifs_score > 0 and sector_breadth_pct >= 55.0:
            is_breakout = float(prev["close"]) > recent_high and float(prev["volume"]) >= 1.6 * avg_vol
            is_retest = float(cur["low"]) <= max(vwap, recent_high) and float(cur["close"]) > vwap and float(cur["volume"]) < float(prev["volume"])
            if is_breakout and is_retest:
                entry = float(cur["close"])
                sl = round(min(float(cur["low"]), float(prev["low"])) - 0.15 * atr, 2)
                risk = entry - sl
                if risk <= 0:
                    return None
                return {
                    "direction": "LONG",
                    "entry_price": entry,
                    "stop_loss": sl,
                    "target_1": round(entry + risk * 1.8, 2),
                    "target_2": round(entry + risk * 2.5, 2),
                    "risk_per_share": round(risk, 2),
                    "setup_type": "EQUITY_AVWAP_RETEST_LONG"
                }

        if ifs_score < 0 and sector_breadth_pct <= 45.0:
            is_breakdown = float(prev["close"]) < recent_low and float(prev["volume"]) >= 1.6 * avg_vol
            is_retest = float(cur["high"]) >= min(vwap, recent_low) and float(cur["close"]) < vwap and float(cur["volume"]) < float(prev["volume"])
            if is_breakdown and is_retest:
                entry = float(cur["close"])
                sl = round(max(float(cur["high"]), float(prev["high"])) + 0.15 * atr, 2)
                risk = sl - entry
                if risk <= 0:
                    return None
                return {
                    "direction": "SHORT",
                    "entry_price": entry,
                    "stop_loss": sl,
                    "target_1": round(entry - risk * 1.8, 2),
                    "target_2": round(entry - risk * 2.5, 2),
                    "risk_per_share": round(risk, 2),
                    "setup_type": "EQUITY_AVWAP_RETEST_SHORT"
                }
        return None

