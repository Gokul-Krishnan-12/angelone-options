import os
import asyncio
import html
import json
import logging
import datetime
import sqlite3
import threading
import time
import urllib.parse
import urllib.request
import urllib.error
import concurrent.futures
from typing import Any, Dict, List, Optional, Tuple
from smartapi_trader.utils.tz import now_ist, is_trading_day, ist_date_str
from smartapi_trader.utils.logger import logger


def _esc(val: Any) -> str:
    """Safely escapes dynamic values for Telegram HTML parse_mode."""
    return html.escape("" if val is None else str(val), quote=False)


def _fmt_inr(val: Any, signed: bool = False) -> str:
    """Formats rupee values consistently (e.g., +₹1,234.56 / -₹1,234.56)."""
    try:
        num = float(val or 0.0)
    except (ValueError, TypeError):
        num = 0.0
    if signed:
        prefix = "+" if num >= 0 else "-"
        return f"{prefix}₹{abs(num):,.2f}"
    if num < 0:
        return f"-₹{abs(num):,.2f}"
    return f"₹{num:,.2f}"


def _truncate_tg(text: str, limit: int = 4000) -> str:
    """Trims text cleanly on a line boundary to stay within Telegram's 4096-char limit."""
    if not text or len(text) <= limit:
        return text
    suffix = "\n<i>…(truncated)</i>"
    budget = max(0, limit - len(suffix))
    cut = text.rfind("\n", 0, budget)
    if cut < budget // 2:
        cut = budget
    return text[:cut] + suffix

class TelegramNotifier:
    """
    Dispatches Telegram notifications asynchronously for options trading events
    and daily End of Day (EOD) session performance reports.
    """
    def __init__(self, config: Optional[Dict[str, Any]] = None):
        self.config = config or {}
        self._executor = concurrent.futures.ThreadPoolExecutor(
            max_workers=3, thread_name_prefix="TelegramNotifier"
        )
        self.bot_token = str(self.config.get("bot_token") or os.environ.get("TELEGRAM_BOT_TOKEN", "")).strip()
        self.chat_id = str(self.config.get("chat_id") or os.environ.get("TELEGRAM_CHAT_ID", "")).strip()
        self.enabled = bool(self.config.get("enabled", True))
        self._last_panic_alert_time = 0.0
        self._last_panic_reason = ""
        self._last_discard_alert_time = 0.0
        self.stock_storage: Optional[Any] = None

    def update_config(self, config: Dict[str, Any]):
        self.config = config
        self.bot_token = str(self.config.get("bot_token", self.bot_token)).strip()
        self.chat_id = str(self.config.get("chat_id", self.chat_id)).strip()
        self.enabled = bool(self.config.get("enabled", self.enabled))

    def send_message_sync(
        self,
        text: str,
        parse_mode: str = "HTML",
        bot_token: Optional[str] = None,
        chat_id: Optional[str] = None,
    ) -> Tuple[bool, str]:
        """Synchronously dispatch a Telegram message via the Bot API."""
        token = (bot_token or self.bot_token).strip()
        cid = (chat_id or self.chat_id).strip()

        if not token or not cid:
            return False, "Bot Token and Chat ID are required."

        if parse_mode == "HTML":
            text = _truncate_tg(text, limit=4000)

        url = f"https://api.telegram.org/bot{token}/sendMessage"
        payload = {
            "chat_id": cid,
            "text": text,
            "parse_mode": parse_mode,
            "disable_web_page_preview": "true",
        }

        data = urllib.parse.urlencode(payload).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=data,
            headers={
                "User-Agent": "SmartAPIOptionsAgent/2.0",
                "Content-Type": "application/x-www-form-urlencoded",
            },
        )

        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                if resp.status == 200:
                    return True, "Message sent successfully"
                return False, f"Telegram API returned status {resp.status}"
        except urllib.error.HTTPError as e:
            try:
                err_body = e.read().decode("utf-8", errors="ignore")
            except Exception:
                err_body = str(e)
            logger.error(f"[TELEGRAM] HTTPError {e.code}: {err_body}")
            return False, f"Telegram Error {e.code}: {err_body}"
        except Exception as e:
            logger.error(f"[TELEGRAM] Connection error: {e}")
            return False, f"Network error: {e}"

    def send_message_async(
        self,
        text: str,
        parse_mode: str = "HTML",
        bot_token: Optional[str] = None,
        chat_id: Optional[str] = None,
    ):
        """Queue message in thread pool to avoid blocking trading tick loops."""
        if not self.enabled:
            return None
        return self._executor.submit(
            self.send_message_sync, text, parse_mode, bot_token, chat_id
        )

    def send_message(
        self,
        text: str,
        parse_mode: str = "HTML",
        bot_token: Optional[str] = None,
        chat_id: Optional[str] = None,
    ):
        """Standard alias for send_message_async."""
        return self.send_message_async(text, parse_mode, bot_token, chat_id)


    def notify_trade_entry(self, trade: Dict[str, Any]):
        """Notifies when a new options contract position is entered."""
        if not self.enabled or not self.config.get("notify_on_trade_entry", True):
            return

        symbol = trade.get("symbol", "N/A")
        opt_type = trade.get("option_type", "CE")
        entry_price = float(trade.get("entry_price", 0.0) or 0.0)
        signal_price = float(trade.get("signal_price", entry_price) or entry_price)
        slippage = float(trade.get("slippage", round(entry_price - signal_price, 2)) or 0.0)
        stop_loss = float(trade.get("stop_loss", 0.0) or 0.0)
        target_1 = float(trade.get("target_1", 0.0) or 0.0)
        quantity = int(trade.get("quantity", 0) or 0)
        lots = int(trade.get("lots", 1) or 1)
        mode = trade.get("mode", "PAPER")

        risk_pts = max(0.1, entry_price - stop_loss)
        risk_pct = (risk_pts / entry_price * 100.0) if entry_price > 0 else 0.0
        now_str = now_ist().strftime("%H:%M:%S")

        dir_icon = "🟢" if "CE" in opt_type else "🔴"
        mode_tag = "📝 PAPER" if mode == "PAPER" else "⚡ LIVE"
        strategy_label = trade.get("strategy_name") or trade.get("strategy") or "ILSME_Sniper"

        t1_label = f"₹{target_1:.2f}" if target_1 > 0 else "Dynamic"
        slip_txt = f" | Slip: {slippage:+.2f}" if abs(slippage) > 0.01 else ""

        message = (
            f"⚡ <b>NEW POSITION ENTERED</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"{dir_icon} <b>Instrument:</b> <b>{_esc(symbol)}</b>\n"
            f"🧠 <b>Strategy:</b> <code>{_esc(strategy_label)}</code>\n"
            f"📦 <b>Size:</b> {lots} Lot{'s' if lots > 1 else ''} ({quantity} Qty) @ ₹{entry_price:.2f}{slip_txt}\n"
            f"🛑 <b>Stop-Loss:</b> ₹{stop_loss:.2f} (-{risk_pct:.1f}%)\n"
            f"🎯 <b>Target 1:</b> {_esc(t1_label)}\n"
            f"🏷 <b>Mode:</b> {mode_tag} | ⏱ <b>Time:</b> {now_str} IST"
        )
        self.send_message_async(message)

    def notify_partial_tp1(self, trade: Dict[str, Any]):
        """Notifies when Target 1 is reached and partial gain is locked."""
        if not self.enabled or not self.config.get("notify_on_tp1", True):
            return

        symbol = trade.get("symbol", "N/A")
        booked_qty = trade.get("booked_qty", 0)
        price = float(trade.get("price", 0.0) or 0.0)
        gain_pts = float(trade.get("gain_pts", 0.0) or 0.0)
        pnl = float(trade.get("pnl", 0.0) or 0.0)
        mode = trade.get("mode", "PAPER")
        strategy_label = trade.get("strategy_name") or "ILSME_Sniper"
        now_str = now_ist().strftime("%H:%M:%S")

        message = (
            f"🎯 <b>TARGET 1 HIT — PARTIAL GAINS BOOKED</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"📈 <b>Instrument:</b> <b>{_esc(symbol)}</b>\n"
            f"📦 <b>Booked:</b> {booked_qty} units @ ₹{price:.2f}\n"
            f"💰 <b>Realized Gain:</b> <code>{_fmt_inr(pnl, signed=True)}</code> (+{gain_pts:.2f} pts)\n"
            f"🛡 <b>Action:</b> Stop-Loss on remaining lot moved to BREAKEVEN\n"
            f"🏷 <b>Mode:</b> {_esc(mode)} | ⏱ {now_str} IST"
        )
        self.send_message_async(message)

    def notify_breakeven_moved(self, trade: Dict[str, Any]):
        """Notifies when stop-loss is raised to entry (breakeven shift)."""
        if not self.enabled or not self.config.get("notify_on_breakeven", True):
            return

        symbol = trade.get("symbol", "N/A")
        be_price = float(trade.get("entry_price", 0.0) or 0.0)
        current_ltp = float(trade.get("current_ltp", 0.0) or 0.0)
        now_str = now_ist().strftime("%H:%M:%S")

        message = (
            f"🛡 <b>RISK FREE: SL MOVED TO BREAKEVEN</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"📊 <b>Instrument:</b> <b>{_esc(symbol)}</b>\n"
            f"🛑 <b>New Exchange SL:</b> ₹{be_price:.2f} (Entry Price)\n"
            f"⚡ <b>Current LTP:</b> ₹{current_ltp:.2f}\n"
            f"🔒 <b>Downside Risk:</b> 0.0% (Risk Eliminated)\n"
            f"⏱ <b>Time:</b> {now_str} IST"
        )
        self.send_message_async(message)

    def notify_trade_exit(self, trade: Dict[str, Any]):
        """Notifies when a trade position is fully closed."""
        if not self.enabled or not self.config.get("notify_on_trade_exit", True):
            return

        symbol = trade.get("symbol", "N/A")
        entry_price = float(trade.get("entry_price", 0.0) or 0.0)
        exit_price = float(trade.get("exit_price", 0.0) or 0.0)
        quantity = int(trade.get("quantity", 0) or 0)
        gross_pnl = float(trade.get("gross_pnl", 0.0) or trade.get("pnl", 0.0) or 0.0)
        total_charges = float(trade.get("total_charges", 65.0) or 0.0)
        net_pnl = float(trade.get("net_pnl", gross_pnl - total_charges))
        reason = str(trade.get("reason", "Target / Stop-Loss"))
        mode = trade.get("mode", "PAPER")
        strategy_label = trade.get("strategy_name") or trade.get("strategy") or "ILSME_Sniper"
        now_str = now_ist().strftime("%H:%M:%S")

        is_profit = net_pnl >= 0
        header = "🎯 <b>TRADE CLOSED — PROFIT BOOKED</b>" if is_profit else "🛑 <b>TRADE CLOSED — STOP-LOSS HIT</b>"
        trend_icon = "🟢" if is_profit else "🔴"
        pnl_str = f"+₹{net_pnl:,.2f}" if is_profit else f"-₹{abs(net_pnl):,.2f}"
        gross_str = f"+₹{gross_pnl:,.2f}" if gross_pnl >= 0 else f"-₹{abs(gross_pnl):,.2f}"
        pct_gain = ((exit_price - entry_price) / entry_price * 100.0) if entry_price > 0 else 0.0

        mode_tag = "📝 PAPER" if mode == "PAPER" else "⚡ LIVE"

        message = (
            f"{header}\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"{trend_icon} <b>Contract:</b> <b>{_esc(symbol)}</b>\n"
            f"🧠 <b>Strategy:</b> <code>{_esc(strategy_label)}</code>\n"
            f"💵 <b>Entry:</b> ₹{entry_price:.2f} ➜ <b>Exit:</b> ₹{exit_price:.2f} ({pct_gain:+.1f}%)\n"
            f"📦 <b>Quantity:</b> {quantity}\n"
            f"💰 <b>Gross P&amp;L:</b> {gross_str}\n"
            f"💸 <b>Charges &amp; Tax:</b> -₹{total_charges:,.2f}\n"
            f"{trend_icon} <b>Net Realized P&amp;L:</b> <code>{pnl_str}</code>\n"
            f"📋 <b>Exit Reason:</b> {_esc(reason)}\n"
            f"🏷 <b>Mode:</b> {mode_tag} | ⏱ <b>Time:</b> {now_str} IST"
        )
        self.send_message_async(message)

    def notify_scaling_advisory(self, stats: Dict[str, Any]):
        """Notifies operator when statistical conditions are met to scale capital up."""
        now_str = now_ist().strftime("%H:%M:%S")
        trades = stats.get("total_trades", 0)
        pf = stats.get("profit_factor", 0.0)
        winrate = stats.get("win_rate", 0.0)
        max_dd = stats.get("max_drawdown_pct", 0.0)
        avg_slip = stats.get("avg_slippage", 0.0)

        message = (
            f"🚀 <b>SYSTEM SCALING ADVISORY (GREEN LIGHT)</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"✅ <b>Milestone Achieved:</b> Statistical criteria met for Capital Scale-Up!\n\n"
            f"📊 <b>Track Record:</b>\n"
            f"  • Completed Trades: <code>{trades}</code>\n"
            f"  • Profit Factor: <code>{pf:.2f}</code>\n"
            f"  • Win Rate: <code>{winrate:.1f}%</code>\n"
            f"  • Max Drawdown: <code>{max_dd:.1f}%</code>\n"
            f"  • Average Slippage: <code>{avg_slip:.2f} pts</code>\n\n"
            f"💡 <b>Recommendation:</b> Allocation can be safely increased by <b>+25% capital</b>.\n"
            f"⏱ <b>Timestamp:</b> {now_str} IST"
        )
        self.send_message_async(message)

    def notify_discard_alert(self, reason: str, stats: Dict[str, Any]):
        """Dispatches high-priority quarantine alert when system health limits are breached."""
        if not self.enabled:
            return

        now_ts = time.time()
        last_alert = getattr(self, "_last_discard_alert_time", 0.0)
        if now_ts - last_alert < 600.0:
            logger.warning(f"[TELEGRAM] Suppressed duplicate quarantine alert (throttled): {reason}")
            return
        self._last_discard_alert_time = now_ts

        now_str = now_ist().strftime("%H:%M:%S")
        curr_dd = stats.get("drawdown_pct", 0.0)
        consec_losses = stats.get("consecutive_losses", 0)

        message = (
            f"🛑 <b>SYSTEM HEALTH ALERT: QUARANTINE TRIGGERED</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"⚠️ <b>Critical Violation:</b> <b>{_esc(reason)}</b>\n\n"
            f"📉 <b>Breach Metrics:</b>\n"
            f"  • Current Drawdown: <code>{curr_dd:.1f}%</code>\n"
            f"  • Consecutive Losses: <code>{consec_losses}</code>\n\n"
            f"🔒 <b>Action Required:</b> Halt trading immediately. Review risk settings.\n"
            f"⏱ <b>Timestamp:</b> {now_str} IST"
        )
        self.send_message_async(message)

    def notify_scan_no_trades(
        self,
        session_id: str,
        scan_count: int,
        interval_mins: int,
        stocks_evaluated: int,
        reason: str,
        provider: str = "AI",
        model: str = ""
    ):
        """Sends proactive status when an AI scan completes with 0 qualified setups (capital preserved in cash)."""
        if not self.enabled:
            return

        now_str = now_ist().strftime("%H:%M:%S")
        message = (
            f"🛡️ <b>AI SCAN COMPLETED: 0 Setups Qualified</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"📊 <b>Session:</b> <code>{_esc(session_id)}</code> (Scan #{scan_count})\n"
            f"⏱ <b>Interval:</b> {interval_mins}m | <b>Provider:</b> {_esc(provider)} ({_esc(model)})\n"
            f"🔍 <b>Evaluated:</b> <code>{stocks_evaluated}</code> eligible F&amp;O stocks\n\n"
            f"💡 <b>Market Regime &amp; Decision:</b>\n"
            f"<i>{_esc(reason)}</i>\n\n"
            f"💰 <b>Capital Status:</b> 100% Cash / Capital Protected.\n"
            f"⏱ <b>Timestamp:</b> {now_str} IST"
        )
        self.send_message_async(message)

    def notify_candidate_rejected(
        self,
        symbol: str,
        reason: str,
        setup_type: str = "Breakout",
        spot: Optional[float] = None
    ):
        """Notifies operator when a setup is screened out by quantitative safety filters (e.g. Sector Divergence)."""
        if not self.enabled:
            return

        # Throttle duplicate rejections for the same symbol within 10 minutes
        now_ts = time.time()
        last_rej_cache = getattr(self, "_last_rejected_cache", {})
        last_time = last_rej_cache.get(symbol, 0.0)
        if now_ts - last_time < 600.0:
            return
        last_rej_cache[symbol] = now_ts
        self._last_rejected_cache = last_rej_cache

        now_str = now_ist().strftime("%H:%M:%S")
        spot_str = f" | Spot: ₹{spot:.2f}" if spot and spot > 0 else ""
        message = (
            f"🚫 <b>SETUP REJECTED BY SAFETY ENGINE</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"📌 <b>Stock:</b> <b>{_esc(symbol)}</b> ({_esc(setup_type)}{spot_str})\n"
            f"⚠️ <b>Filter Rejection:</b>\n<i>{_esc(reason)}</i>\n\n"
            f"🛡️ <b>Safety Action:</b> Order aborted to protect capital against false breakouts.\n"
            f"⏱ <b>Timestamp:</b> {now_str} IST"
        )
        self.send_message_async(message)

    def notify_broker_rate_limit(self, endpoint: str, details: str = ""):
        """Sends high-priority operational alert when broker API rate limit (HTTP 429) is hit."""
        if not self.enabled:
            return

        now_ts = time.time()
        last_alert = getattr(self, "_last_rate_limit_alert_time", 0.0)
        # Throttle to at most once every 15 minutes to prevent alert storms
        if now_ts - last_alert < 900.0:
            return
        self._last_rate_limit_alert_time = now_ts

        now_str = now_ist().strftime("%H:%M:%S")
        message = (
            f"⚠️ <b>BROKER API ALERT: RATE LIMIT DETECTED</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"🔌 <b>Endpoint:</b> <code>{_esc(endpoint)}</code>\n"
            f"🛑 <b>Broker Response:</b> HTTP 429 (Access rate limit exceeded)\n"
            f"🛡️ <b>Automatic Safeguard:</b> Switched to cached quotes &amp; WebSocket stream. Synthetic exits are blocked.\n"
            f"⏱ <b>Timestamp:</b> {now_str} IST"
        )
        self.send_message_async(message)

    def notify_panic_triggered(self, reason: str = "Operator Manual Panic"):
        """Emergency circuit breaker notification with anti-spam throttling."""
        if not self.enabled:
            return

        now_ts = time.time()
        last_alert = getattr(self, "_last_panic_alert_time", 0.0)
        last_reason = getattr(self, "_last_panic_reason", "")
        # Debounce: strictly throttle duplicate panic notifications (min 30s cooldown between any panic, 15m for same reason)
        if (now_ts - last_alert < 30.0) or ((now_ts - last_alert < 900.0) and (reason == last_reason)):
            logger.warning(f"[TELEGRAM] Suppressed duplicate panic alert (throttled): {reason}")
            return

        self._last_panic_alert_time = now_ts
        self._last_panic_reason = reason

        now_str = now_ist().strftime("%H:%M:%S")
        message = (
            f"🚨 <b>EMERGENCY CIRCUIT BREAKER ACTIVATED</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"⚠️ <b>Action:</b> Panic switch triggered! All open positions liquidated at market.\n"
            f"🛑 <b>Reason:</b> {_esc(reason)}\n"
            f"🔒 <b>State:</b> Trading Engine HALTED\n"
            f"⏱ <b>Timestamp:</b> {now_str} IST"
        )
        self.send_message_async(message)

    def _query_stock_options_eod(self, storage: Any, ref_date: str) -> Dict[str, Any]:
        """Collects Stock Options daily trades, open positions, and RS-VCP-OI counts for `ref_date`."""
        result: Dict[str, Any] = {
            "paper": {"trades": [], "gross": 0.0, "charges": 0.0, "net": 0.0, "wins": 0, "losses": 0, "open_count": 0, "open_upnl": 0.0},
            "live": {"trades": [], "gross": 0.0, "charges": 0.0, "net": 0.0, "wins": 0, "losses": 0, "open_count": 0, "open_upnl": 0.0},
            "rs_vcp_oi": {},
        }
        if not storage:
            return result

        db_path = getattr(storage, "db_path", None)
        if db_path:
            try:
                with sqlite3.connect(db_path, check_same_thread=False) as conn:
                    conn.row_factory = sqlite3.Row
                    rows = conn.execute(
                        """
                        SELECT symbol, underlying, option_type, strike, quantity,
                               entry_price, exit_price, gross_pnl, charges, net_pnl,
                               exit_reason, is_paper, exit_time, created_at
                        FROM stock_options_trades
                        WHERE exit_time LIKE ? OR (COALESCE(exit_time, '') = '' AND created_at LIKE ?)
                        ORDER BY exit_time ASC, rowid ASC
                        """,
                        (f"{ref_date}%", f"{ref_date}%"),
                    ).fetchall()
                    for r in rows:
                        d = dict(r)
                        bucket = result["paper"] if int(d.get("is_paper", 1) or 0) == 1 else result["live"]
                        gross = float(d.get("gross_pnl") or 0.0)
                        chg = float(d.get("charges") or 0.0)
                        net = float(d.get("net_pnl") or (gross - chg))
                        bucket["trades"].append(d)
                        bucket["gross"] += gross
                        bucket["charges"] += chg
                        bucket["net"] += net
                        if net > 0:
                            bucket["wins"] += 1
                        else:
                            bucket["losses"] += 1

                    # RS-VCP-OI gate telemetry (safe if table not created yet)
                    tbl = conn.execute(
                        "SELECT name FROM sqlite_master WHERE type='table' AND name='rs_vcp_oi_decisions'"
                    ).fetchone()
                    if tbl:
                        drows = conn.execute(
                            """
                            SELECT mode, decision, COUNT(*) as cnt
                            FROM rs_vcp_oi_decisions
                            WHERE timestamp LIKE ?
                            GROUP BY mode, decision
                            """,
                            (f"{ref_date}%",),
                        ).fetchall()
                        for dr in drows:
                            mode_k = str(dr["mode"] or "PAPER").upper()
                            dec_k = str(dr["decision"] or "REJECTED").upper()
                            result["rs_vcp_oi"].setdefault(mode_k, {"APPROVED": 0, "REJECTED": 0})
                            result["rs_vcp_oi"][mode_k][dec_k] = int(dr["cnt"] or 0)
            except Exception as e:
                logger.error(f"[TELEGRAM] Error querying stock options EOD trades: {e}")

        for key, is_paper in (("paper", True), ("live", False)):
            try:
                if hasattr(storage, "get_positions"):
                    open_pos = storage.get_positions(is_paper=is_paper, open_only=True) or []
                    result[key]["open_count"] = len(open_pos)
                    result[key]["open_upnl"] = sum(float(p.get("unrealized_pnl") or 0.0) for p in open_pos)
            except Exception as e:
                logger.debug(f"[TELEGRAM] Error querying open stock positions ({key}): {e}")

        return result

    def _format_eod_bucket(self, title: str, trades: List[Dict[str, Any]], gross: float, charges: float, net: float, extra_lines: Optional[List[str]] = None) -> List[str]:
        total = len(trades)
        wins = sum(1 for t in trades if float(t.get("net_pnl") or 0.0) > 0)
        losses = total - wins
        winrate = (wins / total * 100.0) if total > 0 else 0.0
        net_icon = "🟢" if net >= 0 else "🔴"
        lines = [
            title,
            f"  • Trades: <b>{total}</b> ({wins}W / {losses}L • <code>{winrate:.0f}%</code>)",
            f"  • Gross: <code>{_fmt_inr(gross, signed=True)}</code> | Charges: <code>-{_fmt_inr(charges)}</code>",
            f"  • {net_icon} Net: <code>{_fmt_inr(net, signed=True)}</code>",
        ]
        for ex in (extra_lines or []):
            lines.append(f"  • {ex}")
        if trades:
            lines.append("  <b>Recent Trades:</b>")
            for t in trades[-8:]:
                t_sym = _esc(t.get("symbol", "OPT"))
                t_net = float(t.get("net_pnl") or 0.0)
                t_icon = "✅" if t_net > 0 else "❌"
                t_rsn = str(t.get("exit_reason") or "").strip()
                if len(t_rsn) > 36:
                    cut = t_rsn.rfind(" ", 0, 35)
                    t_rsn = (t_rsn[:cut] if cut > 12 else t_rsn[:35]).rstrip(" (:,;") + "…"
                rsn_short = f" <i>({_esc(t_rsn)})</i>" if t_rsn else ""
                lines.append(f"    {t_icon} <code>{t_sym}</code>: <code>{_fmt_inr(t_net, signed=True)}</code>{rsn_short}")
        else:
            lines.append("  <i>No trades closed today</i>")
        return lines

    def notify_eod_summary(
        self,
        state_mgr: Any,
        mode_override: Optional[str] = None,
        stock_storage: Optional[Any] = None,
        date_str_override: Optional[str] = None,
    ) -> Tuple[bool, str]:
        """
        Sends a clean, properly HTML-escaped End of Day (EOD) Performance Report
        covering Index Options, Stock Options (Paper & Live), RS-VCP-OI gate counts,
        and the Combined Day Total.
        """
        if not self.enabled:
            return False, "Telegram notifications disabled"

        if hasattr(state_mgr, "check_and_perform_daily_rollover"):
            state_mgr.check_and_perform_daily_rollover()

        cur_ist = now_ist()
        if date_str_override:
            ref_date = str(date_str_override).strip()
            try:
                date_disp = datetime.datetime.strptime(ref_date, "%Y-%m-%d").strftime("%d %b %Y")
            except ValueError:
                date_disp = _esc(ref_date)
        else:
            ref_date = ist_date_str()
            date_disp = cur_ist.strftime("%d %b %Y")
        now_str = cur_ist.strftime("%H:%M:%S")

        exec_mode = str(getattr(state_mgr, "execution_mode", "PAPER") or "PAPER").upper()
        if mode_override:
            exec_mode = str(mode_override).upper()

        # --- Index Options (Live & Paper reported independently) ---
        idx_live_trades = list(getattr(state_mgr, "completed_trades", []) or [])
        idx_paper_trades = list(getattr(state_mgr, "paper_completed_trades", []) or [])
        paper_status = str(getattr(state_mgr, "paper_agent_status", "IDLE") or "IDLE").upper()

        show_idx_live = (exec_mode in ("REAL", "LIVE") or len(idx_live_trades) > 0) and mode_override != "PAPER"
        show_idx_paper = (
            paper_status == "RUNNING"
            or len(idx_paper_trades) > 0
            or exec_mode == "PAPER"
            or mode_override == "PAPER"
        )

        comb_gross = 0.0
        comb_charges = 0.0
        comb_net = 0.0
        comb_trades = 0
        comb_wins = 0

        idx_sections: List[str] = []
        if show_idx_live:
            gross = float(getattr(state_mgr, "realized_pnl", 0.0) or 0.0)
            brokerage = float(getattr(state_mgr, "total_brokerage", 0.0) or 0.0)
            net = float(getattr(state_mgr, "net_pnl", gross - brokerage) or 0.0)
            rms = getattr(state_mgr, "broker_rms", {}) or {}
            net_eq = float(rms.get("net", 0.0) or getattr(state_mgr, "equity", 0.0) or 0.0)
            idx_sections.extend(
                self._format_eod_bucket(
                    "⚡ <b>LIVE</b>", idx_live_trades, gross, brokerage, net,
                    extra_lines=[f"Broker Net Balance: <code>{_fmt_inr(net_eq)}</code>"],
                )
            )
            comb_gross += gross
            comb_charges += brokerage
            comb_net += net
            comb_trades += len(idx_live_trades)
            comb_wins += sum(1 for t in idx_live_trades if float(t.get("net_pnl") or 0.0) > 0)

        if show_idx_paper:
            if idx_sections:
                idx_sections.append("")
            p_gross = float(getattr(state_mgr, "paper_realized_pnl", 0.0) or 0.0)
            p_chg = float(getattr(state_mgr, "paper_total_brokerage", 0.0) or 0.0)
            p_net = float(getattr(state_mgr, "paper_net_pnl", p_gross - p_chg) or 0.0)
            p_cap = float(getattr(state_mgr, "paper_capital", 50000.0) or 0.0)
            idx_sections.extend(
                self._format_eod_bucket(
                    "📝 <b>PAPER</b>", idx_paper_trades, p_gross, p_chg, p_net,
                    extra_lines=[f"Paper Capital: <code>{_fmt_inr(p_cap)}</code>"],
                )
            )
            comb_gross += p_gross
            comb_charges += p_chg
            comb_net += p_net
            comb_trades += len(idx_paper_trades)
            comb_wins += sum(1 for t in idx_paper_trades if float(t.get("net_pnl") or 0.0) > 0)

        # --- Stock Options (Live & Paper from SQLite) ---
        storage = stock_storage if stock_storage is not None else getattr(self, "stock_storage", None)
        so_data = self._query_stock_options_eod(storage, ref_date) if storage else None
        so_sections: List[str] = []
        rsvcp_lines: List[str] = []

        if so_data is not None:
            sl = so_data["live"]
            if sl["trades"] or sl["open_count"] > 0 or exec_mode in ("REAL", "LIVE"):
                extra = []
                if sl["open_count"] > 0:
                    extra.append(f"Open: <b>{sl['open_count']}</b> (uPnL: <code>{_fmt_inr(sl['open_upnl'], signed=True)}</code>)")
                so_sections.extend(
                    self._format_eod_bucket("⚡ <b>LIVE</b>", sl["trades"], sl["gross"], sl["charges"], sl["net"], extra_lines=extra)
                )
                comb_gross += sl["gross"]
                comb_charges += sl["charges"]
                comb_net += sl["net"]
                comb_trades += len(sl["trades"])
                comb_wins += sl["wins"]

            sp = so_data["paper"]
            if so_sections:
                so_sections.append("")
            extra_p = []
            if sp["open_count"] > 0:
                extra_p.append(f"Open: <b>{sp['open_count']}</b> (uPnL: <code>{_fmt_inr(sp['open_upnl'], signed=True)}</code>)")
            so_sections.extend(
                self._format_eod_bucket("📝 <b>PAPER</b>", sp["trades"], sp["gross"], sp["charges"], sp["net"], extra_lines=extra_p)
            )
            comb_gross += sp["gross"]
            comb_charges += sp["charges"]
            comb_net += sp["net"]
            comb_trades += len(sp["trades"])
            comb_wins += sp["wins"]

            for m_key in sorted(so_data["rs_vcp_oi"].keys()):
                counts = so_data["rs_vcp_oi"][m_key]
                app_c = counts.get("APPROVED", 0)
                rej_c = counts.get("REJECTED", 0)
                rsvcp_lines.append(f"  • <code>{_esc(m_key)}</code>: ✅ {app_c} Approved | 🚫 {rej_c} Rejected")

        # --- Assemble crisp unified HTML report ---
        header = [
            f"📊 <b>END OF DAY REPORT — {date_disp}</b>",
            "━━━━━━━━━━━━━━━━━━━━━━━",
        ]
        parts: List[str] = list(header)
        if idx_sections:
            parts.append("📈 <b>INDEX OPTIONS</b>")
            parts.extend(idx_sections)
            parts.append("")
        if so_sections:
            parts.append("🎯 <b>STOCK OPTIONS</b>")
            parts.extend(so_sections)
            parts.append("")
        if rsvcp_lines:
            parts.append("🧠 <b>RS-VCP-OI GATE (TODAY)</b>")
            parts.extend(rsvcp_lines)
            parts.append("")

        comb_losses = comb_trades - comb_wins
        comb_wr = (comb_wins / comb_trades * 100.0) if comb_trades > 0 else 0.0
        comb_icon = "🟢" if comb_net >= 0 else "🔴"
        parts.extend([
            "━━━━━━━━━━━━━━━━━━━━━━━",
            "🧮 <b>COMBINED DAY TOTAL</b>",
            f"  • Trades: <b>{comb_trades}</b> ({comb_wins}W / {comb_losses}L • <code>{comb_wr:.0f}%</code>)",
            f"  • Gross: <code>{_fmt_inr(comb_gross, signed=True)}</code> | Charges: <code>-{_fmt_inr(comb_charges)}</code>",
            f"  • {comb_icon} <b>Net P&amp;L:</b> <code>{_fmt_inr(comb_net, signed=True)}</code>",
            "━━━━━━━━━━━━━━━━━━━━━━━",
            f"⏱ <i>Generated at {now_str} IST</i>",
        ])

        full_msg = "\n".join(parts)
        if len(full_msg) <= 3900:
            return self.send_message_sync(full_msg)

        # Clean 2-part split if very busy day exceeds Telegram size cap
        msg_1 = "\n".join(header + ["📈 <b>INDEX OPTIONS</b>"] + (idx_sections or ["  <i>No index data</i>"]) + [f"\n⏱ <i>{now_str} IST (1/2)</i>"])
        msg_2_body = ["🎯 <b>STOCK OPTIONS</b>"] + (so_sections or ["  <i>No stock options data</i>"])
        if rsvcp_lines:
            msg_2_body.extend(["", "🧠 <b>RS-VCP-OI GATE (TODAY)</b>"] + rsvcp_lines)
        msg_2_body.extend([
            "",
            "━━━━━━━━━━━━━━━━━━━━━━━",
            "🧮 <b>COMBINED DAY TOTAL</b>",
            f"  • Trades: <b>{comb_trades}</b> ({comb_wins}W / {comb_losses}L • <code>{comb_wr:.0f}%</code>)",
            f"  • Gross: <code>{_fmt_inr(comb_gross, signed=True)}</code> | Charges: <code>-{_fmt_inr(comb_charges)}</code>",
            f"  • {comb_icon} <b>Net P&amp;L:</b> <code>{_fmt_inr(comb_net, signed=True)}</code>",
            f"⏱ <i>Generated at {now_str} IST (2/2)</i>",
        ])
        ok1, det1 = self.send_message_sync(msg_1)
        ok2, det2 = self.send_message_sync("\n".join(msg_2_body))
        if ok1 and ok2:
            return True, "Reports sent successfully"
        return False, det2 if not ok2 else det1

    def notify_market_holiday(self, dt: Optional[datetime.datetime] = None, holiday_name: str = "Exchange Holiday"):
        """Dispatches 09:00 AM IST Telegram reminder on weekday exchange market holidays."""
        now = dt if dt is not None else now_ist()
        date_str = now.strftime("%A, %d %B %Y")
        now_str = now.strftime("%H:%M:%S")

        message = (
            f"🏖️ <b>MARKET HOLIDAY REMINDER</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"📅 <b>Date:</b> {date_str}\n"
            f"🎉 <b>Occasion:</b> <b>{_esc(holiday_name)}</b>\n\n"
            f"🏛️ <b>NSE &amp; BSE markets are CLOSED today for trading.</b>\n\n"
            f"🛡️ <b>Engine Status:</b>\n"
            f"  • Live Execution: ⏸️ PAUSED\n"
            f"  • Stock Options Radar: ⏸️ PAUSED\n"
            f"  • Capital &amp; Margin: 100% Protected\n\n"
            f"Autonomous trade execution and intraday AI scanning will resume on the next official trading session.\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"⏱ <i>Dispatched at {now_str} IST</i>"
        )
        self.send_message_async(message)


class TelegramBotController:
    """
    Listens for inbound Telegram bot commands from the user to provide 2-way remote control,
    matching angelone-swing functionality.
    
    Supported commands:
    - /status: Shows live system state, active positions, daily P&L, balance
    - /positions: Detailed active open option contracts with live LTP and unrealized P&L
    - /eod: Immediately generates and sends the End of Day (EOD) Report
    - /trades: Lists today's closed trades with Gross PnL, Brokerage, and Net PnL
    - /start [paper|live]: Starts paper or live trading agent
    - /stop: Pauses active trading agent
    - /squareoff or /panic: Emergency liquidation of all active positions
    - /help: Shows command list
    """
    def __init__(self, notifier: TelegramNotifier, state_manager: Any, orchestrator: Any = None):
        self.notifier = notifier
        self.state_mgr = state_manager
        self.orchestrator = orchestrator
        self._running = False
        self._thread: Optional[threading.Thread] = None
        self._last_update_id = 0
        self._lock = threading.Lock()

    def is_running(self) -> bool:
        return self._running and self._thread is not None and self._thread.is_alive()

    def start(self) -> bool:
        with self._lock:
            if self.is_running():
                return True

            if not self.notifier.enabled:
                logger.info("[TELEGRAM_BOT] Disabled in settings.")
                return False

            if not self.notifier.bot_token or not self.notifier.chat_id:
                logger.warning("[TELEGRAM_BOT] Missing bot_token or chat_id.")
                return False

            self._running = True
            self._thread = threading.Thread(
                target=self._poll_loop,
                daemon=True,
                name="TelegramBotController"
            )
            self._thread.start()
            logger.info(f"[TELEGRAM_BOT] 2-way bot controller started for Chat ID: {self.notifier.chat_id}")
            return True

    def stop(self):
        with self._lock:
            self._running = False
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=1.0)
            self._thread = None
        logger.info("[TELEGRAM_BOT] Controller stopped.")

    def _run_async(self, coro, timeout: float = 45.0):
        """Dispatches an async coroutine onto the orchestrator event loop safely."""
        loop = getattr(self.orchestrator, "loop", None) if self.orchestrator else None
        if loop and loop.is_running():
            future = asyncio.run_coroutine_threadsafe(coro, loop)
            return future.result(timeout=timeout)
        else:
            try:
                cur_loop = asyncio.get_event_loop()
                if cur_loop.is_running():
                    future = asyncio.run_coroutine_threadsafe(coro, cur_loop)
                    return future.result(timeout=timeout)
                return cur_loop.run_until_complete(coro)
            except Exception:
                return asyncio.run(coro)

    def _fetch_updates(self, offset: int, timeout: int = 10) -> List[Dict[str, Any]]:
        url = f"https://api.telegram.org/bot{self.notifier.bot_token}/getUpdates?offset={offset}&timeout={timeout}"
        req = urllib.request.Request(url, headers={"User-Agent": "SmartAPIOptionsAgent/2.0"})
        with urllib.request.urlopen(req, timeout=timeout + 5) as resp:
            if resp.status == 200:
                payload = json.loads(resp.read().decode("utf-8"))
                if payload.get("ok", False):
                    return payload.get("result", [])
        return []

    def _poll_loop(self):
        logger.info("[TELEGRAM_BOT] Polling loop active.")
        while self._running:
            try:
                updates = self._fetch_updates(self._last_update_id, timeout=10)
                for update in updates:
                    update_id = update.get("update_id", 0)
                    if update_id >= self._last_update_id:
                        self._last_update_id = update_id + 1

                    msg = update.get("message")
                    if msg:
                        self._process_message(msg)
            except Exception as e:
                time.sleep(2)

    def _process_message(self, message: Dict[str, Any]):
        chat = message.get("chat", {})
        cid = str(chat.get("id", "")).strip()
        text = str(message.get("text", "")).strip()

        if not text:
            return

        # Security check: authorize configured chat_id only
        if cid != self.notifier.chat_id:
            logger.warning(f"[TELEGRAM_BOT] Unauthorized access attempt from Chat ID: {cid}")
            self.notifier.send_message_async(
                "⛔ <b>Access Denied</b>\nThis bot is private to the account owner.",
                chat_id=cid
            )
            return

        parts = text.split()
        raw_cmd = parts[0].lower().split("@")[0]
        args = parts[1:]

        response = self.dispatch_command(raw_cmd, args)
        if response:
            self.notifier.send_message_async(response)

    def dispatch_command(self, cmd: str, args: List[str]) -> str:
        if cmd in ("/status", "status"):
            return self._cmd_status()
        elif cmd in ("/health", "health", "/ping", "ping"):
            return self._cmd_health()
        elif cmd in ("/positions", "positions"):
            return self._cmd_positions()
        elif cmd in ("/trades", "trades"):
            return self._cmd_trades()
        elif cmd in ("/eod", "eod", "/report", "report"):
            return self._cmd_eod()
        elif cmd in ("/start", "start"):
            return self._cmd_start(args)
        elif cmd in ("/start_real", "start_real", "/real", "real", "/start_live", "start_live", "/live", "live"):
            return self._cmd_start(["real"])
        elif cmd in ("/start_paper", "start_paper", "/paper", "paper"):
            return self._cmd_start(["paper"])
        elif cmd in ("/scan", "scan", "/scanner", "scanner", "/radar", "radar"):
            return self._cmd_scanner(args)
        elif cmd in ("/resume", "resume", "/reset", "reset", "/reset_panic", "reset_panic"):
            return self._cmd_reset_panic()
        elif cmd in ("/stop", "stop"):
            return self._cmd_stop(args)
        elif cmd in ("/squareoff", "squareoff", "/panic", "panic"):
            return self._cmd_squareoff()
        elif cmd in ("/holidays", "holidays", "/holiday", "holiday"):
            return self._cmd_holidays(args)
        elif cmd in ("/help", "help"):
            return self._cmd_help()
        else:
            return (
                f"❓ Unknown command: <code>{_esc(cmd)}</code>\n\n"
                "Use /help to see all available remote commands."
            )

    def _cmd_health(self) -> str:
        """Detailed server and stream diagnostic health check."""
        from smartapi_trader.utils.tz import now_ist, is_trading_day
        now = now_ist()
        now_t = now.time()
        is_weekday = (now.weekday() < 5)
        is_mkt_hours = is_weekday and (datetime.time(9, 15) <= now_t <= datetime.time(15, 30))
        
        stream_client = getattr(self.orchestrator, "stream_client", None)
        is_ws_conn = getattr(stream_client, "is_connected", False) if stream_client else False
        total_ticks = getattr(stream_client, "total_ticks_received", 0) if stream_client else 0
        last_tick_t = getattr(stream_client, "last_tick_time", 0.0) if stream_client else 0.0
        sec_since_tick = int(time.time() - last_tick_t) if last_tick_t > 0 else -1

        paper_status = getattr(self.state_mgr, "paper_agent_status", "PAUSED")
        real_status = getattr(self.state_mgr, "real_agent_status", "PAUSED")
        panic = getattr(self.state_mgr, "is_panic_active", False)

        feed_badge = "🟢 CONNECTED" if is_ws_conn else "🔴 DISCONNECTED"
        if sec_since_tick >= 0 and sec_since_tick < 60:
            tick_badge = f"🟢 Flowing ({sec_since_tick}s ago | {total_ticks:,} total)"
        elif sec_since_tick >= 60:
            tick_badge = f"⚠️ Idle ({sec_since_tick}s ago | {total_ticks:,} total)"
        else:
            tick_badge = "⚪ No ticks recorded"

        mkt_badge = "🟢 ACTIVE (09:15 - 15:30 IST)" if is_mkt_hours else "⚪ CLOSED (Pre/Post Market or Weekend)"

        health_ok = True
        if is_mkt_hours:
            if not is_ws_conn or panic:
                health_ok = False

        overall_badge = "✅ ALL SYSTEMS HEALTHY & RUNNING AS EXPECTED" if health_ok else "⚠️ ABNORMALITY DETECTED"

        return (
            f"🩺 <b>SERVER HEALTH & DIAGNOSTIC REPORT</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"🕒 <b>Server Time:</b> {now.strftime('%Y-%m-%d %H:%M:%S')} IST\n"
            f"🏛 <b>Market Session:</b> {mkt_badge}\n"
            f"🚦 <b>Overall Status:</b> <b>{overall_badge}</b>\n\n"
            f"📡 <b>SmartAPI Stream:</b> {feed_badge}\n"
            f"📊 <b>Tick Ingestion:</b> {tick_badge}\n"
            f"📝 <b>Paper Agent:</b> <code>{paper_status}</code>\n"
            f"⚡ <b>Real Live Agent:</b> <code>{real_status}</code>\n"
            f"🚨 <b>Panic State:</b> {'🚨 ACTIVE' if panic else '✅ NORMAL'}\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"<i>Send /status for capital & PnL, or /positions for active trades.</i>"
        )

    def _cmd_status(self) -> str:
        mode = self.state_mgr.execution_mode
        paper_status = getattr(self.state_mgr, "paper_agent_status", "PAUSED")
        real_status = getattr(self.state_mgr, "real_agent_status", "PAUSED")
        panic = getattr(self.state_mgr, "is_panic_active", False)
        
        open_pos = [p for p in self.state_mgr.positions.values() if p.is_open]
        pos_count = len(open_pos)

        if mode == "PAPER":
            cap = getattr(self.state_mgr, "paper_capital", 0.0)
            avail = getattr(self.state_mgr, "paper_available_margin", 0.0)
            pnl = getattr(self.state_mgr, "paper_net_pnl", 0.0)
            trades_count = len(getattr(self.state_mgr, "paper_completed_trades", []))
        else:
            cap = getattr(self.state_mgr, "equity", 0.0)
            avail = getattr(self.state_mgr, "available_margin", 0.0)
            pnl = getattr(self.state_mgr, "net_pnl", 0.0)
            trades_count = getattr(self.state_mgr, "trades_taken_today", 0)

        # Broker live balance telemetry
        rms = getattr(self.state_mgr, "broker_rms", {})
        live_avail = float(rms.get("availablecash", 0.0) or rms.get("net", 0.0) or 0.0)
        is_synced = rms.get("is_live_synced", False)
        min_cap = 50000.0
        if self.orchestrator and hasattr(self.orchestrator, "settings"):
            min_cap = float(self.orchestrator.settings.get("risk", {}).get("min_capital_required", 50000.0))

        live_cap_badge = (
            f"🟢 ₹{live_avail:,.2f}" if live_avail >= min_cap
            else f"🔴 ₹{live_avail:,.2f} (Below ₹{min_cap:,.0f} Min)"
        ) if is_synced else "⚪ Not Connected"

        pnl_icon = "🟢" if pnl >= 0 else "🔴"
        pnl_display = f"{pnl_icon} ₹{pnl:+,.2f}"

        status_flag = "🚨 PANIC / HALTED" if panic else ("🟢 ACTIVE" if (paper_status == "RUNNING" or real_status == "RUNNING") else "🟡 PAUSED")

        # Spot indices
        spots = getattr(self.state_mgr, "spot_levels", {})
        nifty_spot = spots.get("NIFTY", {}).get("spot", 0.0)
        bnf_spot = spots.get("BANKNIFTY", {}).get("spot", 0.0)
        indices_line = f"📈 <b>Live Spots:</b> NIFTY: <code>{nifty_spot:,.2f}</code> | BNF: <code>{bnf_spot:,.2f}</code>\n"

        so_status_line = ""
        if self.orchestrator:
            so_live = getattr(self.orchestrator, "stock_live_agent", None)
            so_paper = getattr(self.orchestrator, "stock_paper_agent", None)
            so_scanner = getattr(self.orchestrator, "intraday_scanner", None)
            if so_live or so_paper:
                so_live_st = getattr(so_live, "status", "IDLE") if so_live else "N/A"
                so_paper_st = getattr(so_paper, "status", "IDLE") if so_paper else "N/A"
                if getattr(so_scanner, "is_active", False):
                    now = now_ist()
                    if not is_trading_day(now):
                        so_scanner_st = "HOLIDAY"
                    elif hasattr(so_scanner, "session_start") and hasattr(so_scanner, "session_end") and not (so_scanner.session_start <= now.time() <= so_scanner.session_end):
                        so_scanner_st = "OFF-HOURS"
                    else:
                        so_scanner_st = "SCANNING"
                else:
                    so_scanner_st = "IDLE"
                so_status_line = f"🎯 <b>Stock Options:</b> Live={so_live_st} | Paper={so_paper_st} | Radar={so_scanner_st}\n"

        return (
            f"🤖 <b>OPTIONS SNIPER ENGINE STATUS</b>\n\n"
            f"🏷 <b>Execution Mode:</b> <code>{mode}</code>\n"
            f"🚦 <b>System State:</b> {status_flag}\n"
            f"{indices_line}"
            f"📝 <b>Index Paper Agent:</b> {paper_status}\n"
            f"⚡ <b>Index Live Agent:</b> {real_status}\n"
            f"{so_status_line}\n"
            f"💼 <b>Active Capital:</b> ₹{cap:,.2f}\n"
            f"💳 <b>Available Margin:</b> ₹{avail:,.2f}\n"
            f"🏦 <b>Live Angel One Cash:</b> {live_cap_badge}\n"
            f"💰 <b>Today's Net P&L:</b> <code>{pnl_display}</code>\n"
            f"📊 <b>Active Positions:</b> {pos_count}\n"
            f"🔢 <b>Trades Taken:</b> {trades_count}\n\n"
            f"Send /health for diagnostics, /positions for trades, or /help for menu."
        )

    def _cmd_positions(self) -> str:
        open_pos = [p for p in self.state_mgr.positions.values() if p.is_open]
        lines: List[str] = []

        if open_pos:
            lines.append("📈 <b>INDEX OPTIONS (ACTIVE):</b>")
            for p in open_pos:
                ltp = float(p.current_ltp or 0.0)
                pnl = (ltp - float(p.entry_price or 0.0)) * int(p.quantity or 0)
                icon = "🟢" if pnl >= 0 else "🔴"
                lines.append(
                    f"{icon} <b>{_esc(p.symbol)}</b>\n"
                    f"   Qty: {p.quantity} | Entry: ₹{p.entry_price:.2f} | LTP: ₹{ltp:.2f}\n"
                    f"   SL: ₹{p.stop_loss:.2f} | TP1: ₹{p.target_1:.2f}\n"
                    f"   Unrealized P&amp;L: <code>{_fmt_inr(pnl, signed=True)}</code>\n"
                )

        # Include Stock Options positions even when Index positions are empty
        if self.orchestrator and getattr(self.orchestrator, "stock_storage", None):
            try:
                live_so = self.orchestrator.stock_storage.get_positions(is_paper=False, open_only=True)
                if live_so:
                    if lines:
                        lines.append("")
                    lines.append("⚡ <b>STOCK OPTIONS (LIVE):</b>")
                    for sp in live_so:
                        pnl = float(sp.get("unrealized_pnl", 0.0) or 0.0)
                        icon = "🟢" if pnl >= 0 else "🔴"
                        lines.append(
                            f"{icon} <b>{_esc(sp.get('symbol'))}</b> ({_esc(sp.get('option_type'))})\n"
                            f"   Qty: {sp.get('quantity', 0)} | Entry: ₹{float(sp.get('entry_price', 0)):.2f} | LTP: ₹{float(sp.get('current_ltp', 0)):.2f}\n"
                            f"   SL: ₹{float(sp.get('stop_loss', 0)):.2f} | T1: ₹{float(sp.get('target_1', 0)):.2f}\n"
                            f"   Unrealized P&amp;L: <code>{_fmt_inr(pnl, signed=True)}</code>\n"
                        )
                paper_so = self.orchestrator.stock_storage.get_positions(is_paper=True, open_only=True)
                if paper_so:
                    if lines:
                        lines.append("")
                    lines.append("📝 <b>STOCK OPTIONS (PAPER):</b>")
                    for sp in paper_so:
                        pnl = float(sp.get("unrealized_pnl", 0.0) or 0.0)
                        icon = "🟢" if pnl >= 0 else "🔴"
                        lines.append(
                            f"{icon} <b>{_esc(sp.get('symbol'))}</b> ({_esc(sp.get('option_type'))})\n"
                            f"   Qty: {sp.get('quantity', 0)} | Entry: ₹{float(sp.get('entry_price', 0)):.2f} | LTP: ₹{float(sp.get('current_ltp', 0)):.2f}\n"
                            f"   SL: ₹{float(sp.get('stop_loss', 0)):.2f} | T1: ₹{float(sp.get('target_1', 0)):.2f}\n"
                            f"   Unrealized P&amp;L: <code>{_fmt_inr(pnl, signed=True)}</code>\n"
                        )
            except Exception as e:
                logger.error(f"[TELEGRAM_BOT] Error fetching stock options positions: {e}")

        if not lines:
            return "📭 <b>No active open positions.</b> Engine is scanning for qualified setups."

        return "📊 <b>ACTIVE OPEN POSITIONS</b>\n━━━━━━━━━━━━━━━━━━━━━━━\n" + "\n".join(lines)

    def _cmd_trades(self) -> str:
        real_trades = list(getattr(self.state_mgr, "completed_trades", []) or [])
        paper_trades = list(getattr(self.state_mgr, "paper_completed_trades", []) or [])
        lines: List[str] = []

        if real_trades:
            lines.append("⚡ <b>INDEX OPTIONS (LIVE TODAY):</b>")
            for t in real_trades[-5:]:
                net = float(t.get("net_pnl", 0.0) or 0.0)
                icon = "🟢" if net >= 0 else "🔴"
                lines.append(
                    f"{icon} <b>{_esc(t.get('symbol'))}</b>\n"
                    f"   Entry: ₹{float(t.get('entry_price', 0)):.2f} ➔ Exit: ₹{float(t.get('exit_price', 0)):.2f} (Qty: {t.get('quantity', 0)})\n"
                    f"   Gross: {_fmt_inr(t.get('gross_pnl', 0), signed=True)} | Charges: -₹{float(t.get('total_charges', 0)):,.2f}\n"
                    f"   Net P&amp;L: <code>{_fmt_inr(net, signed=True)}</code>"
                )
            lines.append("")

        if paper_trades:
            lines.append("📝 <b>INDEX OPTIONS (PAPER TODAY):</b>")
            for t in paper_trades[-5:]:
                net = float(t.get("net_pnl", 0.0) or 0.0)
                icon = "🟢" if net >= 0 else "🔴"
                lines.append(
                    f"{icon} <b>{_esc(t.get('symbol'))}</b>\n"
                    f"   Entry: ₹{float(t.get('entry_price', 0)):.2f} ➔ Exit: ₹{float(t.get('exit_price', 0)):.2f} (Qty: {t.get('quantity', 0)})\n"
                    f"   Gross: {_fmt_inr(t.get('gross_pnl', 0), signed=True)} | Charges: -₹{float(t.get('total_charges', 0)):,.2f}\n"
                    f"   Net P&amp;L: <code>{_fmt_inr(net, signed=True)}</code>"
                )

        # Include Stock Options Trades even when Index trades are empty
        if self.orchestrator and getattr(self.orchestrator, "stock_storage", None):
            try:
                so_live = self.orchestrator.stock_storage.get_trades(is_paper=False, limit=5)
                if so_live:
                    if lines:
                        lines.append("")
                    lines.append("⚡ <b>STOCK OPTIONS (LIVE RECENT):</b>")
                    for t in so_live:
                        net = float(t.get("net_pnl", 0.0) or 0.0)
                        icon = "🟢" if net >= 0 else "🔴"
                        lines.append(
                            f"{icon} <b>{_esc(t.get('symbol'))}</b>\n"
                            f"   Entry: ₹{float(t.get('entry_price', 0)):.2f} ➔ Exit: ₹{float(t.get('exit_price', 0)):.2f} (Qty: {t.get('quantity', 0)})\n"
                            f"   Net P&amp;L: <code>{_fmt_inr(net, signed=True)}</code> ({_esc(t.get('exit_reason', 'Closed'))})"
                        )
                so_paper = self.orchestrator.stock_storage.get_trades(is_paper=True, limit=5)
                if so_paper:
                    if lines:
                        lines.append("")
                    lines.append("📝 <b>STOCK OPTIONS (PAPER RECENT):</b>")
                    for t in so_paper:
                        net = float(t.get("net_pnl", 0.0) or 0.0)
                        icon = "🟢" if net >= 0 else "🔴"
                        lines.append(
                            f"{icon} <b>{_esc(t.get('symbol'))}</b>\n"
                            f"   Entry: ₹{float(t.get('entry_price', 0)):.2f} ➔ Exit: ₹{float(t.get('exit_price', 0)):.2f} (Qty: {t.get('quantity', 0)})\n"
                            f"   Net P&amp;L: <code>{_fmt_inr(net, signed=True)}</code> ({_esc(t.get('exit_reason', 'Closed'))})"
                        )
            except Exception as e:
                logger.error(f"[TELEGRAM_BOT] Error fetching stock options trades: {e}")

        if not lines:
            return "📝 <b>No trades completed yet today (Neither Index nor Stock Options).</b>"

        return "📋 <b>TRADES LEDGER</b>\n━━━━━━━━━━━━━━━━━━━━━━━\n" + "\n".join(lines)

    def _cmd_eod(self) -> str:
        stock_storage = getattr(self.orchestrator, "stock_storage", None) if self.orchestrator else None
        ok, detail = self.notifier.notify_eod_summary(self.state_mgr, stock_storage=stock_storage)
        if ok:
            return "📬 <i>End of Day (EOD) Report dispatched above!</i>"
        return f"⚠️ <b>EOD Report Error:</b> <code>{_esc(detail)}</code>"

    def _cmd_start(self, args: List[str]) -> str:
        # If emergency panic was active, clear panic and reset daily risk circuit breaker
        if getattr(self.state_mgr, "is_panic_active", False):
            self.state_mgr.reset_panic()
            if self.orchestrator and hasattr(self.orchestrator, "risk_manager") and self.orchestrator.risk_manager:
                self.orchestrator.risk_manager.reset_daily_limits()

        sub = args[0].lower() if args else "paper"
        if sub in ("scanner", "radar", "stock", "stocks"):
            return self._start_scanner_cmd()
        elif sub in ("real", "live"):
            # 1. Verify broker credentials & active session
            auth_mgr = getattr(self.orchestrator, "auth_manager", None)
            if auth_mgr:
                if not auth_mgr.is_configured() or auth_mgr.is_simulated:
                    return (
                        "⛔ <b>CANNOT START REAL TRADING AGENT</b>\n\n"
                        "Angel One SmartAPI credentials are not configured or invalid in Settings.\n"
                        "Please configure valid API Key, Client Code, PIN, and TOTP Secret before arming live execution."
                    )
                # Refresh live RMS balance directly from Angel One
                try:
                    rms_res = auth_mgr.fetch_rms_balance()
                    if rms_res.get("status") and "data" in rms_res:
                        self.state_mgr.update_broker_rms(rms_res["data"])
                    else:
                        err = rms_res.get("message", "Broker RMS query failed")
                        return (
                            f"⛔ <b>CANNOT START REAL TRADING AGENT</b>\n\n"
                            f"Failed to verify live RMS balance with Angel One:\n"
                            f"<code>{_esc(err)}</code>\n\n"
                            f"Live trading cannot be armed without active broker margin confirmation."
                        )
                except Exception as e:
                    logger.error(f"[TELEGRAM_BOT] Exception refreshing RMS: {e}")
                    return (
                        f"⛔ <b>CANNOT START REAL TRADING AGENT</b>\n\n"
                        f"Broker RMS verification error: <code>{_esc(e)}</code>"
                    )

            # 2. Get minimum capital requirement
            min_cap = 50000.0
            if self.orchestrator and hasattr(self.orchestrator, "settings"):
                min_cap = float(self.orchestrator.settings.get("risk", {}).get("min_capital_required", 50000.0))

            # 3. Check capital adequacy and arm real agent
            success, msg = self.state_mgr.start_real_agent(min_capital=min_cap)
            if not success:
                rms = getattr(self.state_mgr, "broker_rms", {})
                avail = float(rms.get("availablecash", 0.0) or rms.get("net", 0.0) or 0.0)
                return (
                    f"⛔ <b>CANNOT START REAL TRADING AGENT</b>\n\n"
                    f"⚠️ <b>Insufficient Account Capital:</b>\n"
                    f"• Available Angel One Balance: <code>₹{avail:,.2f}</code>\n"
                    f"• Minimum Capital Required: <code>₹{min_cap:,.2f}</code>\n\n"
                    f"<i>Under the strict 1.5% risk management rule, 1 lot NIFTY option risk (~₹750) requires at least ₹{min_cap:,.0f} balance. Live execution remains locked until funds are deposited into your Angel One account.</i>"
                )
            return "⚡ <b>Real Live Trading Agent ARMED!</b> Live orders enabled."
        else:
            self.state_mgr.start_paper_agent()
            scanner_msg = ""
            if self.orchestrator and hasattr(self.orchestrator, "intraday_scanner") and self.orchestrator.intraday_scanner:
                if not self.orchestrator.intraday_scanner.is_active:
                    try:
                        self._run_async(self.orchestrator.intraday_scanner.start(), timeout=5.0)
                        scanner_msg = "\n🎯 <b>Stock Options Radar:</b> ARMED (Autonomous 5m scans active)"
                    except Exception as e:
                        logger.warning(f"[TELEGRAM_BOT] Auto-start scanner error: {e}")
            return f"📝 <b>Paper Trading Agent STARTED!</b> Virtual sandbox armed.{scanner_msg}"

    def _cmd_stop(self, args: List[str] = None) -> str:
        sub = args[0].lower() if args else ""
        if sub in ("scanner", "radar", "stock", "stocks"):
            return self._stop_scanner_cmd()
        self.state_mgr.pause_paper_agent()
        self.state_mgr.pause_real_agent()
        scanner_msg = ""
        if self.orchestrator and hasattr(self.orchestrator, "intraday_scanner") and self.orchestrator.intraday_scanner:
            if self.orchestrator.intraday_scanner.is_active:
                try:
                    self._run_async(self.orchestrator.intraday_scanner.stop(), timeout=5.0)
                    scanner_msg = "\n🎯 <b>Stock Options Radar:</b> STOPPED"
                except Exception as e:
                    logger.warning(f"[TELEGRAM_BOT] Stop scanner error: {e}")
        return f"⏸ <b>Trading Agents PAUSED.</b> Scanning paused.{scanner_msg}"

    def _cmd_scanner(self, args: List[str]) -> str:
        """Remote handler for /scan and /scanner commands."""
        if not self.orchestrator or not hasattr(self.orchestrator, "intraday_scanner") or not self.orchestrator.intraday_scanner:
            return "❌ <b>Stock Options Scanner is not available</b> on this instance."

        sub = args[0].lower() if args else ""

        if sub in ("start", "on", "enable", "resume"):
            return self._start_scanner_cmd()
        elif sub in ("stop", "off", "disable", "pause"):
            return self._stop_scanner_cmd()
        elif sub in ("now", "run", "force", "exec"):
            return self._execute_manual_scan()
        elif sub in ("status", "info"):
            return self._get_scanner_status_msg()
        else:
            # Default behavior for /scan without args: if running, trigger immediate scan; if idle, report status & controls
            if self.orchestrator.intraday_scanner.is_active:
                return self._execute_manual_scan()
            else:
                return self._get_scanner_status_msg()

    def _start_scanner_cmd(self) -> str:
        if not self.orchestrator or not hasattr(self.orchestrator, "intraday_scanner") or not self.orchestrator.intraday_scanner:
            return "❌ Stock Options Scanner not initialized."
        scanner = self.orchestrator.intraday_scanner
        if scanner.is_active:
            return f"🟢 <b>Stock Options Radar is ALREADY RUNNING.</b>\nInterval: {scanner.interval_mins}m | Universe: {len(scanner.selected_universe)} stocks."
        try:
            self._run_async(scanner.start(), timeout=5.0)
            return (
                f"🎯 <b>Stock Options Radar STARTED!</b>\n\n"
                f"⏱️ <b>Interval:</b> Every {scanner.interval_mins} mins\n"
                f"🕒 <b>Session:</b> {scanner.session_start.strftime('%H:%M')} – {scanner.session_end.strftime('%H:%M')} IST\n"
                f"📡 <b>Universe:</b> {len(scanner.selected_universe)} F&O liquid leaders\n\n"
                f"Automated AI scans will run continuously and alert you here on breakouts."
            )
        except Exception as e:
            return f"❌ Failed to start scanner: <code>{_esc(e)}</code>"

    def _stop_scanner_cmd(self) -> str:
        if not self.orchestrator or not hasattr(self.orchestrator, "intraday_scanner") or not self.orchestrator.intraday_scanner:
            return "❌ Stock Options Scanner not initialized."
        scanner = self.orchestrator.intraday_scanner
        if not scanner.is_active:
            return "🟡 <b>Stock Options Radar is already IDLE.</b>"
        try:
            self._run_async(scanner.stop(), timeout=5.0)
            return "⏸️ <b>Stock Options Radar STOPPED.</b> Background scanning paused."
        except Exception as e:
            return f"❌ Failed to stop scanner: <code>{_esc(e)}</code>"

    def _execute_manual_scan(self) -> str:
        if not self.orchestrator or not hasattr(self.orchestrator, "intraday_scanner") or not self.orchestrator.intraday_scanner:
            return "❌ Stock Options Scanner not initialized."
        scanner = self.orchestrator.intraday_scanner
        if scanner.is_scanning:
            return "⏳ <b>Scan in progress...</b> A market analysis is already actively executing."
        try:
            res = self._run_async(scanner.execute_scan(is_manual=True), timeout=45.0)
            if not isinstance(res, dict):
                return "✅ Manual scan triggered."
            status = res.get("status")
            if status == "success":
                scan_data = res.get("scan", {})
                cands = scan_data.get("candidates", [])
                if cands:
                    lines = [f"🎯 <b>AI SCAN COMPLETED: {len(cands)} Setup(s) Found!</b>\n"]
                    for c in cands:
                        sym = _esc(c.get("symbol"))
                        bias = _esc(c.get("bias"))
                        pc = c.get("primary_contract", {})
                        stk = _esc(pc.get("strike_price"))
                        typ = _esc(pc.get("option_type"))
                        prem = float(pc.get("indicative_premium") or 0.0)
                        tech = c.get("technical", {})
                        trig = float(tech.get("entry_trigger") or 0.0)
                        lines.append(f"• <b>{sym}</b> ({bias} • {stk} {typ} @ ₹{prem:.2f} | Trigger: ₹{trig:.2f})")
                    lines.append("\n🤖 <i>Candidates routed to Stock Options execution engine.</i>")
                    return "\n".join(lines)
                else:
                    reason = scan_data.get("no_trade_reason") or "No setups met the institutional filter criteria."
                    return f"⚖️ <b>Scan Complete: 0 Trades Qualified</b>\n\nReason: <i>{_esc(reason)}</i>\n🛡️ Capital is 100% preserved."
            elif status == "gated":
                return f"⏸️ <b>Scan Gated:</b> {_esc(res.get('message', 'Market consolidated.'))}"
            elif status == "outside_session":
                return f"⏰ <b>Outside Trading Session:</b> {_esc(res.get('message', 'Active 09:00 - 15:00 IST.'))}"
            else:
                return f"⚠️ <b>Scan Notice:</b> {_esc(res.get('message', status))}"
        except Exception as e:
            logger.error(f"[TELEGRAM_BOT] Manual scan failed: {e}")
            return f"❌ <b>Scan Failed:</b> <code>{_esc(str(e)[:150])}</code>"

    def _get_scanner_status_msg(self) -> str:
        if not self.orchestrator or not hasattr(self.orchestrator, "intraday_scanner") or not self.orchestrator.intraday_scanner:
            return "❌ Stock Options Scanner not initialized."
        scanner = self.orchestrator.intraday_scanner
        now = now_ist()
        if not scanner.is_active:
            status_badge = "🟡 IDLE"
        elif not is_trading_day(now):
            status_badge = "🏖️ PAUSED (NSE Trading Holiday / Weekend)"
        elif hasattr(scanner, "session_start") and hasattr(scanner, "session_end") and not (scanner.session_start <= now.time() <= scanner.session_end):
            status_badge = f"🌙 STANDBY (Outside Session: Active {scanner.session_start.strftime('%H:%M')}–{scanner.session_end.strftime('%H:%M')} IST)"
        else:
            status_badge = "🟢 RUNNING (Active Market Session)"

        scanning_badge = "⏳ Scanning..." if scanner.is_scanning else "Sleeping"
        last_scan_str = "Never"
        if scanner._last_scan_time > 0:
            dt = datetime.datetime.fromtimestamp(scanner._last_scan_time)
            last_scan_str = dt.strftime("%H:%M:%S IST")

        return (
            f"🎯 <b>STOCK OPTIONS RADAR STATUS</b>\n\n"
            f"🚦 <b>Radar State:</b> {status_badge}\n"
            f"⚙️ <b>Activity:</b> {scanning_badge}\n"
            f"⏱️ <b>Interval:</b> Every {scanner.interval_mins} mins\n"
            f"🕒 <b>Session:</b> {scanner.session_start.strftime('%H:%M')} – {scanner.session_end.strftime('%H:%M')} IST\n"
            f"📡 <b>Monitored Stocks:</b> {len(scanner.selected_universe)} F&O leaders\n"
            f"🕐 <b>Last Scan:</b> <code>{last_scan_str}</code>\n\n"
            f"• Send <code>/scan now</code> to run an instant AI scan.\n"
            f"• Send <code>/scan start</code> to turn on the background radar.\n"
            f"• Send <code>/scan stop</code> to pause background scanning."
        )

    def _cmd_reset_panic(self) -> str:
        self.state_mgr.reset_panic()
        if self.orchestrator and hasattr(self.orchestrator, "risk_manager") and self.orchestrator.risk_manager:
            self.orchestrator.risk_manager.reset_daily_limits()
        mode = self.state_mgr.execution_mode
        if mode == "PAPER":
            self.state_mgr.start_paper_agent()
        return "✅ <b>EMERGENCY PANIC CLEARED.</b> Circuit breakers reset and scanner re-armed."

    def _cmd_squareoff(self) -> str:
        self.state_mgr.trigger_panic()
        # Square off open index positions
        for p in list(self.state_mgr.positions.values()):
            if p.is_open:
                p.is_open = False
                self.state_mgr.record_completed_trade(
                    pnl=p.unrealized_pnl,
                    entry_price=p.entry_price,
                    exit_price=p.current_ltp,
                    quantity=p.quantity,
                    symbol=p.symbol,
                    is_paper=(self.state_mgr.execution_mode == "PAPER")
                )

        # Also square off Stock Options live positions and stop paper agent cleanly
        so_positions = 0
        if self.orchestrator and getattr(self.orchestrator, "stock_live_agent", None):
            try:
                kill_res = self.orchestrator.stock_live_agent.emergency_kill_switch()
                if asyncio.iscoroutine(kill_res):
                    res = self._run_async(kill_res, timeout=15.0)
                else:
                    res = kill_res
                if isinstance(res, dict):
                    so_positions = int(res.get("closed_positions", 0) or 0)
            except Exception as e:
                logger.error(f"[TELEGRAM_BOT] Stock options emergency kill error: {e}")
        if self.orchestrator and getattr(self.orchestrator, "stock_paper_agent", None):
            try:
                self.orchestrator.stock_paper_agent.stop()
            except Exception as e:
                logger.error(f"[TELEGRAM_BOT] Stock options paper stop error: {e}")

        return (
            f"🚨 <b>EMERGENCY SQUARE-OFF COMPLETE!</b>\n"
            f"All Index and Stock Options positions liquidated and engines halted.\n"
            f"Stock Options positions closed: {so_positions}"
        )

    def _cmd_holidays(self, args: List[str]) -> str:
        """Remote handler for /holidays command."""
        from smartapi_trader.utils.tz import (
            now_ist, is_market_holiday,
            get_holiday_description, get_upcoming_holidays,
            sync_nse_holidays, NSE_HOLIDAYS
        )

        sub = args[0].lower() if args else ""
        if sub in ("sync", "refresh", "update"):
            success = sync_nse_holidays()
            if success:
                return (
                    f"✅ <b>NSE Trading Holidays Synchronized!</b>\n"
                    f"Indexed <code>{len(NSE_HOLIDAYS)}</code> official exchange holidays for current and upcoming years."
                )
            else:
                return "⚠️ Could not reach NSE API; retained local cached holiday database."

        now = now_ist()
        is_today_holiday = is_market_holiday(now)
        today_desc = get_holiday_description(now)

        if is_today_holiday:
            today_badge = f"🏖️ <b>CLOSED</b> ({_esc(today_desc)})"
        elif now.weekday() >= 5:
            today_badge = "🏖️ <b>CLOSED</b> (Weekend)"
        else:
            today_badge = "🟢 <b>OPEN</b> (Normal Trading Session)"

        upcoming = get_upcoming_holidays(limit=6)
        up_lines = []
        for h in upcoming:
            d_obj = datetime.datetime.strptime(h["date"], "%Y-%m-%d")
            d_fmt = d_obj.strftime("%d-%b-%Y (%a)")
            up_lines.append(f"• <b>{d_fmt}</b>: {_esc(h['description'])}")

        up_text = "\n".join(up_lines) if up_lines else "No upcoming holidays recorded."

        return (
            f"📅 <b>NSE TRADING HOLIDAYS & CALENDAR</b>\n\n"
            f"🚦 <b>Today ({now.strftime('%d-%b-%Y')}):</b> {today_badge}\n\n"
            f"📌 <b>Next Upcoming Holidays:</b>\n"
            f"{up_text}\n\n"
            f"🔄 <i>Dynamic Sync is Active ({len(NSE_HOLIDAYS)} cached dates).</i>\n"
            f"Send <code>/holidays sync</code> to refresh directly from NSE."
        )

    def _cmd_help(self) -> str:
        return (
            "🤖 <b>OPTIONS SNIPER TELEGRAM COMMANDS</b>\n\n"
            "📊 <b>Market & Session:</b>\n"
            "• <code>/status</code> — System state, daily P&L, balance, agent status\n"
            "• <code>/health</code> — Server diagnostics, stream latency, market checks\n"
            "• <code>/positions</code> — Live active open contracts & unrealized P&L\n"
            "• <code>/trades</code> — Today's completed trades with charges\n"
            "• <code>/eod</code> — Generate and send End of Day performance report\n"
            "• <code>/holidays</code> — View upcoming NSE market holidays or sync calendar\n\n"
            "🕹 <b>Remote Engine Control:</b>\n"
            "• <code>/start paper</code> — Start paper trading agent (Index + Stock Options)\n"
            "• <code>/start live</code> — Arm real live Angel One execution\n"
            "• <code>/resume</code> or <code>/reset</code> — Clear emergency panic & reset circuit breakers\n"
            "• <code>/stop</code> — Pause active trading agents\n"
            "• <code>/squareoff</code> — Emergency Panic! Liquidate all contracts\n\n"
            "🎯 <b>Stock Options AI Radar:</b>\n"
            "• <code>/scan</code> or <code>/scan now</code> — Run instant on-demand AI breakout scan\n"
            "• <code>/scan start</code> — Turn ON autonomous background radar (5m scans)\n"
            "• <code>/scan stop</code> — Turn OFF background radar\n"
            "• <code>/scan status</code> — View radar interval, last scan & universe\n\n"
            "• <code>/help</code> — Show this commands menu"
        )
