"""
Read-Only Go-Live Readiness Monitor.
Reads trade data from stock_options.db and sends Telegram alerts.
NEVER modifies LIVE_ORDERS_ENABLED, settings, or code.
"""

import sqlite3
from typing import Dict, Any, List, Optional


class GoLiveReadinessMonitor:
    """Evaluates automatic + manual go-live readiness gates (missing data = FAIL)."""

    def __init__(
        self,
        db_path: str = "data/stock_options.db",
        frozen_commit: str = "",
        frozen_config_hash: str = "",
        manual_checks: Optional[Dict[str, bool]] = None,
    ):
        self.db_path = db_path
        self.frozen_commit = frozen_commit
        self.frozen_config_hash = frozen_config_hash
        self.manual_checks = {
            "audit_passed": False,
            "live_controls_match_paper": False,
            "live_exit_failure_tests_passed": False,
            "angelone_api_ip_approved": False,
            **(manual_checks or {}),
        }
        self._ready_sent = False

    def evaluate(
        self,
        current_commit: str = "",
        current_config_hash: str = "",
        tests_pass: Optional[bool] = None,
        unresolved_incidents: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Evaluates all automatic and manual checks. Missing data = FAIL."""
        try:
            conn = sqlite3.connect(self.db_path, timeout=10.0)
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                "SELECT position_id, net_pnl, is_estimated FROM stock_options_trades WHERE is_paper = 1"
            ).fetchall()
            conn.close()
        except Exception as e:
            return {"all_passed": False, "error": str(e), "message": f"HEARTBEAT ERROR: {e}"}

        # Group one trade per non-empty position_id; separate estimated trades
        grouped: Dict[str, float] = {}
        estimated_ids = set()
        for r in rows:
            pid = str(r["position_id"] or "").strip()
            if not pid:
                continue
            if int(r["is_estimated"] or 0) == 1:
                estimated_ids.add(pid)
                continue
            grouped[pid] = grouped.get(pid, 0.0) + float(r["net_pnl"] or 0.0)

        # Exclude any position_id that had an estimated leg
        clean_pnls: List[float] = [pnl for pid, pnl in grouped.items() if pid not in estimated_ids]
        trade_count = len(clean_pnls)
        net_pnl = round(sum(clean_pnls), 2)
        wins = [p for p in clean_pnls if p > 0]
        losses = [abs(p) for p in clean_pnls if p <= 0]
        pf = round(sum(wins) / sum(losses), 2) if sum(losses) > 0 else (99.0 if sum(wins) > 0 else 0.0)

        sorted_desc = sorted(clean_pnls, reverse=True)
        net_without_top2 = round(sum(sorted_desc[2:]), 2) if len(sorted_desc) > 2 else 0.0

        auto_checks = {
            "min_25_trades": trade_count >= 25,
            "net_pnl_positive": net_pnl > 0,
            "profit_factor_gt_1_3": pf > 1.3,
            "positive_without_top2": (trade_count >= 25 and net_without_top2 > 0),
            "freeze_unchanged": bool(
                self.frozen_commit and current_commit == self.frozen_commit
                and self.frozen_config_hash and current_config_hash == self.frozen_config_hash
            ),
            "tests_pass": bool(tests_pass is True),
            "no_unresolved_incidents": (unresolved_incidents == 0),
        }

        all_auto = all(auto_checks.values())
        all_manual = all(bool(v) for v in self.manual_checks.values())
        all_passed = all_auto and all_manual

        alert = None
        if trade_count >= 50 and net_pnl <= 0:
            alert = "STOP: review or drop strategy"
        elif all_passed and not self._ready_sent:
            self._ready_sent = True
            alert = "READY FOR MY REVIEW"

        daily_msg = (
            f"Daily 16:00 IST Heartbeat | Trades: {trade_count}/25 | "
            f"Net P&L: ₹{net_pnl:.2f} | PF: {pf} | "
            f"Ex-Top2: ₹{net_without_top2:.2f} | Estimated excluded: {len(estimated_ids)}"
        )

        return {
            "trade_count": trade_count,
            "estimated_excluded": len(estimated_ids),
            "net_pnl": net_pnl,
            "profit_factor": pf,
            "net_without_top2": net_without_top2,
            "auto_checks": auto_checks,
            "manual_checks": dict(self.manual_checks),
            "all_passed": all_passed,
            "alert": alert,
            "daily_message": daily_msg,
        }

    def send_telegram_report(self, notifier: Any, **eval_kwargs) -> Dict[str, Any]:
        """Evaluates readiness and dispatches daily summary + alert via TelegramNotifier."""
        res = self.evaluate(**eval_kwargs)
        if notifier and hasattr(notifier, "send_message"):
            msg = res.get("daily_message", "")
            if res.get("alert"):
                msg = f"{msg}\n\n🚨 <b>{res['alert']}</b>"
            if msg:
                notifier.send_message(msg)
        return res

    async def run_1600_ist_loop(self, notifier: Any):
        """Runs once daily at 16:00 IST on trading days."""
        import asyncio
        from smartapi_trader.utils.tz import now_ist, is_trading_day
        last_sent_date = ""
        while True:
            try:
                now = now_ist()
                today = now.strftime("%Y-%m-%d")
                if is_trading_day(now) and now.hour == 16 and now.minute == 0 and last_sent_date != today:
                    last_sent_date = today
                    self.send_telegram_report(notifier)
            except Exception:
                pass
            await asyncio.sleep(30)

