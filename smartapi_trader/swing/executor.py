"""
Swing Execution & Telegram Alert Dispatcher.
- PAPER mode (DEFAULT): places NO trades at all; persists screened setups & dispatches
  properly formatted, HTML-escaped Telegram alerts (Buy Price/Zone, SL, TP1/TP2,
  Position Sizing, Delivery Charges, Financials, Quarterly Results, Technicals, AI Thesis).
- LIVE mode: ONLY executes NSE Equity CNC LIMIT BUY orders when ALL 4 gates pass:
    1) swing_settings.live_enabled == True
    2) os.environ.get("LIVE_ORDERS_ENABLED") == "1"
    3) Authenticated, non-simulated Angel One SmartConnect session
    4) Deterministic SwingRiskManager approves (and AI didn't flag AVOID)
"""

import html
import os
import time
from typing import Any, Dict, List, Optional, Tuple
from smartapi_trader.swing.storage import SwingStorage
from smartapi_trader.swing.risk import SwingRiskManager
from smartapi_trader.swing.screener import SwingScreener
from smartapi_trader.swing.ai_analyst import SwingAIAnalyst
from smartapi_trader.utils.tz import now_ist, ist_date_str
from smartapi_trader.utils.logger import logger


def _esc(v: Any) -> str:
    return html.escape("" if v is None else str(v), quote=False)


def _fmt_num(v: Any, suffix: str = "", signed: bool = False) -> str:
    if v is None:
        return "N/A"
    try:
        n = float(v)
        if signed:
            return f"{n:+.1f}{suffix}"
        return f"{n:,.1f}{suffix}"
    except Exception:
        return "N/A"


def format_swing_telegram_alert(sig: Dict[str, Any], is_live_placed: bool = False, order_id: str = "") -> str:
    """Formats a crisp, HTML-escaped Telegram alert for a single swing setup."""
    sym = _esc(sig.get("symbol"))
    sector = _esc(sig.get("sector", "Equities"))
    setup = _esc(sig.get("setup_type", "SWING"))
    regime = _esc(sig.get("market_regime", "UNKNOWN"))
    mode_tag = f"⚡ LIVE CNC ORDER PLACED (<code>{_esc(order_id)}</code>)" if is_live_placed else "📝 PAPER ALERT (No Trade Placed)"

    fin = sig.get("financials") or {}
    qres = sig.get("results") or {}
    tech = sig.get("technicals") or {}
    ai = sig.get("ai") or {}
    warns = sig.get("risk_warnings") or []

    ai_dec = _esc(ai.get("decision") or "UNAVAILABLE")
    ai_conv = ai.get("conviction_score")
    ai_head = f"{ai_dec} ({ai_conv}/100)" if ai_conv is not None else ai_dec
    thesis = _esc(ai.get("thesis") or "")

    q_label = _esc(qres.get("latest_quarter") or "Latest Qtr")
    warn_block = ""
    if warns:
        warn_lines = "\n".join(f"  ⚠️ {_esc(w)}" for w in warns[:3])
        warn_block = f"\n<b>Risk Notes:</b>\n{warn_lines}\n"

    return (
        f"📈 <b>SWING SETUP — {sym}</b> ({sector})\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"🏷 <b>Mode:</b> {mode_tag}\n"
        f"🎯 <b>Setup:</b> <code>{setup}</code> | <b>Regime:</b> <code>{regime}</code>\n"
        f"⭐ <b>Score:</b> <code>{sig.get('composite_score', 0):.1f}/100</code> "
        f"(Tech: {sig.get('technical_score', 0):.0f} | Fund: {sig.get('fundamental_score', 0):.0f})\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"🟢 <b>Buy Price:</b> <code>₹{float(sig.get('buy_price', 0)):,.2f}</code> "
        f"(Zone: ₹{float(sig.get('buy_zone_low', 0)):,.2f}–₹{float(sig.get('buy_zone_high', 0)):,.2f})\n"
        f"🛑 <b>Stop-Loss:</b> <code>₹{float(sig.get('stop_loss', 0)):,.2f}</code> "
        f"(-{float(sig.get('stop_loss_pct', 0)):.1f}%)\n"
        f"🎯 <b>Target 1:</b> <code>₹{float(sig.get('target_1', 0)):,.2f}</code> | "
        f"<b>Target 2:</b> <code>₹{float(sig.get('target_2', 0)):,.2f}</code>\n"
        f"⚖️ <b>R:R:</b> <code>1:{float(sig.get('rr_ratio', 0)):.2f}</code> | "
        f"<b>Qty:</b> <code>{int(sig.get('qty', 0))}</code> shares "
        f"(₹{float(sig.get('position_value', 0)):,.0f})\n"
        f"🛡 <b>Max Risk:</b> <code>₹{float(sig.get('risk_amount', 0)):,.0f}</code> | "
        f"<b>Est CNC Tax:</b> ₹{float(sig.get('delivery_cost_est', 0)):,.0f}\n\n"
        f"💼 <b>Financials ({_esc(sig.get('fundamental_status', 'UNAVAILABLE'))}):</b>\n"
        f"  • P/E: <code>{_fmt_num(fin.get('pe_ratio'))}</code> | "
        f"ROCE: <code>{_fmt_num(fin.get('roce_pct'), '%')}</code> | "
        f"ROE: <code>{_fmt_num(fin.get('roe_pct'), '%')}</code> | "
        f"D/E: <code>{_fmt_num(fin.get('debt_to_equity'))}</code>\n"
        f"📊 <b>Results ({q_label}):</b>\n"
        f"  • Sales YoY: <code>{_fmt_num(qres.get('sales_yoy_pct'), '%', signed=True)}</code> | "
        f"Profit YoY: <code>{_fmt_num(qres.get('profit_yoy_pct'), '%', signed=True)}</code> | "
        f"OPM: <code>{_fmt_num(qres.get('opm_pct'), '%')}</code>\n"
        f"📐 <b>Technicals:</b>\n"
        f"  • RSI14: <code>{_fmt_num(tech.get('rsi_14'))}</code> | "
        f"Vol/50d: <code>{_fmt_num(tech.get('vol_ratio_50d'), 'x')}</code> | "
        f"RS3m vs NIFTY: <code>{_fmt_num(tech.get('rs_3m_vs_nifty_pct'), '%', signed=True)}</code> | "
        f"52W High: <code>{_fmt_num(tech.get('dist_52w_high_pct'), '%', signed=True)}</code>\n"
        f"🧠 <b>AI View:</b> <code>{ai_head}</code>"
        + (f"\n<i>{thesis}</i>" if thesis else "")
        + warn_block
        + f"\n━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"⏱ <i>{now_ist().strftime('%d %b %Y, %H:%M IST')}</i>"
    )


class SwingExecutor:
    def __init__(
        self,
        storage: SwingStorage,
        screener: Optional[SwingScreener] = None,
        ai_analyst: Optional[SwingAIAnalyst] = None,
        notifier: Optional[Any] = None,
        auth_manager: Optional[Any] = None,
        stock_market_data: Optional[Any] = None,
    ):
        self.storage = storage
        self.screener = screener or SwingScreener()
        self.ai_analyst = ai_analyst or SwingAIAnalyst()
        self.notifier = notifier
        self.auth_manager = auth_manager
        self.stock_market_data = stock_market_data
        self.risk_mgr = SwingRiskManager(storage.get_settings())
        self.is_scanning = False

    def is_live_allowed(self) -> Tuple[bool, str]:
        cfg = self.storage.get_settings()
        if not cfg.get("live_enabled", False):
            return False, "Swing Live mode is disabled in settings."
        if os.environ.get("LIVE_ORDERS_ENABLED", "0") != "1":
            return False, "LIVE_ORDERS_ENABLED=1 env safety lock is not set."
        if not self.auth_manager or getattr(self.auth_manager, "is_simulated", True) or not getattr(self.auth_manager, "smart_api", None):
            return False, "Angel One live SmartAPI session is not active."
        return True, "OK"

    def _resolve_eq_token(self, symbol: str) -> str:
        if self.stock_market_data and hasattr(self.stock_market_data, "_resolve_nse_token"):
            tok = self.stock_market_data._resolve_nse_token(symbol)
            if tok and str(tok).isdigit():
                return str(tok)
        return ""

    def _place_live_cnc_order(self, sig: Dict[str, Any]) -> Tuple[bool, str, str]:
        """Submits a guarded NSE Equity CNC LIMIT BUY order via Angel One SmartAPI."""
        ok_live, live_msg = self.is_live_allowed()
        if not ok_live:
            return False, "", live_msg

        sym = str(sig["symbol"]).upper().strip()
        tok = self._resolve_eq_token(sym)
        if not tok:
            return False, "", f"Missing verified NSE equity token for {sym}-EQ"

        qty = int(sig["qty"])
        price = round(float(sig["buy_price"]), 2)
        ordertag = f"SWG_{sig['signal_date'].replace('-', '')}_{sym}"[:20]

        payload = {
            "variety": "NORMAL",
            "tradingsymbol": f"{sym}-EQ",
            "symboltoken": tok,
            "transactiontype": "BUY",
            "exchange": "NSE",
            "ordertype": "LIMIT",
            "producttype": "CNC",
            "duration": "DAY",
            "price": f"{price:.2f}",
            "squareoff": "0",
            "stoploss": "0",
            "quantity": str(qty),
            "ordertag": ordertag,
        }
        try:
            smart = self.auth_manager.smart_api
            res = smart.placeOrder(payload)
            order_id = str(res.get("data", {}).get("orderid", "")) if isinstance(res, dict) else str(res or "")
            if order_id:
                self.storage.save_order({
                    "order_id": order_id,
                    "ordertag": ordertag,
                    "signal_key": sig["signal_key"],
                    "symbol": sym,
                    "transaction_type": "BUY",
                    "product_type": "CNC",
                    "order_type": "LIMIT",
                    "qty": qty,
                    "price": price,
                    "status": "SUBMITTED",
                    "mode": "LIVE",
                })
                self.storage.upsert_position({
                    "symbol": sym,
                    "sector": sig.get("sector", "Equities"),
                    "qty": qty,
                    "entry_price": price,
                    "current_ltp": price,
                    "stop_loss": sig["stop_loss"],
                    "target_1": sig["target_1"],
                    "target_2": sig["target_2"],
                    "risk_amount": sig["risk_amount"],
                    "setup_type": sig.get("setup_type", ""),
                    "mode": "LIVE",
                    "status": "OPEN",
                    "order_id": order_id,
                })
                logger.info(f"[SWING_LIVE] CNC LIMIT BUY submitted: {sym}-EQ qty={qty} @ ₹{price:.2f} (order={order_id})")
                return True, order_id, "Submitted"
            return False, "", f"Empty order id returned by SmartAPI: {res}"
        except Exception as e:
            logger.error(f"[SWING_LIVE] Order placement error for {sym}: {e}")
            return False, "", str(e)

    async def run_scan(self, trigger_type: str = "SCHEDULED_EOD", max_symbols: Optional[int] = None) -> Dict[str, Any]:
        """Runs one complete swing scan cycle: screen -> risk-size -> AI review -> alert (or live CNC buy)."""
        if self.is_scanning:
            return {"status": "busy", "message": "Swing scan already running."}
        self.is_scanning = True
        t0 = time.time()
        scan_id = f"SWING_{int(t0 * 1000)}"
        today_str = ist_date_str()
        cfg = self.storage.get_settings()
        self.risk_mgr.update_settings(cfg)

        try:
            import asyncio
            scan_out = await asyncio.to_thread(
                self.screener.scan,
                int(cfg.get("max_signals_per_scan", 5)),
                float(cfg.get("min_composite_score", 55.0)),
                True,
                max_symbols,
            )
            regime = scan_out["market_regime"]
            nifty_info = scan_out["nifty_info"]
            open_pos = self.storage.get_open_positions()
            live_mode_on, live_block_reason = self.is_live_allowed()
            mode_label = "LIVE" if live_mode_on else "PAPER"

            alerts_sent = 0
            live_orders = 0
            saved_signals: List[Dict[str, Any]] = []

            for cand in scan_out["candidates"]:
                sym = cand["symbol"]
                signal_key = f"{today_str}_{sym}"

                ok_risk, sizing, risk_reasons = self.risk_mgr.size_and_validate(
                    symbol=sym,
                    sector=cand.get("sector", "Equities"),
                    buy_price=cand["buy_price"],
                    stop_loss=cand["stop_loss"],
                    target_1=cand["target_1"],
                    market_regime=regime,
                    earnings_risk=cand.get("earnings_risk", "UNKNOWN"),
                    open_positions=open_pos,
                    for_live_execution=live_mode_on,
                )

                ai_view = (
                    await self.ai_analyst.review_setup({**cand, **sizing})
                    if cfg.get("enable_ai", True)
                    else {"decision": "DISABLED", "conviction_score": None, "key_risks": [], "catalyst": "", "thesis": ""}
                )

                sig = {
                    **cand,
                    **sizing,
                    "signal_key": signal_key,
                    "scan_id": scan_id,
                    "signal_date": today_str,
                    "risk_warnings": list(sizing.get("warnings") or []) + list(risk_reasons),
                    "ai": ai_view,
                    "mode": mode_label,
                    "status": "ALERTED" if mode_label == "PAPER" else "PENDING_LIVE",
                    "telegram_sent": False,
                }

                is_new = self.storage.save_signal(sig)
                saved_signals.append(sig)

                # Execute ONLY if explicitly LIVE and all gates pass (AI AVOID blocks live buy!)
                order_placed = False
                order_id = ""
                if live_mode_on and ok_risk and ai_view.get("decision") != "AVOID" and int(sig.get("qty", 0)) >= 1:
                    order_placed, order_id, order_msg = self._place_live_cnc_order(sig)
                    if order_placed:
                        live_orders += 1
                        sig["status"] = "LIVE_ORDER_SUBMITTED"
                        self.storage.mark_signal_alerted(signal_key, status="LIVE_ORDER_SUBMITTED")
                        open_pos.append({"symbol": sym, "sector": sig.get("sector"), "risk_amount": sig["risk_amount"]})
                    else:
                        sig["risk_warnings"].append(f"Live order skipped: {order_msg}")
                elif not ok_risk and live_mode_on:
                    sig["status"] = "RISK_BLOCKED"
                    self.storage.mark_signal_alerted(signal_key, status="RISK_BLOCKED")

                # Dispatch Telegram alert once per (symbol, date) in PAPER or when LIVE order placed
                if cfg.get("send_telegram_alerts", True) and self.notifier and (is_new or order_placed):
                    msg = format_swing_telegram_alert(sig, is_live_placed=order_placed, order_id=order_id)
                    try:
                        self.notifier.send_message_async(msg)
                        self.storage.mark_signal_alerted(signal_key)
                        alerts_sent += 1
                    except Exception as te:
                        logger.warning(f"[SWING] Telegram alert error for {sym}: {te}")

            dur_ms = round((time.time() - t0) * 1000.0, 1)
            notes = f"Mode={mode_label}"
            if cfg.get("live_enabled") and not live_mode_on:
                notes += f" (Live blocked: {live_block_reason})"
            run_rec = {
                "scan_id": scan_id,
                "trigger_type": trigger_type,
                "market_regime": regime,
                "nifty_summary": nifty_info.get("summary", ""),
                "evaluated_count": scan_out["evaluated_count"],
                "passed_technical": scan_out["passed_technical"],
                "signals_count": len(saved_signals),
                "alerts_sent": alerts_sent,
                "live_orders_placed": live_orders,
                "duration_ms": dur_ms,
                "notes": notes,
            }
            self.storage.save_scan_run(run_rec)
            logger.info(
                f"[SWING] Scan {scan_id} complete ({trigger_type}, {mode_label}): "
                f"evaluated={run_rec['evaluated_count']}, tech_hits={run_rec['passed_technical']}, "
                f"signals={len(saved_signals)}, alerts={alerts_sent}, live_orders={live_orders} in {dur_ms:.0f}ms"
            )
            return {"status": "success", "scan": run_rec, "signals": saved_signals}
        finally:
            self.is_scanning = False
