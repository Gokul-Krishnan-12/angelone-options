import asyncio
import os
import sqlite3
import tempfile
import unittest
from datetime import datetime
from types import SimpleNamespace

from smartapi_trader.core.events import BarEvent
from smartapi_trader.stock_options.storage import StockOptionsStorage
from smartapi_trader.strategy.rs_vcp_oi.index_runner import (
    IndexRSVCPShadowBridge,
    evaluate_index_rs_vcp_oi,
)
from smartapi_trader.strategy.rs_vcp_oi.option_selector import OptionCandidate
from smartapi_trader.strategy.rs_vcp_oi.shadow_runner import RSVCPShadowRunner
from smartapi_trader.utils.telegram_notifier import (
    TelegramBotController,
    TelegramNotifier,
    _esc,
    _truncate_tg,
)
from smartapi_trader.utils.tz import IST


def _make_state_mgr(mode="PAPER", real_trades=None, paper_trades=None):
    return SimpleNamespace(
        execution_mode=mode,
        completed_trades=real_trades or [],
        paper_completed_trades=paper_trades or [],
        realized_pnl=sum(t.get("gross_pnl", 0.0) for t in (real_trades or [])),
        total_brokerage=sum(t.get("total_charges", 0.0) for t in (real_trades or [])),
        net_pnl=sum(t.get("net_pnl", 0.0) for t in (real_trades or [])),
        paper_realized_pnl=sum(t.get("gross_pnl", 0.0) for t in (paper_trades or [])),
        paper_total_brokerage=sum(t.get("total_charges", 0.0) for t in (paper_trades or [])),
        paper_net_pnl=sum(t.get("net_pnl", 0.0) for t in (paper_trades or [])),
        paper_agent_status="RUNNING",
        real_agent_status="PAUSED",
        paper_capital=100000.0,
        equity=100000.0,
        broker_rms={"net": 100000.0},
        positions={},
        is_panic_active=False,
        check_and_perform_daily_rollover=lambda: False,
    )


class TestTelegramEODAndFormatting(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmpdir.name, "stock_options.db")
        self.storage = StockOptionsStorage(db_path=self.db_path)
        self.today = "2026-12-23"

        # Insert 1 paper & 1 live trade with special HTML characters in exit_reason
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO stock_options_trades
                (trade_id, symbol, underlying, option_type, strike, quantity,
                 entry_price, exit_price, gross_pnl, charges, net_pnl,
                 entry_time, exit_time, exit_reason, is_paper, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    "T_PAPER_1", "COFORGE29DEC262300PE", "COFORGE", "PE", 2300.0, 475,
                    45.21, 45.39, 85.50, 52.94, 32.56,
                    f"{self.today}T09:45:00", f"{self.today}T10:15:00",
                    "Target <1> & Trail", 1, f"{self.today}T09:45:00",
                ),
            )
            conn.execute(
                """
                INSERT INTO stock_options_trades
                (trade_id, symbol, underlying, option_type, strike, quantity,
                 entry_price, exit_price, gross_pnl, charges, net_pnl,
                 entry_time, exit_time, exit_reason, is_paper, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    "T_OLD_1", "INFY29DEC261800CE", "INFY", "CE", 1800.0, 400,
                    20.0, 18.0, -800.0, 50.0, -850.0,
                    "2026-12-22T10:00:00", "2026-12-22T10:30:00",
                    "Stop-Loss", 1, "2026-12-22T10:00:00",
                ),
            )

        # Log RS-VCP-OI decisions across PAPER and INDEX_PAPER
        runner = RSVCPShadowRunner(db_path=self.db_path)
        runner.evaluate_and_log(
            mode="INDEX_PAPER",
            candidate={"symbol": "NIFTY"},
            params={
                "symbol": "NIFTY29DEC2624000CE",
                "underlying": "NIFTY",
                "option_type": "CE",
                "lot_size": 75,
                "entry_price": 150.0,
                "target_1": 210.0,
                "expiry": "29DEC2026",
            },
            bid_price=149.5,
            ask_price=150.0,
            min_dte_days=0,
            now_dt=datetime(2026, 12, 23, 9, 45, tzinfo=IST),
        )

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_html_escape_and_truncate(self):
        self.assertEqual(_esc("A < B & C > D"), "A &lt; B &amp; C &gt; D")
        long_text = "\n".join(f"line {i} " + ("x" * 60) for i in range(100))
        trimmed = _truncate_tg(long_text, limit=4000)
        self.assertLessEqual(len(trimmed), 4000)
        self.assertIn("truncated", trimmed)

    def test_eod_includes_stock_options_rsvcp_and_combined_total(self):
        sent = []
        notifier = TelegramNotifier({"enabled": True, "bot_token": "tok", "chat_id": "123"})
        notifier.send_message_sync = lambda text, parse_mode="HTML", **kw: (sent.append(text), (True, "ok"))[1]

        sm = _make_state_mgr(
            mode="LIVE",
            real_trades=[{
                "symbol": "NIFTY<LIVE>&CO",
                "gross_pnl": 1000.0,
                "total_charges": 100.0,
                "net_pnl": 900.0,
                "exit_reason": "TP1 <hit>",
            }],
            paper_trades=[{
                "symbol": "BANKNIFTY29DEC2652000CE",
                "gross_pnl": -200.0,
                "total_charges": 60.0,
                "net_pnl": -260.0,
                "exit_reason": "SL",
            }],
        )

        ok, _ = notifier.notify_eod_summary(sm, stock_storage=self.storage, date_str_override=self.today)
        self.assertTrue(ok)
        self.assertEqual(len(sent), 1)
        body = sent[0]
        # Both Index LIVE & Index PAPER shown (paper not suppressed!)
        self.assertIn("INDEX OPTIONS", body)
        self.assertIn("NIFTY&lt;LIVE&gt;&amp;CO", body)
        self.assertIn("BANKNIFTY29DEC2652000CE", body)
        # Stock Options today included, yesterday excluded
        self.assertIn("STOCK OPTIONS", body)
        self.assertIn("COFORGE29DEC262300PE", body)
        self.assertIn("Target &lt;1&gt; &amp; Trail", body)
        self.assertNotIn("INFY29DEC261800CE", body)
        # RS-VCP-OI counts present
        self.assertIn("RS-VCP-OI GATE (TODAY)", body)
        self.assertIn("INDEX_PAPER", body)
        # Combined total = 900 + (-260) + 32.56 = +672.56
        self.assertIn("COMBINED DAY TOTAL", body)
        self.assertIn("+₹672.56", body)

    def test_cmd_eod_positions_trades_and_squareoff(self):
        captured = {}
        notifier = TelegramNotifier({"enabled": True, "bot_token": "tok", "chat_id": "123"})
        notifier.notify_eod_summary = lambda sm, stock_storage=None, **kw: (
            captured.update({"sm": sm, "stock_storage": stock_storage}) or (True, "ok")
        )

        called = {"kill_awaited": False, "paper_stopped": False}

        class FakeLive:
            async def emergency_kill_switch(self):
                called["kill_awaited"] = True
                return {"closed_positions": 2}

        class FakePaper:
            def stop(self):
                called["paper_stopped"] = True

        orch = SimpleNamespace(
            stock_storage=self.storage,
            stock_live_agent=FakeLive(),
            stock_paper_agent=FakePaper(),
        )
        sm = _make_state_mgr(mode="PAPER")
        sm.trigger_panic = lambda: None
        sm.record_completed_trade = lambda **kw: None

        bot = TelegramBotController(notifier, sm, orch)
        eod_reply = bot._cmd_eod()
        self.assertIn("dispatched", eod_reply.lower())
        self.assertIs(captured["stock_storage"], self.storage)

        # Even with ZERO index trades, _cmd_trades must still show Stock Options trades
        trades_reply = bot._cmd_trades()
        self.assertIn("COFORGE29DEC262300PE", trades_reply)
        self.assertIn("STOCK OPTIONS", trades_reply)

        sq_reply = bot._cmd_squareoff()
        self.assertTrue(called["kill_awaited"])
        self.assertTrue(called["paper_stopped"])
        self.assertIn("2", sq_reply)


class TestIndexRSVCPAdapter(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmpdir.name, "stock_options.db")

    def tearDown(self):
        self.tmpdir.cleanup()

    def _trending_ohlc(self):
        # 25 flat tight bars (compressed BBW) followed by strong breakout above ORB high
        bars = [(24000.0, 24008.0, 23996.0, 24002.0)] * 24
        bars.append((24002.0, 24010.0, 23999.0, 24005.0))
        bars.append((24005.0, 24080.0, 24004.0, 24075.0))
        return bars

    def _cand(self, dte_days=3, spread=0.5, bid=150.0):
        return OptionCandidate(
            tradingsymbol="NIFTY29DEC2624000CE",
            symboltoken="99901",
            strike=24000.0,
            option_type="CE",
            expiry="29DEC2026",
            dte_days=dte_days,
            lot_size=75,
            bid=bid,
            ask=bid + spread,
            ltp=bid + spread * 0.5,
            oi=500000,
            volume=150000,
            iv_percentile=35.0,
            delta=0.56,
            gamma=0.0012,
            theta_per_day=-12.0,
            vega_per_1pct=11.0,
        )

    def test_outside_window_blocked(self):
        sig, reasons = evaluate_index_rs_vcp_oi(
            index_symbol="NIFTY",
            completed_ohlc=self._trending_ohlc(),
            vwap=24005.0,
            orb_high=24020.0,
            orb_low=23980.0,
            ema9=24035.0,
            ema21=24010.0,
            option_candidates=[self._cand(dte_days=2)],
            futures_volume=20000.0,
            historical_fut_slot_vols=[10000.0, 11000.0],
            now_dt=datetime(2026, 12, 23, 12, 0, tzinfo=IST),
            shadow_db_path=self.db_path,
        )
        self.assertIsNone(sig)
        self.assertIn("Outside RS-VCP-OI windows", reasons[0])

    def test_requires_futidx_rvol_by_default(self):
        sig, reasons = evaluate_index_rs_vcp_oi(
            index_symbol="NIFTY",
            completed_ohlc=self._trending_ohlc(),
            vwap=24005.0,
            orb_high=24020.0,
            orb_low=23980.0,
            ema9=24035.0,
            ema21=24010.0,
            option_candidates=[self._cand(dte_days=2)],
            futures_volume=0.0,
            historical_fut_slot_vols=[],
            now_dt=datetime(2026, 12, 23, 9, 45, tzinfo=IST),
            shadow_db_path=self.db_path,
        )
        self.assertIsNone(sig)
        self.assertIn("FUTIDX ToD RVOL", reasons[0])

    def test_sebi_0dte_morning_guard(self):
        sig, reasons = evaluate_index_rs_vcp_oi(
            index_symbol="NIFTY",
            completed_ohlc=self._trending_ohlc(),
            vwap=24005.0,
            orb_high=24020.0,
            orb_low=23980.0,
            ema9=24035.0,
            ema21=24010.0,
            option_candidates=[self._cand(dte_days=0)],
            futures_volume=25000.0,
            historical_fut_slot_vols=[10000.0, 12000.0],
            now_dt=datetime(2026, 12, 23, 9, 45, tzinfo=IST),
            shadow_db_path=self.db_path,
        )
        self.assertIsNone(sig)
        self.assertIn("SEBI 0-DTE morning guard", reasons[0])

    def test_cash_settled_dte1_approved_and_logged(self):
        sig, reasons = evaluate_index_rs_vcp_oi(
            index_symbol="NIFTY",
            completed_ohlc=self._trending_ohlc(),
            vwap=24005.0,
            orb_high=24020.0,
            orb_low=23980.0,
            ema9=24035.0,
            ema21=24010.0,
            option_candidates=[self._cand(dte_days=1, spread=0.5, bid=150.0)],
            futures_volume=25000.0,
            historical_fut_slot_vols=[10000.0, 12000.0],
            now_dt=datetime(2026, 12, 23, 9, 45, tzinfo=IST),
            shadow_db_path=self.db_path,
            mode="INDEX_PAPER",
            enforce_shadow_log=True,
        )
        self.assertIsNotNone(sig, f"Expected signal, got reasons={reasons}")
        self.assertEqual(sig["direction"], "CE")
        self.assertEqual(sig["max_hold_mins"], 45.0)
        self.assertEqual(sig["time_stop_mins"], 30.0)
        runner = RSVCPShadowRunner(db_path=self.db_path)
        summary = runner.get_summary()
        self.assertEqual(summary["total_logged"], 1)
        self.assertEqual(summary["recent"][0]["mode"], "INDEX_PAPER")

    def test_shadow_bridge_fails_closed_without_futidx_history(self):
        bridge = IndexRSVCPShadowBridge(
            symbols_config={"indices": {"NIFTY": {"spot_token": "99926000", "is_active": True}}},
            shadow_db_path=self.db_path,
        )
        bridge.register_future_token("NIFTY", "55555")

        async def _run():
            # Build ORB (09:15 - 09:27)
            for m in (15, 18, 21, 24, 27):
                await bridge.on_bar(BarEvent(
                    symbol="NIFTY", token="99926000", exchange="NSE", timeframe="3m",
                    open=24000, high=24020, low=23980, close=24005, volume=0, vwap=24000,
                    is_closed=True, bar_start_time=f"2026-12-23T09:{m:02d}:00+05:30",
                ))
            # 09:30 bar with no prior-day FUTIDX history -> must fail closed
            await bridge.on_bar(BarEvent(
                symbol="NIFTY", token="99926000", exchange="NSE", timeframe="3m",
                open=24005, high=24060, low=24004, close=24055, volume=0, vwap=24005,
                is_closed=True, bar_start_time="2026-12-23T09:30:00+05:30",
            ))
            await bridge.on_bar(BarEvent(
                symbol="NIFTY", token="99926000", exchange="NSE", timeframe="3m",
                open=24055, high=24080, low=24050, close=24075, volume=0, vwap=24010,
                is_closed=True, bar_start_time="2026-12-23T09:33:00+05:30",
            ))

        asyncio.run(_run())
        self.assertEqual(bridge.signal_count, 0)
        self.assertEqual(bridge.get_status()["status_by_index"]["NIFTY"], "AWAITING_FUTIDX_VOL_BASELINE")


if __name__ == "__main__":
    unittest.main()
