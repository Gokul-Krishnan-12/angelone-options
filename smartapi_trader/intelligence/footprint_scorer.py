"""
Institutional Footprint Scorer (IIE).
Implements the 90-point Evening Score + 10-point Live Confirmation Score:
- Bullish and Bearish scored separately
- Evening shortlist requires >= 60 / 90
- Live confirmation (+10 Futures vol spike + OI change) required before entry
- CVD and book imbalance logged only (not scored until empirically validated)
- Missing data scores 0 and is explicitly flagged
- FII/DII & participant OI used as market bias filter only
"""

from typing import Dict, Any, List, Optional


class InstitutionalFootprintScorer:
    """Computes separate Bullish/Bearish Evening (90) + Live (10) Institutional Footprint Scores."""

    @staticmethod
    def score_evening(
        price_change_pct: Optional[float] = None,
        delivery_pct: Optional[float] = None,
        delivery_qty_ratio_20d: Optional[float] = None,
        fut_quadrant: Optional[str] = None,
        bulk_block_net_side: Optional[str] = None,
        option_oi_shift_bias: Optional[str] = None,
        close_above_vwap_and_avwap: Optional[bool] = None,
        high_volume_day: Optional[bool] = None,
    ) -> Dict[str, Any]:
        bull = 0.0
        bear = 0.0
        missing: List[str] = []
        components: Dict[str, Dict[str, float]] = {
            "delivery": {"bull": 0.0, "bear": 0.0},
            "futures_oi": {"bull": 0.0, "bear": 0.0},
            "bulk_block": {"bull": 0.0, "bear": 0.0},
            "option_oi_shift": {"bull": 0.0, "bear": 0.0},
            "vwap_avwap": {"bull": 0.0, "bear": 0.0},
        }

        # 1. Delivery % and delivery qty vs 20-day avg, read with price direction (+20)
        if price_change_pct is None or delivery_pct is None or delivery_qty_ratio_20d is None:
            missing.append("delivery_data")
        elif delivery_pct >= 50.0 and delivery_qty_ratio_20d >= 1.5:
            if price_change_pct > 0:
                components["delivery"]["bull"] = 20.0
                bull += 20.0
            elif price_change_pct < 0:
                components["delivery"]["bear"] = 20.0
                bear += 20.0

        # 2. Futures price + OI: build-up (+25), covering/unwinding (+12)
        if not fut_quadrant:
            missing.append("futures_oi_quadrant")
        elif fut_quadrant == "LONG_BUILDUP":
            components["futures_oi"]["bull"] = 25.0
            bull += 25.0
        elif fut_quadrant == "SHORT_BUILDUP":
            components["futures_oi"]["bear"] = 25.0
            bear += 25.0
        elif fut_quadrant == "SHORT_COVERING":
            components["futures_oi"]["bull"] = 12.0
            bull += 12.0
        elif fut_quadrant == "LONG_UNWINDING":
            components["futures_oi"]["bear"] = 12.0
            bear += 12.0

        # 3. Bulk and block deals (+15)
        if not bulk_block_net_side:
            missing.append("bulk_block_deals")
        elif bulk_block_net_side.upper() == "BUY":
            components["bulk_block"]["bull"] = 15.0
            bull += 15.0
        elif bulk_block_net_side.upper() == "SELL":
            components["bulk_block"]["bear"] = 15.0
            bear += 15.0

        # 4. Call and put OI changes and shifts in major strikes (+15)
        if not option_oi_shift_bias:
            missing.append("option_oi_shift")
        elif option_oi_shift_bias.upper() == "BULLISH":
            components["option_oi_shift"]["bull"] = 15.0
            bull += 15.0
        elif option_oi_shift_bias.upper() == "BEARISH":
            components["option_oi_shift"]["bear"] = 15.0
            bear += 15.0

        # 5. Close vs VWAP and anchored VWAP on high volume (+15)
        if close_above_vwap_and_avwap is None or high_volume_day is None:
            missing.append("vwap_avwap")
        elif high_volume_day:
            if close_above_vwap_and_avwap:
                components["vwap_avwap"]["bull"] = 15.0
                bull += 15.0
            else:
                components["vwap_avwap"]["bear"] = 15.0
                bear += 15.0

        dominant_dir = "BULLISH" if bull > bear else ("BEARISH" if bear > bull else "NEUTRAL")
        dominant_score = max(bull, bear)
        return {
            "evening_bull_score": bull,
            "evening_bear_score": bear,
            "dominant_direction": dominant_dir,
            "dominant_evening_score": dominant_score,
            "shortlisted": dominant_score >= 60.0,
            "components": components,
            "missing_fields": missing,
        }

    @classmethod
    def evaluate_entry(
        cls,
        evening_result: Dict[str, Any],
        live_fut_vol_spike: Optional[bool] = None,
        live_fut_oi_aligned: Optional[bool] = None,
        cvd_zscore: Optional[float] = None,
        l2_book_imbalance: Optional[float] = None,
        market_bias: str = "NEUTRAL",
        data_integrity_ok: bool = True,
    ) -> Dict[str, Any]:
        missing = list(evening_result.get("missing_fields", []))
        if not data_integrity_ok:
            return {
                **evening_result,
                "live_score": 0.0,
                "total_score": evening_result.get("dominant_evening_score", 0.0),
                "live_confirmed": False,
                "entry_allowed": False,
                "market_bias": market_bias,
                "logged_only": {"cvd_zscore": cvd_zscore, "l2_book_imbalance": l2_book_imbalance},
                "missing_fields": missing + ["data_integrity_failed"],
            }

        live_score = 0.0
        if live_fut_vol_spike is None or live_fut_oi_aligned is None:
            missing.append("live_futures_confirmation")
        elif live_fut_vol_spike and live_fut_oi_aligned:
            live_score = 10.0

        live_confirmed = live_score == 10.0
        shortlisted = bool(evening_result.get("shortlisted", False))
        dom_dir = evening_result.get("dominant_direction", "NEUTRAL")
        bias_ok = (market_bias == "NEUTRAL") or (market_bias == dom_dir)

        return {
            **evening_result,
            "live_score": live_score,
            "total_score": evening_result.get("dominant_evening_score", 0.0) + live_score,
            "live_confirmed": live_confirmed,
            "market_bias": market_bias,
            "entry_allowed": bool(shortlisted and live_confirmed and bias_ok),
            "logged_only": {
                "cvd_zscore": cvd_zscore,
                "l2_book_imbalance": l2_book_imbalance,
            },
            "missing_fields": missing,
        }
