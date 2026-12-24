"""
Scheduled Non-Intraday Swing Runner.
Does NOT poll continuously during market hours: runs strictly on NSE trading days at:
- Post-market EOD scan (`scan_time_eod`, default `16:15 IST`) after daily candle finalization
- Optional morning confirmation (`scan_time_morning`, default `09:20 IST`) if enabled
"""

import asyncio
from typing import Any, Optional
from smartapi_trader.utils.tz import now_ist, is_trading_day, ist_date_str
from smartapi_trader.utils.logger import logger


class SwingScheduler:
    def __init__(self, executor: Any):
        self.executor = executor
        self._task: Optional[asyncio.Task] = None
        self._running = False
        self._last_eod_date: Optional[str] = None
        self._last_morning_date: Optional[str] = None

    def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._task = asyncio.create_task(self._loop())
        logger.info("[SWING_SCHED] Started non-intraday swing scheduler (runs once post-close at configured IST time).")

    def stop(self) -> None:
        self._running = False
        if self._task and not self._task.done():
            self._task.cancel()
        self._task = None

    async def _loop(self) -> None:
        while self._running:
            try:
                await asyncio.sleep(30)
                now = now_ist()
                if not is_trading_day(now):
                    continue
                cfg = self.executor.storage.get_settings()
                today_key = ist_date_str()
                hhmm = now.strftime("%H:%M")

                eod_slot = str(cfg.get("scan_time_eod", "16:15") or "16:15").strip()
                if hhmm == eod_slot and self._last_eod_date != today_key:
                    self._last_eod_date = today_key
                    logger.info(f"[SWING_SCHED] Triggering scheduled EOD swing scan at {hhmm} IST...")
                    await self.executor.run_scan(trigger_type="SCHEDULED_EOD")

                if cfg.get("enable_morning_check", False):
                    morn_slot = str(cfg.get("scan_time_morning", "09:20") or "09:20").strip()
                    if hhmm == morn_slot and self._last_morning_date != today_key:
                        self._last_morning_date = today_key
                        logger.info(f"[SWING_SCHED] Triggering morning swing check at {hhmm} IST...")
                        await self.executor.run_scan(trigger_type="SCHEDULED_MORNING")
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"[SWING_SCHED] Scheduler error: {e}")
                await asyncio.sleep(60)
