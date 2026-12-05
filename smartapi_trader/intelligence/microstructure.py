"""
Microstructure Feature Extractors ([INFERRED_MICROSTRUCTURE]).
Implements:
1. Lee-Ready Quote/Tick Aggressor Classification (LTP vs best_bid / best_ask)
2. Volume-Clock VPIN (Easley, Lopez de Prado, O'Hara)
3. Mode-3 L1-L3 Touch Weighted Book Imbalance & Absorption Ratio
"""

from collections import deque
from typing import Dict, Any, List, Optional
import math


class MicrostructureTracker:
    """Per-instrument rolling tick & Mode-3 L2 order-book microstructure tracker."""

    def __init__(self, bucket_volume: int = 5000, vpin_window: int = 25):
        self.bucket_volume = max(100, int(bucket_volume))
        self.vpin_window = max(5, int(vpin_window))
        self._cur_buy_vol = 0
        self._cur_sell_vol = 0
        self._cur_bucket_vol = 0
        self._vpin_buckets: deque = deque(maxlen=self.vpin_window)
        self._cvd_history: deque = deque(maxlen=60)
        self._cum_cvd = 0
        self._last_ltp = 0.0
        self._last_direction = 1

    def on_tick(
        self,
        ltp: float,
        qty: int,
        best_bid: float = 0.0,
        best_ask: float = 0.0,
        best_5_buy: Optional[List[Dict[str, Any]]] = None,
        best_5_sell: Optional[List[Dict[str, Any]]] = None
    ) -> Dict[str, float]:
        """Updates VPIN, CVD, and Mode-3 L2 touch imbalance on each tick."""
        qty = max(1, int(qty))
        # Lee-Ready Quote Rule with tick-rule fallback
        if best_ask > 0 and ltp >= best_ask:
            direction = 1
        elif best_bid > 0 and ltp <= best_bid:
            direction = -1
        elif self._last_ltp > 0 and ltp > self._last_ltp:
            direction = 1
        elif self._last_ltp > 0 and ltp < self._last_ltp:
            direction = -1
        else:
            direction = self._last_direction

        self._last_ltp = ltp
        self._last_direction = direction
        self._cum_cvd += (direction * qty)
        self._cvd_history.append(self._cum_cvd)

        if direction > 0:
            self._cur_buy_vol += qty
        else:
            self._cur_sell_vol += qty
        self._cur_bucket_vol += qty

        if self._cur_bucket_vol >= self.bucket_volume:
            self._vpin_buckets.append(abs(self._cur_buy_vol - self._cur_sell_vol) / max(1, self._cur_bucket_vol))
            self._cur_buy_vol = 0
            self._cur_sell_vol = 0
            self._cur_bucket_vol = 0

        vpin = sum(self._vpin_buckets) / len(self._vpin_buckets) if self._vpin_buckets else 0.0
        cvd_z = self._compute_cvd_zscore()
        l2_imb = self.compute_l2_touch_imbalance(best_5_buy or [], best_5_sell or [])

        return {
            "vpin": round(vpin, 4),
            "cvd": float(self._cum_cvd),
            "cvd_zscore": round(cvd_z, 3),
            "l2_touch_imbalance": round(l2_imb, 3),
        }

    def _compute_cvd_zscore(self) -> float:
        if len(self._cvd_history) < 10:
            return 0.0
        vals = list(self._cvd_history)
        mean = sum(vals) / len(vals)
        var = sum((v - mean) ** 2 for v in vals) / len(vals)
        std = math.sqrt(var) if var > 0 else 1.0
        return (vals[-1] - mean) / max(1e-6, std)

    @staticmethod
    def compute_l2_touch_imbalance(
        best_5_buy: List[Dict[str, Any]],
        best_5_sell: List[Dict[str, Any]]
    ) -> float:
        """
        Computes inverse-distance weighted L1-L3 book imbalance in [-1.0, +1.0].
        Resistant to far-away L4/L5 spoofing quotes.
        """
        weights = (1.0, 0.5, 0.25)
        bid_score = 0.0
        ask_score = 0.0
        for idx, w in enumerate(weights):
            if idx < len(best_5_buy):
                bid_score += float(best_5_buy[idx].get("quantity", 0) or 0) * w
            if idx < len(best_5_sell):
                ask_score += float(best_5_sell[idx].get("quantity", 0) or 0) * w
        total = bid_score + ask_score
        if total <= 0:
            return 0.0
        return (bid_score - ask_score) / total

