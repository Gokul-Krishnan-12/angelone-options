"""
Institutional Paper Runner.
Wires NSEEODCollector, CorporateAnnouncementsPoller, MicrostructureTracker,
IntradayEquityAVWAPStrategy (MIS), and EquitySwingStrategy (CNC) into the
EventBus in PAPER mode without risking live capital.
"""

from datetime import datetime
from typing import Dict, Any, List, Optional
from smartapi_trader.collectors.nse_eod_collector import NSEEODCollector
from smartapi_trader.collectors.corp_announcements import CorporateAnnouncementsPoller
from smartapi_trader.intelligence.intel_storage import InstitutionalIntelStorage
from smartapi_trader.intelligence.microstructure import MicrostructureTracker
from smartapi_trader.intelligence.attribution_worker import OutcomeAttributionWorker
from smartapi_trader.strategies.intraday_equity_avwap import IntradayEquityAVWAPStrategy
from smartapi_trader.strategies.equity_swing_v1 import EquitySwingStrategy
from smartapi_trader.utils.logger import logger


class InstitutionalPaperRunner:
    """Coordinates IIE collectors, intraday equity MIS, and swing CNC in PAPER mode."""

    def __init__(self, storage: Optional[InstitutionalIntelStorage] = None):
        self.storage = storage or InstitutionalIntelStorage()
        self.eod_collector = NSEEODCollector(self.storage)
        self.filings_poller = CorporateAnnouncementsPoller(self.storage)
        self.attribution = OutcomeAttributionWorker(self.storage)
        self.intraday_strategy = IntradayEquityAVWAPStrategy()
        self.swing_strategy = EquitySwingStrategy()
        self.trackers: Dict[str, MicrostructureTracker] = {}
        self.is_running = True
        self.mode = "PAPER"
        self.active_signals: List[Dict[str, Any]] = []

    def get_status(self) -> Dict[str, Any]:
        with self.storage._get_connection() as conn:
            cur = conn.cursor()
            cur.execute("SELECT COUNT(*) FROM footprint_events")
            fp_count = cur.fetchone()[0]
            cur.execute("SELECT COUNT(*) FROM eod_participant_oi")
            oi_count = cur.fetchone()[0]
            cur.execute("SELECT COUNT(*) FROM corporate_filings")
            filings_count = cur.fetchone()[0]
        return {
            "status": "RUNNING" if self.is_running else "PAUSED",
            "mode": self.mode,
            "strategies": ["IntradayEquityAVWAP (MIS)", "EquitySwing (CNC)"],
            "footprint_events": fp_count,
            "eod_participant_rows": oi_count,
            "corporate_filings": filings_count,
            "tag_stats": self.storage.get_tag_performance_stats(min_samples=3),
            "timestamp": datetime.now().isoformat(),
        }

    def get_recent_signals(self, limit: int = 20) -> List[Dict[str, Any]]:
        with self.storage._get_connection() as conn:
            cur = conn.cursor()
            cur.execute(
                "SELECT * FROM footprint_events ORDER BY timestamp_ist DESC LIMIT ?",
                (int(limit),),
            )
            return [dict(r) for r in cur.fetchall()]

    async def run_eod_sync(self) -> Dict[str, Any]:
        counts = await self.eod_collector.fetch_and_store_eod(datetime.now())
        filings = await self.filings_poller.poll_once()
        logger.info(f"[IIE_RUNNER] EOD sync complete: {counts}, filings={filings}")
        return {**counts, "filings_saved": filings}

