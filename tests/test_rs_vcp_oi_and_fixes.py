"""
Unit tests verifying Phase 2 critical bug fixes and Phase 3/4 RS-VCP-OI modules.
"""

import asyncio
import unittest
from datetime import time as dt_time

from smartapi_trader.utils.charges import (
    calculate_option_charges,
    calculate_round_trip_option_breakeven_pts,
)
from smartapi_trader.utils.auth import AngelAuthManager
from smartapi_trader.strategy.rs_vcp_oi import (
    compute_tod_rvol,
    compute_r_factor,
    compute_bbw_compression,
    classify_derivatives_oi,
    classify_market_regime,
    OptionCandidate,
    bs_price_and_greeks,
    select_option_contract,
    validate_ai_conviction_json,
    apply_ai_size_modifier,
    evaluate_with_ai_filter,
    should_exit_position,
    AIConvictionResult,
)


class TestDateAwareCharges(unittest.TestCase):
    def test_stt_regime_transitions(self):
        pre = calculate_option_charges(100.0, 100.0, 100, exchange="NFO", trade_date="2024-09-15")
        mid = calculate_option_charges(100.0, 100.0, 100, exchange="NFO", trade_date="2025-05-01")
        post = calculate_option_charges(100.0, 100.0, 100, exchange="NFO", trade_date="2026-06-01")
        self.assertAlmostEqual(pre["stt"], 6.25, places=2)
        self.assertAlmostEqual(mid["stt"], 10.00, places=2)
        self.assertAlmostEqual(post["stt"], 15.00, places=2)

    def test_breakeven_pts_positive(self):
        be = calculate_round_trip_option_breakeven_pts(
            entry_price=50.0, quantity=250, spread_pts=0.30, slippage_pts_round_trip=0.20, trade_date="2026-06-01"
        )
        self.assertGreater(be, 0.50)


class TestAuthFailClosed(unittest.TestCase):
    def test_liquidity_and_vix_fail_closed_without_session(self):
        auth = AngelAuthManager("", "", "", "")
        auth.initialize_session()
        liq = auth.get_option_liquidity_metrics("NFO", "12345", "RELIANCE26DEC1300CE")
        self.assertFalse(liq["valid"])
        self.assertEqual(liq["oi"], 0)
        vix = auth.get_vix_metrics()
        self.assertFalse(vix["valid"])
        self.assertFalse(vix["is_expanding"])


class TestRSVCPFeatures(unittest.TestCase):
    def test_tod_rvol_median_and_fail_closed(self):
        self.assertEqual(compute_tod_rvol(1000, []), 0.0)
        self.assertAlmostEqual(compute_tod_rvol(2000, [900, 1000, 1100]), 2.0, places=3)

    def test_r_factor_direction(self):
        bull = compute_r_factor(2.0, 0.4, 0.5, atr_pct=1.0, tod_rvol=2.5, momentum_persistence=0.8)
        bear = compute_r_factor(-2.0, -0.4, -0.5, atr_pct=1.0, tod_rvol=2.5, momentum_persistence=-0.8)
        self.assertGreater(bull["r_factor"], 1.0)
        self.assertLess(bear["r_factor"], -1.0)

    def test_bbw_compression_detects_squeeze(self):
        # High-volatility history followed by tight flat range
        closes = [100 + (5 if i % 2 == 0 else -5) for i in range(40)] + [100 + (0.2 if i % 2 == 0 else -0.2) for i in range(30)]
        res = compute_bbw_compression(closes)
        self.assertTrue(res["valid"])
        self.assertTrue(res["is_compressed"])

    def test_oi_roll_window_and_staleness(self):
        stale = classify_derivatives_oi(0.5, 5.0, -4.0, 0.0, snapshot_age_sec=300.0)
        self.assertEqual(stale["status"], "UNAVAILABLE")
        roll = classify_derivatives_oi(0.5, 5.0, -4.0, 0.0, snapshot_age_sec=10.0, is_roll_window=True)
        self.assertFalse(roll["call_writer_unwinding"])

    def test_regime_classifier(self):
        self.assertFalse(classify_market_regime(24000, 24000, 0.0, 14.0, is_event_day=True)["allow_entries"])
        self.assertEqual(classify_market_regime(24150, 24000, 0.10, 14.0)["regime"], "TRENDING")
        self.assertFalse(classify_market_regime(24000, 24000, 0.01, 25.0, whipsaw_crosses=3)["allow_entries"])


class TestOptionSelector(unittest.TestCase):
    def test_e4_physical_settlement_and_friction_gate(self):
        spot = 1300.0
        g_atm = bs_price_and_greeks(spot, 1300.0, 14 / 365.0, 0.25, option_type="CE")
        near_exp = OptionCandidate(
            tradingsymbol="RELIANCE_NEAR_CE", symboltoken="1", strike=1300.0, option_type="CE",
            expiry="24DEC2026", dte_days=3, lot_size=250, bid=g_atm["price"] - 0.1, ask=g_atm["price"] + 0.1,
            ltp=g_atm["price"], oi=200000, volume=10000, iv_percentile=35.0
        )
        valid_opt = OptionCandidate(
            tradingsymbol="RELIANCE_OK_CE", symboltoken="2", strike=1300.0, option_type="CE",
            expiry="27JAN2027", dte_days=14, lot_size=250, bid=g_atm["price"] - 0.1, ask=g_atm["price"] + 0.1,
            ltp=g_atm["price"], oi=200000, volume=10000, iv_percentile=35.0
        )
        sel, rej = select_option_contract(
            [near_exp, valid_opt], spot=spot, option_type="CE",
            expected_underlying_move=20.0, trade_date="2026-06-01"
        )
        self.assertIsNotNone(sel)
        self.assertEqual(sel["tradingsymbol"], "RELIANCE_OK_CE")
        self.assertTrue(any("physical settlement" in r for r in rej))


class TestAIConvictionFilter(unittest.IsolatedAsyncioTestCase):
    def test_schema_validation_and_monotonic_size_cap(self):
        valid = validate_ai_conviction_json({
            "decision": "APPROVE", "conviction_score": 82, "regime": "TRENDING",
            "key_risk_flags": [], "reasoning": "Clean setup."
        })
        self.assertIsNotNone(valid)
        self.assertIsNone(validate_ai_conviction_json({"decision": "DOUBLE_DOWN"}))
        self.assertEqual(apply_ai_size_modifier(2, AIConvictionResult("APPROVE", 99, "TRENDING")), 2)
        self.assertEqual(apply_ai_size_modifier(4, AIConvictionResult("REDUCE_SIZE", 60, "RANGEBOUND")), 2)
        self.assertEqual(apply_ai_size_modifier(2, AIConvictionResult("REJECT", 20, "HIGH_VOL_CHOP")), 0)

    async def test_timeout_fallback_non_blocking(self):
        async def slow_llm(_):
            await asyncio.sleep(1.0)
            return {"decision": "REJECT", "conviction_score": 10, "regime": "EVENT_RISK", "key_risk_flags": [], "reasoning": "late"}

        res = await evaluate_with_ai_filter({"regime": "TRENDING"}, slow_llm, timeout_seconds=0.1, enabled=True)
        self.assertTrue(res.fallback_used)
        self.assertEqual(res.error, "TIMEOUT")


class TestExitEngine(unittest.TestCase):
    def test_time_stop_and_eod_exit(self):
        # At 45m (below updated 60m time stop), trade is NOT prematurely cut
        exit_early, _, _ = should_exit_position(
            dt_time(10, 15), 45.0, 100.0, 101.0, 102.0, 75.0, 1305.0, 1290.0, "CE"
        )
        self.assertFalse(exit_early)

        exit_ts, reason_ts, _ = should_exit_position(
            dt_time(10, 35), 65.0, 100.0, 101.0, 102.0, 75.0, 1305.0, 1290.0, "CE"
        )
        self.assertTrue(exit_ts)
        self.assertEqual(reason_ts, "TIME_STOP_STALLED")

        exit_eod, reason_eod, _ = should_exit_position(
            dt_time(15, 10), 10.0, 100.0, 110.0, 112.0, 75.0, 1310.0, 1290.0, "CE"
        )
        self.assertTrue(exit_eod)
        self.assertEqual(reason_eod, "EOD_SQUARE_OFF_1510")


if __name__ == "__main__":
    unittest.main()
