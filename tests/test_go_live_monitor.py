"""Tests for GoLiveReadinessMonitor."""

import os
import tempfile
import unittest
from smartapi_trader.stock_options.storage import StockOptionsStorage
from smartapi_trader.utils.go_live_monitor import GoLiveReadinessMonitor


class TestGoLiveMonitor(unittest.TestCase):
    def test_missing_data_fails_and_ready_or_stop_alerts(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "so.db")
            st = StockOptionsStorage(db_path)

            # Insert 25 clean winning/losing trades (1 per position_id) + 1 estimated trade
            with st._get_connection() as conn:
                for i in range(25):
                    pnl = 500.0 if i < 18 else -200.0
                    conn.execute("""
                        INSERT INTO stock_options_trades
                        (trade_id, symbol, quantity, entry_price, exit_price, gross_pnl, charges, net_pnl, is_paper, position_id, initial_stop_loss, initial_risk, is_estimated)
                        VALUES (?, 'RELIANCE', 100, 30.0, 35.0, ?, 50.0, ?, 1, ?, 26.0, 400.0, 0)
                    """, (f"TR_{i}", pnl, pnl, f"POS_{i}"))
                conn.execute("""
                    INSERT INTO stock_options_trades
                    (trade_id, symbol, quantity, entry_price, exit_price, gross_pnl, charges, net_pnl, is_paper, position_id, initial_stop_loss, initial_risk, is_estimated)
                    VALUES ('TR_EST', 'TCS', 100, 30.0, 29.0, -100.0, 50.0, -100.0, 1, 'POS_EST', 26.0, 400.0, 1)
                """)

            # Manual checks false -> not ready
            mon = GoLiveReadinessMonitor(db_path, frozen_commit="abc", frozen_config_hash="h1")
            res1 = mon.evaluate(current_commit="abc", current_config_hash="h1", tests_pass=True, unresolved_incidents=0)
            self.assertEqual(res1["trade_count"], 25)
            self.assertEqual(res1["estimated_excluded"], 1)
            self.assertFalse(res1["all_passed"])
            self.assertIsNone(res1["alert"])

            # All manual checks true -> READY FOR MY REVIEW once
            mon2 = GoLiveReadinessMonitor(
                db_path, frozen_commit="abc", frozen_config_hash="h1",
                manual_checks={
                    "audit_passed": True,
                    "live_controls_match_paper": True,
                    "live_exit_failure_tests_passed": True,
                    "angelone_api_ip_approved": True,
                }
            )
            res2 = mon2.evaluate(current_commit="abc", current_config_hash="h1", tests_pass=True, unresolved_incidents=0)
            self.assertTrue(res2["all_passed"])
            self.assertEqual(res2["alert"], "READY FOR MY REVIEW")


if __name__ == "__main__":
    unittest.main()
