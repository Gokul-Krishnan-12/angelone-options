"""
Unit tests for RS-VCP-OI shadow/live gate runner and operational hardening.
"""

import os
import tempfile
import unittest
from datetime import datetime, timezone, timedelta

from smartapi_trader.strategy.rs_vcp_oi.shadow_runner import RSVCPShadowRunner
from smartapi_trader.utils.smartapi_throttle import SMARTAPI_RATE_LIMITER

IST = timezone(timedelta(hours=5, minutes=30))


class TestRSVCPShadowAndOps(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        self.tmp.close()
        self.runner = RSVCPShadowRunner(db_path=self.tmp.name)

    def tearDown(self):
        if os.path.exists(self.tmp.name):
            os.remove(self.tmp.name)

    def test_approves_liquid_in_window_setup_and_logs(self):
        dt = datetime(2026, 12, 23, 9, 45, tzinfo=IST)
        ok, reasons, tel = self.runner.evaluate_and_log(
            mode="PAPER",
            candidate={"symbol": "RELIANCE"},
            params={
                "symbol": "RELIANCE27JAN271300CE",
                "underlying": "RELIANCE",
                "option_type": "CE",
                "lot_size": 250,
                "entry_price": 40.0,
                "target_1": 52.0,
                "expiry": "27JAN2027",
            },
            bid_price=39.8,
            ask_price=40.0,
            enforce=False,
            now_dt=dt,
        )
        self.assertTrue(ok, f"Unexpected reject: {reasons}")
        self.assertGreater(tel["reward_to_friction"], 3.0)
        summary = self.runner.get_summary()
        self.assertEqual(summary["total_logged"], 1)
        self.assertEqual(summary["counts"]["PAPER_APPROVED"], 1)

    def test_rejects_e4_expiry_midday_and_wide_spread(self):
        dt_mid = datetime(2026, 12, 23, 12, 0, tzinfo=IST)
        ok, reasons, _ = self.runner.evaluate_and_log(
            mode="LIVE",
            candidate={"symbol": "TCS"},
            params={
                "symbol": "TCS25DEC264100CE",
                "underlying": "TCS",
                "option_type": "CE",
                "lot_size": 175,
                "entry_price": 40.0,
                "target_1": 41.0,
                "expiry": "25DEC2026",
            },
            bid_price=38.0,
            ask_price=40.0,
            enforce=True,
            now_dt=dt_mid,
        )
        self.assertFalse(ok)
        joined = " | ".join(reasons)
        self.assertIn("Outside RS-VCP-OI windows", joined)
        self.assertIn("E-4 physical settlement", joined)
        self.assertIn("Spread", joined)
        self.assertIn("Friction gate", joined)

    def test_rate_limiter_hardened_candle_gap(self):
        self.assertGreaterEqual(SMARTAPI_RATE_LIMITER.candle_gap, 2.5)
        self.assertGreaterEqual(SMARTAPI_RATE_LIMITER.rest_gap, 0.45)


if __name__ == "__main__":
    unittest.main()
