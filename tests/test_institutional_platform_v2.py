"""Tests for Phases 1-4: Charges, IIE, Collectors, Strategies, WFO Backtester, and Gemini Schema."""

import os
import tempfile
import unittest
from smartapi_trader.utils.charges import (
    calculate_option_charges,
    calculate_equity_charges,
    calculate_futures_charges,
)
from smartapi_trader.intelligence.intel_storage import InstitutionalIntelStorage
from smartapi_trader.intelligence.microstructure import MicrostructureTracker
from smartapi_trader.intelligence.oi_analytics import OIAnalyticsEngine
from smartapi_trader.intelligence.regime_classifier import MarketRegimeClassifier
from smartapi_trader.intelligence.footprint_scorer import InstitutionalFootprintScorer
from smartapi_trader.intelligence.attribution_worker import OutcomeAttributionWorker
from smartapi_trader.collectors.nse_eod_collector import NSEEODCollector
from smartapi_trader.collectors.corp_announcements import CorporateAnnouncementsPoller
from smartapi_trader.strategies.intraday_equity_avwap import IntradayEquityAVWAPStrategy
from smartapi_trader.strategies.equity_swing_v1 import EquitySwingStrategy
from smartapi_trader.strategy.walk_forward_backtester import WalkForwardBacktester
from smartapi_trader.ai.structured_gemini import GeminiSetupDecision, build_gemini_structured_config


class TestInstitutionalPlatformV2(unittest.TestCase):
    def test_budget_2026_charges(self):
        opt = calculate_option_charges(100.0, 120.0, 100, exchange="NFO", num_orders=2)
        self.assertEqual(opt["brokerage"], 40.0)
        self.assertEqual(opt["stt"], round(120.0 * 100 * 0.0015, 2))  # 0.15%
        eq = calculate_equity_charges(1000.0, 1010.0, 100, is_intraday=True)
        self.assertEqual(eq["stt"], round(1010.0 * 100 * 0.00025, 2))  # 0.025%
        fut = calculate_futures_charges(25000.0, 25100.0, 75)
        self.assertEqual(fut["stt"], round(25100.0 * 75 * 0.0005, 2))  # 0.05%

    def test_microstructure_vpin_cvd_and_ifs_veto(self):
        tracker = MicrostructureTracker(bucket_volume=200, vpin_window=5)
        res = {}
        for i in range(15):
            res = tracker.on_tick(
                ltp=100.5 + i * 0.1,
                qty=50,
                best_bid=100.0 + i * 0.1,
                best_ask=100.5 + i * 0.1,
                best_5_buy=[{"quantity": 500}, {"quantity": 200}],
                best_5_sell=[{"quantity": 100}, {"quantity": 100}],
            )
        self.assertGreater(res["vpin"], 0.0)
        self.assertGreater(res["l2_touch_imbalance"], 0.0)

        vetoed = InstitutionalFootprintScorer.score(
            fut_quadrant="LONG_BUILDUP", fut_oi_delta_z=2.0, cvd_zscore=2.0,
            vpin=0.6, l2_touch_imbalance=0.5, above_vwap=True,
            rs_vs_nifty_pct=1.0, data_integrity_ok=False
        )
        self.assertEqual(vetoed["ifs_score"], 0.0)
        self.assertIn("VETO_DATA_INTEGRITY_FAILED", vetoed["evidence_tags"])

        bull = InstitutionalFootprintScorer.score(
            fut_quadrant="LONG_BUILDUP", fut_oi_delta_z=1.5, cvd_zscore=1.8,
            vpin=0.5, l2_touch_imbalance=0.4, above_vwap=True,
            rs_vs_nifty_pct=0.8, eod_delivery_accum=True, data_integrity_ok=True
        )
        self.assertGreater(bull["ifs_score"], 50.0)
        self.assertIn("CONFIRMED_EOD_DELIVERY_ACCUM", bull["confirmed_exchange_tags"])

    def test_oi_quadrant_and_regime(self):
        self.assertEqual(OIAnalyticsEngine.classify_futures_oi_quadrant(10.0, 5000), "LONG_BUILDUP")
        self.assertEqual(OIAnalyticsEngine.classify_futures_oi_quadrant(-10.0, 5000), "SHORT_BUILDUP")
        reg = MarketRegimeClassifier.classify(25.0, 15.0, True, 1.2)
        self.assertEqual(reg, "TREND_DISPLACEMENT")
        chop = MarketRegimeClassifier.classify(15.0, 28.0, False, 0.2)
        self.assertEqual(chop, "EXTREME_VOL_OR_EXPIRY_CHOP")

    def test_nse_eod_and_rss_parsers_and_attribution(self):
        csv_oi = (
            "Participant Wise Open Interest\n"
            "Client Type,Future Index Long,Future Index Short,Future Stock Long,Future Stock Short,"
            "Option Index Call Long,Option Index Call Short,Option Index Put Long,Option Index Put Short\n"
            "FII,120000,80000,50000,40000,10000,5000,8000,4000\n"
        )
        rows = NSEEODCollector.parse_participant_oi_csv(csv_oi, "2026-12-04")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["net_idx_fut_delta"], 40000)

        rss = "<rss><channel><item><title>RELIANCE - Board Meeting for Financial Results</title><link>http://x</link><pubDate>Fri</pubDate></item></channel></rss>"
        filings = CorporateAnnouncementsPoller.parse_rss_xml(rss, {"RELIANCE"})
        self.assertEqual(len(filings), 1)
        self.assertEqual(filings[0]["event_risk_severity"], "HIGH")

        with tempfile.TemporaryDirectory() as tmp:
            db = InstitutionalIntelStorage(os.path.join(tmp, "intel.db"))
            db.save_participant_oi(rows)
            db.save_corporate_filings(filings)
            self.assertEqual(len(db.get_recent_filings("RELIANCE")), 1)
            worker = OutcomeAttributionWorker(db)
            for idx in range(5):
                eid = f"EV_{idx}"
                db.save_footprint_event({
                    "event_id": eid, "timestamp_ist": "2026-12-04T10:00:00",
                    "symbol": "RELIANCE", "asset_class": "STOCK_EQ",
                    "regime": "TREND_DISPLACEMENT", "direction": "BULLISH",
                    "ifs_score": 70.0, "data_integrity_ok": True,
                    "evidence_tags": ["FUT_LONG_BUILDUP"]
                }, ref_spot_price=1000.0)
                worker.record_horizon_outcome(eid, 1000.0, "ret_60m_pct", 1012.0)
            stats = db.get_tag_performance_stats(min_samples=5)
            self.assertEqual(stats["FUT_LONG_BUILDUP"]["hit_rate_pct"], 100.0)

    def test_strategies_and_walk_forward_backtester(self):
        bars = []
        for i in range(25):
            base = 1000.0 + (i * 0.2 if i < 18 else (i - 17) * 2.0)
            bars.append({
                "open": base - 0.5, "high": base + 1.0, "low": base - 1.0,
                "close": base, "volume": 1000 if i != 23 else 3000,
                "vwap": base - 1.5, "atr": 4.0
            })
        # Make bar[-2] clear breakout and bar[-1] low-volume retest
        bars[-2]["high"] = 1020.0
        bars[-2]["close"] = 1018.0
        bars[-2]["volume"] = 3500
        bars[-1]["low"] = bars[-1]["vwap"] - 0.1
        bars[-1]["close"] = bars[-1]["vwap"] + 2.0
        bars[-1]["volume"] = 900

        sig = IntradayEquityAVWAPStrategy.evaluate_bar_sequence(bars, ifs_score=70.0, sector_breadth_pct=65.0)
        self.assertIsNotNone(sig)
        self.assertEqual(sig["direction"], "LONG")

        swing = EquitySwingStrategy.evaluate_daily_setup(1050.0, 1030.0, 15.0, 55.0, 1.6, 1.2, False)
        self.assertIsNotNone(swing)

        wf = WalkForwardBacktester(initial_capital=100000.0, risk_per_trade=0.01)
        res = wf.run_fold(bars, lambda b: IntradayEquityAVWAPStrategy.evaluate_bar_sequence(b, ifs_score=70.0) if len(b) == len(bars) else None)
        self.assertIn("net_pnl", res)

    def test_gemini_structured_schema(self):
        cfg = build_gemini_structured_config(1024)
        self.assertEqual(cfg["responseMimeType"], "application/json")
        dec = GeminiSetupDecision(
            instrument="NSE:RELIANCE-EQ", asset_class="EQUITY_INTRADAY",
            direction="LONG", decision="APPROVE", entry_zone=(1295.0, 1300.0),
            stop_loss_spot=1285.0, targets_spot=[1315.0, 1330.0], computed_rr=2.0,
            supporting_evidence=["AVWAP reclaim"], confirmed_exchange_facts=["55% delivery"],
            inferred_footprint_obs=["CVD +1.8 sigma"], market_context="Bullish",
            event_risk_flag="CLEAR", confidence_score=0.82,
            invalidation={"price_level": 1285.0, "condition_text": "15m close < 1285", "max_hold_minutes": 90}
        )
        self.assertEqual(dec.decision, "APPROVE")


if __name__ == "__main__":
    unittest.main()

