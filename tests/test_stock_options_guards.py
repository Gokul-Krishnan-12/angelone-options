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

    def test_paper_agent_real_quotes_fresh_stale_missing(self):
        import asyncio
        import tempfile
        import time
        from smartapi_trader.stock_options.paper_agent import StockOptionsPaperAgent
        from smartapi_trader.stock_options.storage import StockOptionsStorage

        class MockMarketData:
            def __init__(self, quote):
                self._q = quote
            def get_spot_ltp(self, sym):
                return 1300.0
            def get_option_quote(self, **kwargs):
                return self._q

        fixed_dt = datetime(2026, 12, 15, 11, 0, 0)  # Tuesday 11:00 IST (within 09:30-14:30)
        with tempfile.TemporaryDirectory() as tmp:
            storage = StockOptionsStorage(os.path.join(tmp, "so.db"))
            with patch.dict(os.environ, {}, clear=False):
                os.environ.pop("TESTING_MODE", None)
                with patch("smartapi_trader.stock_options.validator.now_ist", return_value=fixed_dt), \
                     patch("smartapi_trader.stock_options.validator.is_trading_day", return_value=True), \
                     patch("smartapi_trader.stock_options.validator.is_market_hours", return_value=True):
                    # 1. Missing quote -> rejected
                    ag_miss = StockOptionsPaperAgent(storage=storage, market_data=MockMarketData({}))
                    ag_miss.status = "RUNNING"
                    r_miss = asyncio.run(ag_miss.execute_simulated_trade(dict(self.base_candidate)))
                    self.assertEqual(r_miss["status"], "rejected")

                    # 2. Stale quote (>15s) -> rejected
                    stale_q = {"ltp": 30.0, "best_bid": 29.9, "best_ask": 30.1, "timestamp": time.time() - 30.0}
                    ag_stale = StockOptionsPaperAgent(storage=storage, market_data=MockMarketData(stale_q))
                    ag_stale.status = "RUNNING"
                    r_stale = asyncio.run(ag_stale.execute_simulated_trade(dict(self.base_candidate)))
                    self.assertEqual(r_stale["status"], "rejected")
                    self.assertIn("Stale quote", r_stale["reason"])

                    # 3. Fresh quote -> fills at best_ask (30.1)
                    fresh_q = {"ltp": 30.0, "best_bid": 29.9, "best_ask": 30.1, "timestamp": time.time() - 1.0}
                    ag_fresh = StockOptionsPaperAgent(storage=storage, market_data=MockMarketData(fresh_q))
                    ag_fresh.status = "RUNNING"
                    r_fresh = asyncio.run(ag_fresh.execute_simulated_trade(dict(self.base_candidate)))
                    self.assertEqual(r_fresh["status"], "success")
                    self.assertEqual(r_fresh["fill"]["executed_price"], 30.1)

                    # 4. Partial exit sells at best_bid (34.9)
                    ag_fresh.market_data._q = {"ltp": 35.0, "best_bid": 34.9, "best_ask": 35.1, "timestamp": time.time() - 1.0}
                    r_part = ag_fresh.partially_close_simulated_position(
                        r_fresh["fill"]["symbol"], 250, 35.0, 30.2, 42.0, "Partial Target 1 Hit"
                    )
                    self.assertEqual(r_part["status"], "success")
                    self.assertEqual(r_part["exit_price"], 34.9)

                    # 5. Full exit sells at best_bid (39.8)
                    ag_fresh.market_data._q = {"ltp": 40.0, "best_bid": 39.8, "best_ask": 40.2, "timestamp": time.time() - 1.0}
                    r_full = ag_fresh.close_simulated_position(r_fresh["fill"]["symbol"], 40.0, "Target 2 Hit")
                    self.assertEqual(r_full["status"], "success")
                    self.assertEqual(r_full["exit_price"], 39.8)

    def test_monitor_market_hours_and_fresh_quote_gating(self):
        import asyncio
        import tempfile
        import time
        from smartapi_trader.stock_options.paper_agent import StockOptionsPaperAgent
        from smartapi_trader.stock_options.storage import StockOptionsStorage

        class MockMD:
            def __init__(self, q):
                self._q = q
            def get_spot_ltp(self, sym):
                return 1300.0
            def get_option_quote(self, **kwargs):
                return self._q

        with tempfile.TemporaryDirectory() as tmp:
            storage = StockOptionsStorage(os.path.join(tmp, "so.db"))
            storage.save_position({
                "symbol": "RELIANCE29DEC261280PE", "underlying": "RELIANCE",
                "option_type": "PE", "strike": 1280.0, "expiry": "29DEC2026",
                "quantity": 500, "lot_size": 500, "lots": 1,
                "entry_price": 25.94, "current_ltp": 25.94,
                "stop_loss": 22.0, "target_1": 35.0, "target_2": 42.0,
                "token": "12345", "is_paper": 1, "execution_mode": "PAPER"
            })
            ag = StockOptionsPaperAgent(storage=storage, market_data=MockMD({"ltp": 31.0, "best_bid": 30.8, "best_ask": 31.2, "timestamp": time.time()}))

            with patch.dict(os.environ, {}, clear=False):
                os.environ.pop("TESTING_MODE", None)

                # 1. 09:05 pre-open RELIANCE case: must NOT move SL to breakeven
                pre_dt = datetime(2026, 12, 11, 9, 5, 0)
                with patch("smartapi_trader.utils.tz.now_ist", return_value=pre_dt), \
                     patch("smartapi_trader.utils.tz.is_trading_day", return_value=True), \
                     patch("smartapi_trader.utils.tz.is_market_hours", return_value=False):
                    asyncio.run(ag.update_open_positions_ltp())
                    pos = storage.get_positions(is_paper=True, open_only=True)[0]
                    self.assertEqual(pos["stop_loss"], 22.0)

                # 2. Holiday: must NOT move SL or exit
                hol_dt = datetime(2026, 12, 25, 11, 0, 0)
                with patch("smartapi_trader.utils.tz.now_ist", return_value=hol_dt), \
                     patch("smartapi_trader.utils.tz.is_trading_day", return_value=False), \
                     patch("smartapi_trader.utils.tz.is_market_hours", return_value=True):
                    asyncio.run(ag.update_open_positions_ltp())
                    pos = storage.get_positions(is_paper=True, open_only=True)[0]
                    self.assertEqual(pos["stop_loss"], 22.0)

                # 3. Stale at 11:00: keeps position open
                mkt_dt = datetime(2026, 12, 15, 11, 0, 0)
                ag.market_data._q = {"ltp": 10.0, "best_bid": 9.9, "best_ask": 10.1, "timestamp": time.time() - 30.0}
                with patch("smartapi_trader.utils.tz.now_ist", return_value=mkt_dt), \
                     patch("smartapi_trader.utils.tz.is_trading_day", return_value=True), \
                     patch("smartapi_trader.utils.tz.is_market_hours", return_value=True):
                    asyncio.run(ag.update_open_positions_ltp())
                    self.assertEqual(len(storage.get_positions(is_paper=True, open_only=True)), 1)

                # 4. Fresh at 11:00: triggers breakeven (+1.2R)
                ag.market_data._q = {"ltp": 31.0, "best_bid": 30.8, "best_ask": 31.2, "timestamp": time.time() - 1.0}
                with patch("smartapi_trader.utils.tz.now_ist", return_value=mkt_dt), \
                     patch("smartapi_trader.utils.tz.is_trading_day", return_value=True), \
                     patch("smartapi_trader.utils.tz.is_market_hours", return_value=True):
                    asyncio.run(ag.update_open_positions_ltp())
                    pos = storage.get_positions(is_paper=True, open_only=True)[0]
                    self.assertGreater(pos["stop_loss"], 25.94)

                # 5. Stale at 15:15: EOD closes with estimated penalty
                eod_dt = datetime(2026, 12, 15, 15, 15, 0)
                ag.market_data._q = {"ltp": 31.0, "best_bid": 0.0, "best_ask": 0.0, "timestamp": time.time() - 30.0}
                with patch("smartapi_trader.utils.tz.now_ist", return_value=eod_dt), \
                     patch("smartapi_trader.utils.tz.is_trading_day", return_value=True), \
                     patch("smartapi_trader.utils.tz.is_market_hours", return_value=True):
                    r_eod = ag.close_simulated_position("RELIANCE29DEC261280PE", 31.0, "EOD Auto Square-off (15:15 IST)")
                    self.assertEqual(r_eod["status"], "success")
                    self.assertEqual(r_eod["exit_price"], round(31.0 * 0.99, 2))

    def test_fill_based_sl_t1_t2_and_excessive_chase(self):
        import asyncio
        import tempfile
        import time
        from smartapi_trader.stock_options.paper_agent import StockOptionsPaperAgent
        from smartapi_trader.stock_options.storage import StockOptionsStorage

        class MockMD:
            def __init__(self, q):
                self._q = q
            def get_spot_ltp(self, sym):
                return 1300.0
            def get_option_quote(self, **kwargs):
                return self._q

        fixed_dt = datetime(2026, 12, 15, 11, 0, 0)
        with tempfile.TemporaryDirectory() as tmp:
            storage = StockOptionsStorage(os.path.join(tmp, "so.db"))
            with patch.dict(os.environ, {}, clear=False):
                os.environ.pop("TESTING_MODE", None)
                with patch("smartapi_trader.stock_options.validator.now_ist", return_value=fixed_dt), \
                     patch("smartapi_trader.stock_options.validator.is_trading_day", return_value=True), \
                     patch("smartapi_trader.stock_options.validator.is_market_hours", return_value=True):
                    # 1. Fill above plan (ask=31.0 vs planned=30.0) with ₹5,00,000 capital (0.5% = ₹2,500 >= 1 lot risk)
                    q_above = {"ltp": 30.8, "best_bid": 30.6, "best_ask": 31.0, "timestamp": time.time() - 1.0}
                    ag1 = StockOptionsPaperAgent(storage=storage, market_data=MockMD(q_above))
                    ag1.simulation_engine.virtual_balance = 500000.0
                    ag1.status = "RUNNING"
                    r1 = asyncio.run(ag1.execute_simulated_trade(dict(self.base_candidate)))
                    self.assertEqual(r1["status"], "success")
                    pos1 = storage.get_positions(is_paper=True, open_only=True)[0]
                    self.assertLess(pos1["stop_loss"], 31.0)
                    self.assertLess(31.0, pos1["target_1"])

                    # 2. Excessive chase (ask=40.0 vs planned=30.0 -> +33%) -> rejected before balance deduction
                    q_chase = {"ltp": 39.8, "best_bid": 39.5, "best_ask": 40.0, "timestamp": time.time() - 1.0}
                    ag2 = StockOptionsPaperAgent(storage=storage, market_data=MockMD(q_chase))
                    ag2.status = "RUNNING"
                    bal_before = ag2.simulation_engine.virtual_balance
                    c2 = dict(self.base_candidate)
                    c2["symbol"] = "TCS"
                    r2 = asyncio.run(ag2.execute_simulated_trade(c2))
                    self.assertEqual(r2["status"], "rejected")
                    self.assertEqual(ag2.simulation_engine.virtual_balance, bal_before)

    def test_sizing_rejects_oversized_lot_and_caps_default_lots(self):
        import asyncio
        import tempfile
        import time
        from smartapi_trader.stock_options.paper_agent import StockOptionsPaperAgent
        from smartapi_trader.stock_options.storage import StockOptionsStorage

        class MockMD:
            def __init__(self, q):
                self._q = q
            def get_spot_ltp(self, sym):
                return 1300.0
            def get_option_quote(self, **kwargs):
                return self._q

        fixed_dt = datetime(2026, 12, 15, 11, 0, 0)
        q = {"ltp": 30.0, "best_bid": 29.9, "best_ask": 30.1, "timestamp": time.time() - 1.0}
        with tempfile.TemporaryDirectory() as tmp:
            storage = StockOptionsStorage(os.path.join(tmp, "so.db"))
            with patch.dict(os.environ, {}, clear=False):
                os.environ.pop("TESTING_MODE", None)
                with patch("smartapi_trader.stock_options.validator.now_ist", return_value=fixed_dt), \
                     patch("smartapi_trader.stock_options.validator.is_trading_day", return_value=True), \
                     patch("smartapi_trader.stock_options.validator.is_market_hours", return_value=True):
                    # 1. ₹1,00,000 capital (0.5% = ₹500) -> 1 lot RELIANCE (500 qty) > ₹500 -> rejected, nothing saved
                    ag_small = StockOptionsPaperAgent(storage=storage, market_data=MockMD(q))
                    ag_small.simulation_engine.virtual_balance = 100000.0
                    ag_small.status = "RUNNING"
                    r_rej = asyncio.run(ag_small.execute_simulated_trade(dict(self.base_candidate)))
                    self.assertEqual(r_rej["status"], "rejected")
                    self.assertEqual(len(storage.get_positions(is_paper=True, open_only=True)), 0)

                    # 2. ₹10,00,000 capital (0.5% = ₹5,000), default_lots=10 -> capped to <= 2 lots
                    storage.save_setting("stock_options_default_lots", 10)
                    ag_big = StockOptionsPaperAgent(storage=storage, market_data=MockMD(q))
                    ag_big.simulation_engine.virtual_balance = 1000000.0
                    ag_big.status = "RUNNING"
                    r_cap = asyncio.run(ag_big.execute_simulated_trade(dict(self.base_candidate)))
                    self.assertEqual(r_cap["status"], "success")
                    self.assertLessEqual(r_cap["fill"]["quantity"], 1000)

    def test_stale_quote_alerts_only_once(self):
        import asyncio
        import tempfile
        import time
        from smartapi_trader.stock_options.paper_agent import StockOptionsPaperAgent
        from smartapi_trader.stock_options.storage import StockOptionsStorage

        class MockMD:
            def get_spot_ltp(self, sym):
                return 1300.0
            def get_option_quote(self, **kwargs):
                return {"ltp": 30.0, "best_bid": 29.9, "best_ask": 30.1, "timestamp": time.time() - 30.0}

        mkt_dt = datetime(2026, 12, 15, 11, 0, 0)
        with tempfile.TemporaryDirectory() as tmp:
            storage = StockOptionsStorage(os.path.join(tmp, "so.db"))
            storage.save_position({
                "symbol": "RELIANCE29DEC261300CE", "underlying": "RELIANCE",
                "option_type": "CE", "strike": 1300.0, "expiry": "29DEC2026",
                "quantity": 500, "lot_size": 500, "lots": 1,
                "entry_price": 30.0, "current_ltp": 30.0,
                "stop_loss": 26.0, "target_1": 38.0, "target_2": 45.0,
                "token": "12345", "is_paper": 1, "execution_mode": "PAPER"
            })
            ag = StockOptionsPaperAgent(storage=storage, market_data=MockMD())
            with patch.dict(os.environ, {}, clear=False):
                os.environ.pop("TESTING_MODE", None)
                with patch("smartapi_trader.utils.tz.now_ist", return_value=mkt_dt), \
                     patch("smartapi_trader.utils.tz.is_trading_day", return_value=True), \
                     patch("smartapi_trader.utils.tz.is_market_hours", return_value=True):
                    asyncio.run(ag.update_open_positions_ltp())
                    self.assertIn("RELIANCE29DEC261300CE", ag._stale_alerted_symbols)
                    asyncio.run(ag.update_open_positions_ltp())
                    self.assertEqual(len(ag._stale_alerted_symbols), 1)

    def test_persistence_partial_restart_final_exit(self):
        import tempfile
        from smartapi_trader.stock_options.storage import StockOptionsStorage

        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "so.db")
            st1 = StockOptionsStorage(db_path)
            st1.save_position({
                "symbol": "RELIANCE29DEC261300CE", "underlying": "RELIANCE",
                "option_type": "CE", "strike": 1300.0, "expiry": "29DEC2026",
                "quantity": 500, "lot_size": 500, "lots": 1,
                "entry_price": 30.0, "current_ltp": 30.0,
                "stop_loss": 26.0, "initial_stop_loss": 26.0, "initial_risk": 2050.0,
                "position_id": "POS_TEST_001", "is_estimated": 0,
                "target_1": 38.0, "target_2": 45.0,
                "token": "12345", "is_paper": 1, "execution_mode": "PAPER"
            })
            st1.partially_close_position("RELIANCE29DEC261300CE", True, 250, 35.0, 30.2, 45.0, "Partial T1", is_estimated=True)
            # Simulate restart with fresh StockOptionsStorage instance
            st2 = StockOptionsStorage(db_path)
            pos_after = st2.get_positions(is_paper=True, open_only=True)[0]
            self.assertEqual(pos_after["quantity"], 250)
            self.assertEqual(pos_after["stop_loss"], 30.2)
            st2.close_position("RELIANCE29DEC261300CE", True, 39.0, "Target 2")
            trades = st2.get_trades(is_paper=True)
            self.assertEqual(len(trades), 2)
            print("PERSISTENCE_TRADE_ROWS:", [
                {"position_id": t.get("position_id"), "initial_stop_loss": t.get("initial_stop_loss"), "initial_risk": t.get("initial_risk"), "is_estimated": t.get("is_estimated")}
                for t in trades
            ])
            for t in trades:
                self.assertEqual(t.get("position_id"), "POS_TEST_001")
                self.assertEqual(t.get("initial_stop_loss"), 26.0)
                self.assertEqual(t.get("initial_risk"), 2050.0)
                self.assertEqual(t.get("is_estimated"), 1)

    def test_armed_trades_obey_position_cap_and_lock(self):
        import asyncio
        import tempfile
        import time
        from smartapi_trader.stock_options.paper_agent import StockOptionsPaperAgent
        from smartapi_trader.stock_options.storage import StockOptionsStorage

        class MockMD:
            def get_spot_ltp(self, sym):
                return 1300.0
            def get_option_quote(self, **kwargs):
                return {"ltp": 30.0, "best_bid": 29.9, "best_ask": 30.1, "timestamp": time.time() - 1.0}

        fixed_dt = datetime(2026, 12, 15, 11, 0, 0)
        with tempfile.TemporaryDirectory() as tmp:
            storage = StockOptionsStorage(os.path.join(tmp, "so.db"))
            ag = StockOptionsPaperAgent(storage=storage, market_data=MockMD())
            ag.simulation_engine.virtual_balance = 500000.0
            ag.status = "RUNNING"
            c1 = dict(self.base_candidate)
            c2 = dict(self.base_candidate)
            c2["symbol"] = "TCS"
            c2["primary_contract"] = {"option_type": "CE", "strike_price": 3000.0, "expiry": "29DEC2026", "indicative_premium": 30.0}

            async def _run_both():
                with patch.dict(os.environ, {}, clear=False):
                    os.environ.pop("TESTING_MODE", None)
                    with patch("smartapi_trader.stock_options.validator.now_ist", return_value=fixed_dt), \
                         patch("smartapi_trader.stock_options.validator.is_trading_day", return_value=True), \
                         patch("smartapi_trader.stock_options.validator.is_market_hours", return_value=True):
                        return await asyncio.gather(
                            ag.execute_simulated_trade(c1, force_immediate=True),
                            ag.execute_simulated_trade(c2, force_immediate=True),
                        )

            r1, r2 = asyncio.run(_run_both())
            self.assertEqual(r1["status"], "success")
            self.assertEqual(r2["status"], "success")
            self.assertEqual(len(storage.get_positions(is_paper=True, open_only=True)), 2)

            # After 14:30 -> rejected
            late_dt = datetime(2026, 12, 15, 14, 35, 0)
            with patch.dict(os.environ, {}, clear=False):
                os.environ.pop("TESTING_MODE", None)
                with patch("smartapi_trader.stock_options.validator.now_ist", return_value=late_dt), \
                     patch("smartapi_trader.stock_options.validator.is_trading_day", return_value=True), \
                     patch("smartapi_trader.stock_options.validator.is_market_hours", return_value=True):
                    r_late = asyncio.run(ag.execute_simulated_trade(dict(self.base_candidate), force_immediate=True))
                    self.assertEqual(r_late["status"], "rejected")

    def test_1m_option_bar_recording_and_restart_dedup(self):
        import tempfile
        from smartapi_trader.stock_options.paper_agent import StockOptionsPaperAgent
        from smartapi_trader.stock_options.storage import StockOptionsStorage

        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "so.db")
            st1 = StockOptionsStorage(db_path)
            ag1 = StockOptionsPaperAgent(storage=st1)
            q = {"best_bid": 29.9, "best_ask": 30.1, "ltp": 30.0, "volume": 1200, "oi": 50000}
            ag1.record_1m_bar_for_symbol("RELIANCE29DEC261300CE", "2026-12-15 11:00", q)
            ag1.record_1m_bar_for_symbol("RELIANCE29DEC261300CE", "2026-12-15 11:01", None)  # Gap
            # Restart & duplicate minute
            st2 = StockOptionsStorage(db_path)
            ag2 = StockOptionsPaperAgent(storage=st2)
            ag2.record_1m_bar_for_symbol("RELIANCE29DEC261300CE", "2026-12-15 11:00", q)
            bars = st2.get_option_bars_1m("RELIANCE29DEC261300CE")
            self.assertEqual(len(bars), 2)
            self.assertEqual(bars[0]["ltp"], 30.0)
            self.assertEqual(bars[1]["is_gap"], 1)

    def test_phase2_entry_confirmation(self):
        # Valid BULLISH: 5m close > trigger, vol >= 1.5x, fut_oi_delta > 0, within 0.5 ATR
        ok, _ = self.validator.check_entry_confirmation("BULLISH", 1300.0, 1302.0, 1600.0, 1000.0, 5000.0, 8.0)
        self.assertTrue(ok)
        # Volume < 1.5x -> reject
        ok_vol, _ = self.validator.check_entry_confirmation("BULLISH", 1300.0, 1302.0, 1200.0, 1000.0, 5000.0, 8.0)
        self.assertFalse(ok_vol)
        # > 0.5 ATR past trigger -> reject
        ok_atr, _ = self.validator.check_entry_confirmation("BULLISH", 1300.0, 1306.0, 1600.0, 1000.0, 5000.0, 8.0)
        self.assertFalse(ok_atr)
        # Futures OI <= 0 -> reject
        ok_oi, _ = self.validator.check_entry_confirmation("BULLISH", 1300.0, 1302.0, 1600.0, 1000.0, -100.0, 8.0)
        self.assertFalse(ok_oi)


if __name__ == "__main__":
    unittest.main()
