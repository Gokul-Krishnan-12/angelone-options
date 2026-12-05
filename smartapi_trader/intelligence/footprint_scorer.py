"""
Composite Institutional Footprint Scorer (IFS ∈ [-100, +100]).
Strictly enforces `data_integrity_ok` veto and separates [CONFIRMED_EXCHANGE]
tags from [INFERRED_MICROSTRUCTURE] tags.
"""

from typing import Dict, Any, List


class InstitutionalFootprintScorer:
    """Computes transparent additive-with-veto Institutional Footprint Score."""

    @staticmethod
    def score(
        fut_quadrant: str,
        fut_oi_delta_z: float,
        cvd_zscore: float,
        vpin: float,
        l2_touch_imbalance: float,
        above_vwap: bool,
        rs_vs_nifty_pct: float,
        eod_delivery_accum: bool = False,
        data_integrity_ok: bool = True
    ) -> Dict[str, Any]:
        if not data_integrity_ok:
            return {
                "ifs_score": 0.0,
                "direction": "NEUTRAL",
                "data_integrity_ok": False,
                "evidence_tags": ["VETO_DATA_INTEGRITY_FAILED"],
                "confirmed_exchange_tags": [],
                "inferred_microstructure_tags": []
            }

        score = 0.0
        inferred_tags: List[str] = []
        confirmed_tags: List[str] = []

        # 1. Futures OI × Price Quadrant (±25)
        oi_mult = min(1.5, max(0.5, abs(fut_oi_delta_z))) if abs(fut_oi_delta_z) > 0.5 else 0.5
        if fut_quadrant == "LONG_BUILDUP":
            score += min(25.0, 16.0 * oi_mult)
            inferred_tags.append("FUT_LONG_BUILDUP")
        elif fut_quadrant == "SHORT_BUILDUP":
            score -= min(25.0, 16.0 * oi_mult)
            inferred_tags.append("FUT_SHORT_BUILDUP")
        elif fut_quadrant == "SHORT_COVERING":
            score += 12.0
            inferred_tags.append("FUT_SHORT_COVERING")
        elif fut_quadrant == "LONG_UNWINDING":
            score -= 12.0
            inferred_tags.append("FUT_LONG_UNWINDING")

        # 2. Lee-Ready CVD + VPIN Toxicity (±20)
        if abs(cvd_zscore) >= 1.0:
            pts = min(20.0, abs(cvd_zscore) * 8.0 + (6.0 if vpin >= 0.45 else 0.0))
            score += pts if cvd_zscore > 0 else -pts
            inferred_tags.append("CVD_VPIN_BULL" if cvd_zscore > 0 else "CVD_VPIN_BEAR")

        # 3. Mode-3 L1-L3 Touch Imbalance (±15)
        if abs(l2_touch_imbalance) >= 0.25:
            pts = min(15.0, abs(l2_touch_imbalance) * 25.0)
            score += pts if l2_touch_imbalance > 0 else -pts
            inferred_tags.append("L2_BID_ABSORB" if l2_touch_imbalance > 0 else "L2_ASK_PRESSURE")

        # 4. VWAP & Relative Strength (±20)
        if above_vwap and rs_vs_nifty_pct >= 0.35:
            score += 15.0
            inferred_tags.append("VWAP_RS_LEADER")
        elif (not above_vwap) and rs_vs_nifty_pct <= -0.35:
            score -= 15.0
            inferred_tags.append("VWAP_RS_LAGGARD")

        # 5. [CONFIRMED_EXCHANGE] EOD Delivery / Bulk-Block Accumulation (±10)
        if eod_delivery_accum:
            score += 10.0 if score >= 0 else 0.0
            confirmed_tags.append("CONFIRMED_EOD_DELIVERY_ACCUM")

        score = max(-100.0, min(100.0, round(score, 2)))
        direction = "BULLISH" if score > 0 else ("BEARISH" if score < 0 else "NEUTRAL")

        return {
            "ifs_score": score,
            "direction": direction,
            "data_integrity_ok": True,
            "evidence_tags": confirmed_tags + inferred_tags,
            "confirmed_exchange_tags": confirmed_tags,
            "inferred_microstructure_tags": inferred_tags,
        }

