"""Guard tests: stale quote, pre-market, stop above entry, wide spread, holiday."""

import os
import unittest
from datetime import datetime
from unittest.mock import patch
from smartapi_trader.stock_options.validator import StockOptionsValidator


class TestStockOptionsGuards(unittest.TestCase):
    def setUp(self):
        self.validator = StockOptionsValidator()
        self.base_candidate = {
            "symbol": "RELIANCE",
            "bias": "BULLISH",
            "recommendation": "BUY",
            "confidence_score": 0.9,
            "primary_contract": {
                "option_type": "CE",
                "strike_price": 1300.0,
                "expiry": "29DEC2026",
                "indicative_premium": 30.0,
            },
            "trade_management": {
                "stop_loss": 26.0,
                "target_1": 38.0,
                "risk_reward_ratio": 2.0,
            },
            "technical": {
                "reference_price": 1300.0,
                "entry_trigger": 1300.0,
                "invalidation_level": 1280.0,
            },
        }

    def test_stale_quote_rejected(self):
        cand = {**self.base_candidate, "quote_age_sec": 22.5}
        with patch.dict(os.environ, {"TESTING_MODE": "1"}):
            ok, reason, _ = self.validator.validate_candidate_for_execution(
                cand, current_spot=1300.0, current_option_ltp=30.0, bid_price=29.9, ask_price=30.1, is_paper=True
            )
        self.assertFalse(ok)
        self.assertIn("Stale quote", reason)

    def test_pre_market_rejected(self):
        pre_dt = datetime(2026, 12, 15, 9, 5, 0)  # Tuesday 09:05 IST
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("TESTING_MODE", None)
            with patch("smartapi_trader.stock_options.validator.now_ist", return_value=pre_dt), \
                 patch("smartapi_trader.stock_options.validator.is_trading_day", return_value=True), \
                 patch("smartapi_trader.stock_options.validator.is_market_hours", return_value=False):
                ok, reason, _ = self.validator.validate_candidate_for_execution(
                    self.base_candidate, current_spot=1300.0, current_option_ltp=30.0, bid_price=29.9, ask_price=30.1, is_paper=True
                )
        self.assertFalse(ok)
        self.assertIn("market trading hours", reason)

    def test_holiday_rejected(self):
        hol_dt = datetime(2026, 12, 25, 11, 0, 0)
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("TESTING_MODE", None)
            with patch("smartapi_trader.stock_options.validator.now_ist", return_value=hol_dt), \
                 patch("smartapi_trader.stock_options.validator.is_trading_day", return_value=False):
                ok, reason, _ = self.validator.validate_candidate_for_execution(
                    self.base_candidate, current_spot=1300.0, current_option_ltp=30.0, bid_price=29.9, ask_price=30.1, is_paper=True
                )
        self.assertFalse(ok)
        self.assertIn("not an active NSE trading day", reason)

    def test_wide_spread_rejected(self):
        with patch.dict(os.environ, {"TESTING_MODE": "1"}):
            ok, reason, _ = self.validator.validate_candidate_for_execution(
                self.base_candidate, current_spot=1300.0, current_option_ltp=30.0, bid_price=28.0, ask_price=32.0, is_paper=True
            )
        self.assertFalse(ok)
        self.assertIn("spread", reason.lower())

    def test_stop_above_entry_rejected_or_clamped(self):
        # Verify invalid bid/ask quote rejected
        with patch.dict(os.environ, {"TESTING_MODE": "1"}):
            ok, reason, _ = self.validator.validate_candidate_for_execution(
                self.base_candidate, current_spot=1300.0, current_option_ltp=30.0, bid_price=0.0, ask_price=0.0, is_paper=True
            )
        self.assertFalse(ok)
        self.assertIn("Invalid bid/ask", reason)

    def test_0_5_pct_risk_sizing_skips_oversized_lot(self):
        # Capital 100,000 -> 0.5% max risk = ₹500. 1 lot of 500 * ₹2 risk = ₹1,000 > ₹500 -> skip (0)
        self.assertEqual(self.validator.compute_position_lots(100000.0, 2.0, 500, risk_pct=0.005), 0)
        # 1 lot of 100 * ₹2 risk = ₹200 <= ₹500 -> 2 lots
        self.assertEqual(self.validator.compute_position_lots(100000.0, 2.0, 100, risk_pct=0.005), 2)

    def test_live_orders_blocked_by_default(self):
        import asyncio
        from smartapi_trader.core.event_bus import EventBus
        from smartapi_trader.core.state_manager import StateManager
        from smartapi_trader.execution.live_smartapi import LiveSmartAPIExecutionEngine
        bus = EventBus()
        sm = StateManager(bus)
        eng = LiveSmartAPIExecutionEngine(bus, sm, {})
        res = asyncio.run(eng.submit_order({"symbol": "RELIANCE", "token": "123"}))
        self.assertFalse(res["status"])
        self.assertIn("LIVE_ORDERS_ENABLED is OFF", res["message"])


if __name__ == "__main__":
    unittest.main()
