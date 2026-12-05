"""
Futures & Options Open Interest Analytics ([INFERRED_MICROSTRUCTURE]).
Integrates dormant SmartConnect SDK endpoints (getOIData, optionGreek, putCallRatio)
throttled cleanly through SmartAPIRateLimiter.
"""

from typing import Dict, Any, List, Optional
from smartapi_trader.utils.smartapi_throttle import SMARTAPI_RATE_LIMITER
from smartapi_trader.utils.logger import logger


class OIAnalyticsEngine:
    """Computes Futures ΔPrice × ΔOI quadrants and Strike ΔOI writer-trap signals."""

    @staticmethod
    def classify_futures_oi_quadrant(price_delta: float, oi_delta: int) -> str:
        if price_delta > 0 and oi_delta > 0:
            return "LONG_BUILDUP"
        if price_delta < 0 and oi_delta > 0:
            return "SHORT_BUILDUP"
        if price_delta > 0 and oi_delta < 0:
            return "SHORT_COVERING"
        if price_delta < 0 and oi_delta < 0:
            return "LONG_UNWINDING"
        return "NEUTRAL"

    @staticmethod
    def fetch_historical_oi(smart_api: Any, exchange: str, token: str, interval: str, fromdate: str, todate: str) -> List[Dict[str, Any]]:
        """Throttled wrapper around dormant SmartConnect.getOIData()."""
        if not smart_api or not hasattr(smart_api, "getOIData"):
            return []
        SMARTAPI_RATE_LIMITER.wait_candle()
        try:
            res = smart_api.getOIData({
                "exchange": exchange,
                "symboltoken": str(token),
                "interval": interval,
                "fromdate": fromdate,
                "todate": todate
            })
            if isinstance(res, dict) and res.get("status"):
                return res.get("data") or []
        except Exception as e:
            logger.debug(f"[OI_ANALYTICS] getOIData failed for {token}: {e}")
        return []

    @staticmethod
    def fetch_option_greeks(smart_api: Any, underlying: str, expiry_ddmmmyyyy: str) -> List[Dict[str, Any]]:
        """Throttled wrapper around dormant SmartConnect.optionGreek()."""
        if not smart_api or not hasattr(smart_api, "optionGreek"):
            return []
        SMARTAPI_RATE_LIMITER.wait_rest()
        try:
            res = smart_api.optionGreek({
                "name": underlying.upper(),
                "expirydate": expiry_ddmmmyyyy.upper()
            })
            if isinstance(res, dict) and res.get("status"):
                return res.get("data") or []
        except Exception as e:
            logger.debug(f"[OI_ANALYTICS] optionGreek failed for {underlying} {expiry_ddmmmyyyy}: {e}")
        return []

