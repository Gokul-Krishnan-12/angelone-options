import asyncio
import os
import tempfile
import time
import unittest
from types import SimpleNamespace

from smartapi_trader.stock_options.market_data_service import StockMarketDataService
from smartapi_trader.swing.executor import SwingExecutor, format_swing_telegram_alert
from smartapi_trader.swing.fundamentals import _parse_screener_quarterly_results, _parse_screener_ratios, score_fundamentals
from smartapi_trader.swing.risk import SwingRiskManager, calculate_delivery_charges
from smartapi_trader.swing.screener import analyze_nifty_regime, evaluate_swing_technicals
from smartapi_trader.swing.storage import SwingStorage


class FakeUniverse:
    def get_contract_by_symbol(self, sym):
        if sym == "PERSISTENT29DEC266100PE":
            return {"token": "77701", "symbol": sym, "exch_seg": "NFO"}
        return None

    def resolve_stock_option_contract(self, underlying, spot_price, option_type):
        if underlying == "PERSISTENT":
            return {"symboltoken": "77701", "tradingsymbol": "PERSISTENT29DEC266100PE", "exchange": "NFO"}
        return None


class FakeSmartAPI:
    def __init__(self, buy_px=58.0, sell_px=58.5, ltp=58.2):
        self.calls = 0
        self.buy_px = buy_px
        self.sell_px = sell_px
        self.ltp = ltp

    def getMarketData(self, mode, exchangeTokens):
        self.calls += 1
        tok = list(exchangeTokens.values())[0][0]
        return {
            "status": True,
            "data": {
                "fetched": [{
                    "symbolToken": tok,
                    "tradingSymbol": "PERSISTENT29DEC266100PE",
                    "ltp": self.ltp,
                    "tradeVolume": 12500,
                    "opnInterest": 450000,
                    "depth": {
                        "buy": [{"price": self.buy_px}] if self.buy_px > 0 else [],
                        "sell": [{"price": self.sell_px}] if self.sell_px > 0 else [],
                    },
                }]
            },
        }


class TestOptionQuoteFix(unittest.TestCase):
    def test_resolves_blank_token_and_returns_real_depth(self):
        api = FakeSmartAPI(buy_px=58.0, sell_px=58.5, ltp=58.2)
        svc = StockMarketDataService(universe_mgr=FakeUniverse(), smart_api=api)
        q = svc.get_option_quote(
            symbol="PERSISTENT 6100 PE",
            underlying="PERSISTENT",
            token="",
            strike=6100.0,
            option_type="PE",
        )
        self.assertIsNotNone(q)
        self.assertEqual(q["token"], "77701")
        self.assertEqual(q["symbol"], "PERSISTENT29DEC266100PE")
        self.assertEqual(q["best_bid"], 58.0)
        self.assertEqual(q["best_ask"], 58.5)
        self.assertEqual(q["source"], "REST_FULL")
        self.assertLess(time.time() - q["timestamp"], 5.0)
        self.assertEqual(api.calls, 1)

    def test_never_fabricates_missing_depth_prices(self):
        api = FakeSmartAPI(buy_px=0.0, sell_px=0.0, ltp=58.2)
        svc = StockMarketDataService(universe_mgr=FakeUniverse(), smart_api=api)
        q = svc.get_option_quote(symbol="PERSISTENT 6100 PE", underlying="PERSISTENT", token="77701")
        self.assertIsNotNone(q)
        self.assertEqual(q["best_bid"], 0.0)
        self.assertEqual(q["best_ask"], 0.0)

    def test_prefers_fresh_websocket_tick(self):
        now_ts = time.time()
        tick = SimpleNamespace(ltp=60.0, best_bid=59.8, best_ask=60.2, volume=9000, open_interest=300000, tick_time=str(now_ts))
        stream = SimpleNamespace(latest_ticks={"77701": tick})
        api = FakeSmartAPI()
        svc = StockMarketDataService(universe_mgr=FakeUniverse(), smart_api=api, stream_client=stream)
        q = svc.get_option_quote(symbol="PERSISTENT29DEC266100PE", underlying="PERSISTENT", token="77701")
        self.assertEqual(q["source"], "WS")
        self.assertEqual(q["best_bid"], 59.8)
        self.assertEqual(api.calls, 0)


class TestSwingSubsystem(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmpdir.name, "swing_trading.db")
        self.storage = SwingStorage(db_path=self.db_path)

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_delivery_charges_2026(self):
        c = calculate_delivery_charges(buy_price=1000.0, sell_price=1100.0, qty=100, brokerage_per_order=0.0)
        # STT = 0.1%*(100k + 110k) = 210; Stamp = 0.015%*100k = 15; DP = 15.93
        self.assertAlmostEqual(c["stt"], 210.0, places=2)
        self.assertAlmostEqual(c["stamp_duty"], 15.0, places=2)
        self.assertAlmostEqual(c["dp"], 15.93, places=2)
        self.assertGreater(c["total"], 240.0)

    def test_swing_risk_sizing_and_guards(self):
        rm = SwingRiskManager({
            "capital": 200000.0,
            "risk_per_trade_pct": 1.0,  # ₹2,000 max risk
            "max_open_positions": 2,
            "max_position_pct": 25.0,   # ₹50,000 max pos
            "max_sector_positions": 1,
            "max_portfolio_heat_pct": 3.0,
            "min_rr": 2.0,
        })
        ok, s, reasons = rm.size_and_validate(
            symbol="TCS", sector="IT", buy_price=4000.0, stop_loss=3800.0, target_1=4450.0,
            market_regime="RISK_ON", earnings_risk="LOW", open_positions=[],
        )
        self.assertTrue(ok, reasons)
        # By risk: 2000 / 200 = 10; by cap: 50000 / 4000 = 12 -> 10
        self.assertEqual(s["qty"], 10)
        self.assertAlmostEqual(s["risk_amount"], 2000.0, places=2)

        # RISK_OFF blocks LIVE execution
        ok_live, _, r_live = rm.size_and_validate(
            symbol="TCS", sector="IT", buy_price=4000.0, stop_loss=3800.0, target_1=4450.0,
            market_regime="RISK_OFF", earnings_risk="LOW", open_positions=[], for_live_execution=True,
        )
        self.assertFalse(ok_live)
        self.assertTrue(any("RISK_OFF" in x for x in r_live))

        # Sector cap enforced
        ok_sec, _, r_sec = rm.size_and_validate(
            symbol="INFY", sector="IT", buy_price=1800.0, stop_loss=1700.0, target_1=2050.0,
            market_regime="RISK_ON", open_positions=[{"symbol": "TCS", "sector": "IT", "risk_amount": 1500.0}],
        )
        self.assertFalse(ok_sec)
        self.assertTrue(any("Sector cap" in x for x in r_sec))

    def test_screener_ratios_and_quarterly_parser(self):
        sample_html = """
        <ul id="top-ratios">
          <li><span class="name">Market Cap</span><span class="number">1,25,000</span></li>
          <li><span class="name">Stock P/E</span><span class="number">28.4</span></li>
          <li><span class="name">ROCE</span><span class="number">24.5</span></li>
          <li><span class="name">ROE</span><span class="number">19.2</span></li>
        </ul>
        <section id="quarters">
          <table>
            <thead><tr><th></th><th>Sep 2025</th><th>Dec 2025</th><th>Mar 2026</th><th>Jun 2026</th><th>Sep 2026</th></tr></thead>
            <tbody>
              <tr><td><button class="button-plain">Sales&nbsp;+</button></td><td>1000</td><td>1050</td><td>1100</td><td>1150</td><td>1250</td></tr>
              <tr><td>YoY Sales growth</td><td>+2%</td><td>+5%</td><td>+10%</td><td>+14%</td><td>+25%</td></tr>
              <tr><td>OPM %</td><td>20%</td><td>21%</td><td>21%</td><td>22%</td><td>23%</td></tr>
              <tr><td><button class="button-plain">Net Profit&nbsp;+</button></td><td>100</td><td>110</td><td>115</td><td>120</td><td>135</td></tr>
              <tr><td>EPS in Rs</td><td>10</td><td>11</td><td>11.5</td><td>12</td><td>13.5</td></tr>
            </tbody>
          </table>
        </section>
        """
        ratios = _parse_screener_ratios(sample_html)
        qres = _parse_screener_quarterly_results(sample_html)
        self.assertEqual(ratios["pe_ratio"], 28.4)
        self.assertEqual(ratios["roce_pct"], 24.5)
        self.assertEqual(qres["latest_quarter"], "Sep 2026")
        self.assertEqual(qres["sales_yoy_pct"], 25.0)
        self.assertEqual(qres["profit_yoy_pct"], 35.0)
        f_score, notes = score_fundamentals({**ratios, "debt_to_equity": 0.1}, qres, "IT")
        self.assertGreaterEqual(f_score, 90.0)
        self.assertTrue(len(notes) >= 3)

    def test_nifty_regime_and_paper_alert_no_trade_placed(self):
        # 220 rising bars -> RISK_ON
        up_bars = [(f"2026-01-{i%28+1:02d}", 20000 + i * 20, 20050 + i * 20, 19950 + i * 20, 20020 + i * 20, 1e6) for i in range(220)]
        reg = analyze_nifty_regime(up_bars)
        self.assertEqual(reg["regime"], "RISK_ON")

        sent_msgs = []
        fake_notifier = SimpleNamespace(send_message_async=lambda m: sent_msgs.append(m))

        fake_cand = {
            "symbol": "TEST<CO>",
            "company_name": "Test & Co",
            "sector": "IT",
            "setup_type": "VCP_BREAKOUT",
            "market_regime": "RISK_ON",
            "buy_price": 1000.0,
            "buy_zone_low": 992.0,
            "buy_zone_high": 1008.0,
            "stop_loss": 950.0,
            "target_1": 1110.0,
            "target_2": 1175.0,
            "technical_score": 82.0,
            "fundamental_score": 78.0,
            "composite_score": 80.2,
            "fundamental_status": "OK",
            "earnings_risk": "LOW",
            "financials": {"pe_ratio": 25.0, "roce_pct": 22.0, "roe_pct": 18.0, "debt_to_equity": 0.1},
            "results": {"latest_quarter": "Sep 2026", "sales_yoy_pct": 18.0, "profit_yoy_pct": 26.0, "opm_pct": 21.0},
            "technicals": {"rsi_14": 62.0, "vol_ratio_50d": 1.6, "rs_3m_vs_nifty_pct": 8.5, "dist_52w_high_pct": -3.2},
        }
        fake_screener = SimpleNamespace(
            scan=lambda *a, **kw: {
                "market_regime": "RISK_ON",
                "nifty_info": reg,
                "evaluated_count": 10,
                "passed_technical": 2,
                "candidates": [fake_cand],
            }
        )
        executor = SwingExecutor(storage=self.storage, screener=fake_screener, notifier=fake_notifier)
        self.assertFalse(executor.is_live_allowed()[0])

        res = asyncio.run(executor.run_scan(trigger_type="MANUAL"))
        self.assertEqual(res["status"], "success")
        self.assertEqual(res["scan"]["live_orders_placed"], 0)
        self.assertEqual(res["scan"]["alerts_sent"], 1)
        self.assertEqual(len(self.storage.get_open_positions()), 0)
        self.assertEqual(len(sent_msgs), 1)
        self.assertIn("TEST&lt;CO&gt;", sent_msgs[0])
        self.assertIn("PAPER ALERT (No Trade Placed)", sent_msgs[0])

    def test_live_locked_without_env_flag(self):
        self.storage.update_settings({"live_enabled": True})
        os.environ["LIVE_ORDERS_ENABLED"] = "0"
        fake_auth = SimpleNamespace(is_simulated=False, smart_api=object())
        ex = SwingExecutor(storage=self.storage, auth_manager=fake_auth)
        ok, msg = ex.is_live_allowed()
        self.assertFalse(ok)
        self.assertIn("LIVE_ORDERS_ENABLED", msg)


if __name__ == "__main__":
    unittest.main()
