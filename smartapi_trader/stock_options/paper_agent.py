"""
Stock Options Paper Trading Agent & Isolated Simulation Engine.
Strictly isolated from live broker execution. Can NEVER place real orders.
Maintains independent virtual capital, simulated fills, slippage, and P&L ledger.
NOT blocked by live risk manager limits.
"""

import os
import sys
import time
import asyncio
from datetime import datetime, time as dt_time
from typing import Dict, Any, List, Optional
from smartapi_trader.stock_options.storage import StockOptionsStorage
from smartapi_trader.stock_options.validator import StockOptionsValidator, check_trigger_status
from smartapi_trader.stock_options.universe import NSE_FO_STOCKS
from smartapi_trader.utils.tz import is_market_hours, now_ist
from smartapi_trader.utils.charges import calculate_option_charges
from smartapi_trader.utils.logger import logger



class StockOptionsPaperEngine:
    """
    Dedicated simulation engine for Stock Options.
    Contains ZERO broker connectivity and ZERO ability to submit live orders.
    Enforces realistic fills with slippage, bid-ask spread penalty, and statutory tax modeling.
    """

    def __init__(self, initial_capital: float = 500000.0, slippage_pct: float = 0.35):
        self.initial_capital = initial_capital
        self.virtual_balance = initial_capital
        self.slippage_pct = slippage_pct
        self.brokerage_per_order = 20.0  # ₹20 per executed leg

    def simulate_order_fill(
        self,
        symbol: str,
        transaction_type: str,
        quantity: int,
        nominal_price: float,
        bid_price: float = 0.0,
        ask_price: float = 0.0,
        is_estimated: bool = False
    ) -> Dict[str, Any]:
        """Fills BUY at real best_ask and SELL at real best_bid (no synthetic 0.35% multiplier)."""
        if transaction_type == "BUY" and ask_price > 0:
            exec_price = round(ask_price, 2)
        elif transaction_type == "SELL" and bid_price > 0:
            exec_price = round(bid_price, 2)
        else:
            exec_price = round(max(0.05, nominal_price), 2)
            is_estimated = True
        total_trade_value = round(exec_price * quantity, 2)
        is_exit = (transaction_type.upper() == "SELL")
        chg = calculate_option_charges(
            entry_price=0.0 if is_exit else exec_price,
            exit_price=exec_price if is_exit else 0.0,
            quantity=quantity,
            exchange="NFO",
            num_orders=1,
            trade_date=now_ist().date(),
        )
        total_charges = chg["total_charges"]

        return {
            "symbol": symbol,
            "transaction_type": transaction_type,
            "quantity": quantity,
            "nominal_price": nominal_price,
            "executed_price": exec_price,
            "is_estimated": is_estimated,
            "trade_value": total_trade_value,
            "slippage_points": round(abs(exec_price - nominal_price), 2),
            "charges": total_charges,
            "timestamp": datetime.now().isoformat()
        }


class StockOptionsPaperAgent:
    """
    Simulated Stock Options Agent operating independently with its own
    virtual capital, custom risk parameters, and isolated simulation engine.
    """

    def __init__(
        self,
        storage: StockOptionsStorage,
        validator: Optional[StockOptionsValidator] = None,
        initial_capital: float = 500000.0,
        notifier: Optional[Any] = None,
        market_data: Optional[Any] = None,
        event_bus: Optional[Any] = None
    ):
        self.storage = storage
        self.market_data = market_data
        self.validator = validator or StockOptionsValidator(storage=self.storage, market_data=self.market_data)
        if self.validator.storage is None:
            self.validator.storage = self.storage
        if self.validator.market_data is None:
            self.validator.market_data = self.market_data
        self.simulation_engine = StockOptionsPaperEngine(initial_capital=initial_capital)
        self.notifier = notifier
        self.event_bus = event_bus

        self.status = "RUNNING"  # "RUNNING", "PAUSED", "STOPPED"
        self.auto_execute = True
        self._lock = asyncio.Lock()
        self._exec_lock = asyncio.Lock()
        self._monitor_task: Optional[asyncio.Task] = None

        # Load persisted settings or initialize defaults
        self.virtual_capital = float(self.storage.get_setting("paper_stock_opt_capital", initial_capital))
        self.slippage_pct = float(self.storage.get_setting("paper_stock_opt_slippage_pct", 0.35))
        self.risk_per_trade_pct = float(self.storage.get_setting("paper_stock_opt_risk_pct", 2.0))
        self.simulation_engine.virtual_balance = self.virtual_capital
        self.simulation_engine.slippage_pct = self.slippage_pct

        # Armed candidate queue waiting for entry price / trigger confirmation
        self.armed_candidates: Dict[str, Dict[str, Any]] = {}
        self._load_persisted_armed_candidates()

    def _load_persisted_armed_candidates(self):
        """Loads any resting armed triggers from persistent SQLite settings."""
        try:
            persisted = self.storage.get_setting("paper_armed_candidates")
            if isinstance(persisted, dict):
                self.armed_candidates = persisted
            elif isinstance(persisted, list):
                self.armed_candidates = {str(item.get("symbol")): item for item in persisted if item.get("symbol")}
        except Exception as e:
            logger.debug(f"[PAPER_AGENT] Could not load persisted armed candidates: {e}")

    def _persist_armed_candidates(self):
        """Persists resting armed triggers into storage."""
        try:
            if self.storage:
                self.storage.save_setting("paper_armed_candidates", self.armed_candidates)
        except Exception as e:
            logger.debug(f"[PAPER_AGENT] Could not persist armed candidates: {e}")

    def get_armed_candidates(self) -> List[Dict[str, Any]]:
        """Returns list of currently armed stock setups waiting for entry."""
        return list(self.armed_candidates.values())

    def cancel_armed_candidate(self, symbol: str) -> Dict[str, Any]:
        """Cancels an armed setup before it triggers."""
        sym = symbol.upper().strip()
        if sym in self.armed_candidates:
            item = self.armed_candidates.pop(sym)
            self._persist_armed_candidates()
            plan_id = item.get("plan_id", "")
            if self.storage and plan_id:
                try:
                    self.storage.update_plan_status(plan_id, "CANCELLED_BY_USER", sym)
                except Exception:
                    pass
            logger.info(f"[PAPER_AGENT] Armed setup for {sym} cancelled by user.")
            return {"status": "success", "message": f"Armed setup for {sym} cancelled."}
        return {"status": "not_found", "message": f"No armed setup found for {sym}."}

    def start(self):
        self.status = "RUNNING"
        self._ensure_monitor_task()
        logger.info("[PAPER_AGENT] Stock Options Paper Agent STARTED. Autonomous live bracket & PnL monitoring active.")

    def pause(self):
        self.status = "PAUSED"
        if self._monitor_task and not self._monitor_task.done():
            self._monitor_task.cancel()
            self._monitor_task = None
        logger.info("[PAPER_AGENT] Stock Options Paper Agent PAUSED.")

    def stop(self):
        self.status = "STOPPED"
        if self._monitor_task and not self._monitor_task.done():
            self._monitor_task.cancel()
            self._monitor_task = None
        logger.info("[PAPER_AGENT] Stock Options Paper Agent STOPPED.")

    def _ensure_monitor_task(self):
        """Ensures the background position monitor task is running."""
        if self.status == "RUNNING" and (self._monitor_task is None or self._monitor_task.done()):
            try:
                loop = asyncio.get_running_loop()
                self._monitor_task = loop.create_task(self._position_monitor_loop())
            except RuntimeError:
                pass

    async def _position_monitor_loop(self):
        """
        Autonomous Position Monitor:
        Runs in background every 3 seconds to poll live market prices, update
        unrealized P&L in real time, evaluate armed setups waiting for trigger,
        and automatically execute Stop-Loss, Target 1 take-profit, or 15:15 IST EOD square-offs.
        """
        logger.info("[PAPER_AGENT] 🚀 Autonomous real-time position & bracket monitor loop started.")
        while self.status == "RUNNING":
            try:
                await self._evaluate_armed_candidates()
                await self.update_open_positions_ltp()
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"[PAPER_AGENT] Error in position monitor loop: {e}")
            await asyncio.sleep(3.0)

    async def _evaluate_armed_candidates(self):
        """
        Monitors armed stock option setups every tick.
        When spot crosses the entry trigger, executes the simulated trade fill.
        If spot breaches invalidation level, drops the setup.
        """
        if not self.armed_candidates:
            return

        cur_ist = now_ist()
        is_testing = (os.environ.get("TESTING_MODE") == "1")
        is_past_cutoff = (not is_testing and is_market_hours(cur_ist) and cur_ist.time() >= dt_time(13, 45))

        # Strict 09:15 - 09:20 IST Opening Bell Stabilization Lock: Avoid opening gap noise & whip traps
        if not is_testing and is_market_hours(cur_ist) and dt_time(9, 15) <= cur_ist.time() < dt_time(9, 20):
            return

        symbols_to_remove = []
        for sym, item in list(self.armed_candidates.items()):
            candidate = item.get("candidate", {})
            plan_id = item.get("plan_id", "")

            # Strict 13:45 IST Cutoff during live market hours: expire un-triggered setups to prevent late-session theta burn
            if is_past_cutoff:
                logger.info(f"[PAPER_AGENT] ⏰ Armed candidate {sym} expired at 13:45 IST (Entry cutoff to prevent late-session theta decay).")
                symbols_to_remove.append(sym)
                if self.storage and plan_id:
                    try:
                        self.storage.update_plan_status(plan_id, "EXPIRED_ENTRY_CUTOFF", sym)
                    except Exception:
                        pass
                continue

            # Same-day Stop-Loss Cooldown Guard: Discard armed setup if stock was stopped out earlier today
            if self.storage:
                try:
                    stopped_symbols = self.storage.get_stopped_out_underlyings_today()
                    if sym in stopped_symbols:
                        logger.warning(f"[PAPER_AGENT] 🛑 Armed setup {sym} INVALIDATED: Daily Cooldown active (stopped out earlier today).")
                        symbols_to_remove.append(sym)
                        if plan_id:
                            self.storage.update_plan_status(plan_id, "DAILY_COOLDOWN_STOPPED_OUT", sym)
                        continue
                except Exception:
                    pass

            current_spot = 0.0
            if self.market_data:
                try:
                    if hasattr(self.market_data, "_get_active_stream_client"):
                        stream = self.market_data._get_active_stream_client()
                        stk_meta = NSE_FO_STOCKS.get(sym, {})
                        stk_tok = str(stk_meta.get("token_nse") or "").strip()
                        if stream and stk_tok and stk_tok not in stream.subscribed_tokens:
                            stream.subscribe(token=stk_tok, symbol=f"{sym}-EQ", exchange="NSE", mode=2)
                    current_spot = self.market_data.get_spot_ltp(sym)
                except Exception:
                    pass
            if current_spot <= 0:
                continue

            item["last_spot"] = current_spot
            item["last_checked_at"] = cur_ist.isoformat()

            is_trig, is_inval, trig_reason = check_trigger_status(candidate, current_spot)
            item["status_reason"] = trig_reason

            if is_inval:
                logger.warning(f"[PAPER_AGENT] 🛑 Armed setup {sym} INVALIDATED: {trig_reason}")
                symbols_to_remove.append(sym)
                if self.storage and plan_id:
                    try:
                        self.storage.update_plan_status(plan_id, "INVALIDATED", sym)
                    except Exception:
                        pass
                if self.notifier:
                    try:
                        self.notifier.send_message(f"⚠️ <b>Stock Option Setup Invalidated</b>\n{sym}: {trig_reason}")
                    except Exception:
                        pass
                continue

            if is_trig:
                logger.info(f"[PAPER_AGENT] 🎯 ENTRY TRIGGER CONFIRMED: {sym} -> {trig_reason}! Executing simulated fill...")
                symbols_to_remove.append(sym)
                try:
                    res = await self.execute_simulated_trade(candidate, plan_id=plan_id, force_immediate=True)
                    if res.get("status") != "success":
                        logger.warning(
                            f"[PAPER_AGENT] Triggered setup {sym} NOT filled ({res.get('status')}): "
                            f"{res.get('reason') or res.get('message') or 'No reason provided'}"
                        )
                    if self.storage and plan_id:
                        target_status = "AUTO_DISPATCHED_PAPER_FILLED" if res.get("status") == "success" else "EXECUTION_FAILED"
                        try:
                            self.storage.update_plan_status(plan_id, target_status, sym)
                        except Exception:
                            pass
                except Exception as ex:
                    logger.error(f"[PAPER_AGENT] Error executing triggered trade for {sym}: {ex}")
                continue

        if symbols_to_remove:
            for s in symbols_to_remove:
                self.armed_candidates.pop(s, None)
            self._persist_armed_candidates()

    def arm_candidate(
        self,
        candidate: Dict[str, Any],
        plan_id: str = "",
        current_spot: float = 0.0,
        reason: str = ""
    ) -> Dict[str, Any]:
        """
        Arms a conditional stock option trade setup to wait for entry price/trigger.
        Does NOT execute order immediately.
        """
        sym = candidate.get("symbol", "").upper().strip()
        contract = candidate.get("primary_contract", {})
        tech = candidate.get("technical", {})
        mgmt = candidate.get("trade_management", {})
        bias = candidate.get("bias", "BULLISH").upper()
        entry_trigger = float(tech.get("entry_trigger", 0.0))
        inval_level = float(tech.get("invalidation_level", 0.0))

        armed_item = {
            "symbol": sym,
            "plan_id": plan_id,
            "bias": bias,
            "candidate": candidate,
            "entry_trigger": entry_trigger,
            "invalidation_level": inval_level,
            "indicative_premium": float(contract.get("indicative_premium", 0.0)),
            "contract": contract.get("tradingsymbol", f"{sym} {contract.get('strike_price')} {contract.get('option_type')}"),
            "lot_size": int(contract.get("lot_size", 1)),
            "stop_loss": float(mgmt.get("stop_loss", 0.0)),
            "target_1": float(mgmt.get("target_1", 0.0)),
            "initial_spot": current_spot,
            "last_spot": current_spot,
            "status": "ARMED_WAITING_FOR_TRIGGER",
            "status_reason": reason or f"Waiting for spot ₹{entry_trigger}",
            "target_mode": "PAPER",
            "armed_at": datetime.now().isoformat(),
            "last_checked_at": datetime.now().isoformat()
        }

        self.armed_candidates[sym] = armed_item
        self._persist_armed_candidates()
        self._ensure_monitor_task()

        logger.info(
            f"[PAPER_AGENT] ⏳ ARMED CANDIDATE: {sym} ({armed_item['contract']}) | "
            f"Spot: ₹{current_spot:.2f} | Entry Trigger: ₹{entry_trigger:.2f} | "
            f"SL: ₹{armed_item['stop_loss']} | T1: ₹{armed_item['target_1']}"
        )

        if self.storage and plan_id:
            try:
                self.storage.update_plan_status(plan_id, "ARMED_WAITING_FOR_TRIGGER", sym)
            except Exception:
                pass

        if self.notifier:
            try:
                self.notifier.send_message(
                    f"⏳ <b>Stock Option Setup Armed</b>\n"
                    f"Underlying: <b>{sym}</b>\n"
                    f"Contract: <code>{armed_item['contract']}</code>\n"
                    f"Current Spot: ₹{current_spot:.2f}\n"
                    f"Entry Trigger: <b>₹{entry_trigger:.2f}</b>\n"
                    f"Mode: <b>PAPER (Simulation)</b>\n"
                    f"Waiting for breakout confirmation before placing simulated order."
                )
            except Exception:
                pass

        return {
            "status": "armed",
            "message": f"Setup for {sym} armed. Monitoring exchange spot (Current: ₹{current_spot:.2f}, Trigger: ₹{entry_trigger:.2f}).",
            "armed_item": armed_item
        }

    async def update_open_positions_ltp(self) -> List[Dict[str, Any]]:
        """
        Fetches live option prices from exchange for all open simulated positions,
        updates floating PnL, and autonomously triggers bracket exits (SL, TP, EOD).
        Returns the updated positions list.
        """
        positions = self.storage.get_positions(is_paper=True, open_only=True)
        if not positions:
            return []

        from datetime import time as dt_time
        from smartapi_trader.utils.tz import now_ist, is_trading_day, is_market_hours
        cur_ist = now_ist()
        is_testing = (os.environ.get("TESTING_MODE") == "1")
        if not is_testing and (not is_trading_day(cur_ist) or not is_market_hours(cur_ist)):
            return positions
        is_eod_time = (not is_testing and dt_time(15, 15) <= cur_ist.time() <= dt_time(15, 30))
        if not hasattr(self, "_stale_alerted_symbols"):
            self._stale_alerted_symbols = set()

        updated_list = []
        for pos in positions:
            sym = pos["symbol"]
            qty = int(pos.get("quantity") or 0)
            entry_p = float(pos.get("entry_price") or 0.0)
            sl = float(pos.get("stop_loss") or 0.0)
            t1 = float(pos.get("target_1") or 0.0)
            underlying = pos.get("underlying") or ""
            tok = pos.get("token") or pos.get("symboltoken") or pos.get("instrument_token") or ""
            opt_type = pos.get("option_type") or ("CE" if "CE" in sym else "PE")
            strike = float(pos.get("strike") or pos.get("strike_price") or 0.0)

            # 1. Fetch current live option LTP
            current_ltp = 0.0
            if self.market_data:
                try:
                    # Auto-subscribe open position contract to WebSocket stream
                    if tok and hasattr(self.market_data, "_get_active_stream_client"):
                        stream = self.market_data._get_active_stream_client()
                        if stream and str(tok).isdigit() and str(tok) not in stream.subscribed_tokens:
                            try:
                                stream.subscribe(token=str(tok), symbol=sym, exchange="NFO", mode=2)
                            except Exception:
                                pass

                    if hasattr(self.market_data, "get_option_quote"):
                        q = self.market_data.get_option_quote(
                            symbol=sym, underlying=underlying, token=tok, strike=strike, option_type=opt_type
                        )
                        if isinstance(q, dict) and q.get("timestamp") is not None:
                            age = max(0.0, time.time() - float(q["timestamp"]))
                            if age <= 15.0 and float(q.get("ltp", 0) or 0) > 0:
                                current_ltp = float(q["ltp"])
                                try:
                                    bar_min = cur_ist.strftime("%Y-%m-%d %H:%M")
                                    if hasattr(self.storage, "save_option_bar_1m"):
                                        self.storage.save_option_bar_1m(
                                            symbol=sym,
                                            bar_minute=bar_min,
                                            bid=float(q.get("best_bid", 0.0) or 0.0),
                                            ask=float(q.get("best_ask", 0.0) or 0.0),
                                            ltp=current_ltp,
                                            volume=int(q.get("volume", 0) or 0),
                                            oi=int(q.get("oi", q.get("open_interest", 0)) or 0),
                                            is_gap=False,
                                        )
                                except Exception as bar_err:
                                    logger.debug(f"[PAPER_AGENT] option_bars_1m save error for {sym}: {bar_err}")
                    else:
                        is_synthetic = not (tok and str(tok).isdigit())
                        current_ltp = self.market_data.get_option_ltp(
                            symbol=sym,
                            underlying=underlying,
                            token=tok,
                        strike=strike,
                        option_type=opt_type,
                        allow_modeled=is_synthetic
                    )
                except Exception as e:
                    logger.debug(f"[PAPER_AGENT] Failed to fetch LTP for {sym}: {e}")

            if current_ltp <= 0:
                if sym not in self._stale_alerted_symbols:
                    logger.warning(f"[PAPER_AGENT] Stale/missing quote for open position {sym}; keeping open and retrying.")
                    self._stale_alerted_symbols.add(sym)
                try:
                    if hasattr(self.storage, "save_option_bar_1m"):
                        self.storage.save_option_bar_1m(
                            symbol=sym, bar_minute=cur_ist.strftime("%Y-%m-%d %H:%M"),
                            bid=0.0, ask=0.0, ltp=0.0, volume=0, oi=0, is_gap=True,
                        )
                except Exception:
                    pass
                updated_list.append(pos)
                continue
            self._stale_alerted_symbols.discard(sym)

            # 2. Compute Floating Real-time PnL
            unrealized_pnl = round((current_ltp - entry_p) * qty, 2)
            unrealized_pnl_pct = round(((current_ltp - entry_p) / entry_p) * 100.0, 2) if entry_p > 0 else 0.0

            # 3. Persist updated live price and PnL
            self.storage.update_position_ltp(
                symbol=sym,
                is_paper=True,
                current_ltp=current_ltp,
                unrealized_pnl=unrealized_pnl
            )

            pos["current_ltp"] = current_ltp
            pos["unrealized_pnl"] = unrealized_pnl
            pos["unrealized_pnl_pct"] = unrealized_pnl_pct

            # 4. Autonomous Institutional Bracket Triggers
            # 4a. Institutional Breakeven Protection Shift (Risk Elimination at +1.2R, SL at +1.0% to cover slippage & charges)
            be_trigger_r = float(self.storage.get_setting("stock_options_be_trigger_r") or 1.2)
            be_threshold = entry_p + (entry_p - sl) * be_trigger_r if sl < entry_p else entry_p * 1.15
            if current_ltp >= be_threshold and sl < entry_p:
                new_sl = round(entry_p * 1.01, 2)
                pos["stop_loss"] = new_sl
                sl = new_sl
                self.storage.update_position_brackets(sym, is_paper=True, stop_loss=new_sl, target_1=t1)
                logger.info(f"[PAPER_AGENT] 🛡️ BREAKEVEN ENGAGED for {sym}: LTP ₹{current_ltp} >= Threshold ₹{be_threshold:.2f} (+{be_trigger_r:.1f}R). Stop-Loss raised to ₹{new_sl} (+1.0% cost-covered).")

            # 4b. Stop Loss (LTP <= Stop Loss for option buyers)
            if sl > 0 and current_ltp <= sl:
                # Dual-Factor Invalidation Guard:
                # If breakeven is active (sl >= entry_p), exit immediately to preserve locked capital.
                # If initial risk phase (sl < entry_p), verify whether spot has actually breached structural invalidation.
                inval_level = float(pos.get("invalidation_level", 0.0) or 0.0)
                hard_sl_floor = entry_p * 0.85  # Tightened 15% hard floor (was 22%) to prevent catastrophic collapse
                is_be_sl = (sl >= entry_p)

                spot_invalidated = True
                if not is_be_sl and inval_level > 0 and current_ltp > hard_sl_floor and self.market_data:
                    try:
                        if hasattr(self.market_data, "_get_active_stream_client"):
                            stream = self.market_data._get_active_stream_client()
                            stk_meta = NSE_FO_STOCKS.get(underlying, {})
                            stk_tok = str(stk_meta.get("token_nse") or "").strip()
                            if stream and stk_tok and stk_tok not in stream.subscribed_tokens:
                                try:
                                    stream.subscribe(token=stk_tok, symbol=f"{underlying}-EQ", exchange="NSE", mode=3)
                                except Exception:
                                    pass

                        spot_p = self.market_data.get_spot_ltp(underlying)
                        if asyncio.iscoroutine(spot_p):
                            spot_p = await spot_p
                        spot_p = float(spot_p or 0.0)
                        if spot_p > 0:
                            if opt_type == "CE" and spot_p >= inval_level:
                                spot_invalidated = False
                                logger.info(f"[PAPER_AGENT] 🛡️ Spot Invalidation Guard for {sym}: Option LTP ₹{current_ltp} touched SL ₹{sl}, but spot ₹{spot_p:.2f} is holding above invalidation level ₹{inval_level:.2f}. Shakeout defended.")
                            elif opt_type == "PE" and spot_p <= inval_level:
                                spot_invalidated = False
                                logger.info(f"[PAPER_AGENT] 🛡️ Spot Invalidation Guard for {sym}: Option LTP ₹{current_ltp} touched SL ₹{sl}, but spot ₹{spot_p:.2f} is holding below invalidation level ₹{inval_level:.2f}. Shakeout defended.")
                    except Exception as e:
                        logger.debug(f"[PAPER_AGENT] Spot check error: {e}")

                if spot_invalidated or current_ltp <= hard_sl_floor:
                    logger.warning(f"[PAPER_AGENT] 🛑 AUTO STOP-LOSS TRIGGERED: {sym} LTP ₹{current_ltp} <= SL ₹{sl}. Auto-liquidating virtual position.")
                    self.close_simulated_position(
                        symbol=sym,
                        exit_nominal_price=current_ltp,
                        reason=f"Auto Stop-Loss Hit (SL: ₹{sl}, Exit: ₹{current_ltp})"
                    )
                    continue

            # Multi-Tranche Exits: Partial Profit Booking at Target 1 (1:2.0 R:R)
            if t1 > 0 and current_ltp >= t1:
                lots = int(pos.get("lots") or 1)
                tranche = int(pos.get("tranche_stage") or 0)
                if lots >= 2 and tranche == 0:
                    # Book 50% lots at Target 1, shift SL to Breakeven, trail remaining to Target 2
                    close_lots = lots // 2
                    lot_size = int(pos.get("lot_size") or 1)
                    close_qty = close_lots * lot_size
                    entry_p = float(pos.get("entry_price") or current_ltp)
                    breakeven_sl = round(entry_p + 0.05, 2)
                    runner_target = float(pos.get("target_2") or 0.0)
                    if runner_target <= current_ltp:
                        unit_risk = max(0.5, entry_p - float(pos.get("stop_loss") or entry_p * 0.88))
                        runner_target = round(entry_p + (unit_risk * 3.0), 2)

                    logger.info(
                        f"[PAPER_AGENT] 🎯 PARTIAL TARGET 1 HIT: {sym} LTP ₹{current_ltp} >= Target ₹{t1}. "
                        f"Booking 50% ({close_lots} lot(s)), raising SL to Breakeven ₹{breakeven_sl}, trailing remainder to T2 ₹{runner_target}."
                    )
                    self.partially_close_simulated_position(
                        symbol=sym,
                        closed_qty=close_qty,
                        exit_nominal_price=current_ltp,
                        new_sl=breakeven_sl,
                        new_target=runner_target,
                        reason=f"Partial Target 1 Hit (T1: ₹{t1}, Booked {close_lots} lot(s))"
                    )
                    continue
                else:
                    reason_txt = f"Auto Target 2 Hit (T2: ₹{t1}, Exit: ₹{current_ltp})" if tranche >= 1 else f"Auto Target 1 Hit (T1: ₹{t1}, Exit: ₹{current_ltp})"
                    logger.info(f"[PAPER_AGENT] 🎯 AUTO TARGET TRIGGERED: {sym} LTP ₹{current_ltp} >= Target ₹{t1}. Auto-liquidating virtual position for profit.")
                    self.close_simulated_position(
                        symbol=sym,
                        exit_nominal_price=current_ltp,
                        reason=reason_txt
                    )
                    continue

            # 4c. Stagnation / Time-Decay Exit (45m holding without momentum displacement)
            # Fixed tz-aware IST subtraction (previously raised silent TypeError against naive strptime)
            entry_time_str = pos.get("entry_time") or pos.get("created_at") or ""
            holding_mins = 0.0
            if entry_time_str:
                try:
                    raw_et = str(entry_time_str).replace("T", " ")[:19]
                    et_naive = datetime.strptime(raw_et, "%Y-%m-%d %H:%M:%S")
                    et_aware = et_naive.replace(tzinfo=cur_ist.tzinfo)
                    holding_mins = max(0.0, (cur_ist - et_aware).total_seconds() / 60.0)
                except Exception:
                    pass

            max_stagnation_mins = float(self.storage.get_setting("stock_options_max_holding_mins") or 45.0)
            if holding_mins >= max_stagnation_mins and unrealized_pnl_pct <= 1.0:
                logger.info(
                    f"[PAPER_AGENT] ⏳ STAGNATION EXIT (Time-Decay Guard): {sym} held for {int(holding_mins)}m "
                    f"(PnL: {unrealized_pnl_pct:+.2f}%). Auto-liquidating virtual position to prevent theta decay."
                )
                self.close_simulated_position(
                    symbol=sym,
                    exit_nominal_price=current_ltp,
                    reason=f"Stagnation / Time-Decay Exit ({int(holding_mins)}m, PnL: {unrealized_pnl_pct:+.1f}%)"
                )
                continue

            # EOD Auto Square-off at 15:15 IST
            if is_eod_time:
                logger.info(f"[PAPER_AGENT] ⏰ AUTO EOD SQUARE-OFF (15:15 IST): Liquidating {sym} @ ₹{current_ltp}.")
                self.close_simulated_position(
                    symbol=sym,
                    exit_nominal_price=current_ltp,
                    reason="EOD Auto Square-off (15:15 IST)"
                )
                continue

            updated_list.append(pos)

        return updated_list


    def update_settings(
        self,
        virtual_capital: Optional[float] = None,
        slippage_pct: Optional[float] = None,
        risk_per_trade_pct: Optional[float] = None
    ):
        """Updates paper simulation parameters independently of live settings."""
        if virtual_capital is not None and virtual_capital > 0:
            self.virtual_capital = virtual_capital
            self.simulation_engine.virtual_balance = virtual_capital
            self.storage.save_setting("paper_stock_opt_capital", virtual_capital)

        if slippage_pct is not None and slippage_pct >= 0:
            self.slippage_pct = slippage_pct
            self.simulation_engine.slippage_pct = slippage_pct
            self.storage.save_setting("paper_stock_opt_slippage_pct", slippage_pct)

        if risk_per_trade_pct is not None and risk_per_trade_pct > 0:
            self.risk_per_trade_pct = risk_per_trade_pct
            self.storage.save_setting("paper_stock_opt_risk_pct", risk_per_trade_pct)

        logger.info(
            f"[PAPER_AGENT] Updated independent paper settings: Capital=₹{self.virtual_capital}, "
            f"Slippage={self.slippage_pct}%, RiskPerTrade={self.risk_per_trade_pct}%"
        )

    def reset_paper_ledger(self, reset_capital: Optional[float] = None):
        """Resets virtual paper capital and trade logs after confirmation."""
        new_cap = reset_capital if (reset_capital and reset_capital > 0) else 500000.0
        self.virtual_capital = new_cap
        self.simulation_engine.virtual_balance = new_cap
        self.storage.save_setting("paper_stock_opt_capital", new_cap)
        self.storage.reset_paper_history()
        logger.info(f"[PAPER_AGENT] Virtual paper ledger reset with ₹{new_cap:.2f} capital.")

    async def execute_simulated_trade(
        self,
        candidate: Dict[str, Any],
        plan_id: str = "",
        force_immediate: bool = False
    ) -> Dict[str, Any]:
        """
        Simulates execution with independent paper rules.
        NEVER contacts the broker or places real orders.
        If force_immediate is False and entry trigger has not been breached,
        arms the candidate in the pending watchlist to wait for entry price.
        """
        if self.status != "RUNNING":
            return {"status": "error", "message": f"Paper Agent is in {self.status} mode."}
        async with self._exec_lock:
            return await self._execute_simulated_trade_locked(candidate, plan_id=plan_id, force_immediate=force_immediate)

    async def _execute_simulated_trade_locked(
        self,
        candidate: Dict[str, Any],
        plan_id: str = "",
        force_immediate: bool = False
    ) -> Dict[str, Any]:

        async with self._lock:
            # 1. Validation (Independent of live market hours so paper testing can be simulated anytime)
            sym = candidate.get("symbol", "").upper()
            contract = candidate.get("primary_contract", {})
            indicative_prem = float(contract.get("indicative_premium", 10.0))
            tech = candidate.get("technical", {})

            # Query real live market spot price
            spot = 0.0
            if self.market_data:
                try:
                    spot = self.market_data.get_spot_ltp(sym)
                except Exception:
                    pass
            default_spot = NSE_FO_STOCKS.get(sym, {}).get("base_price", 1000.0)
            ref_p = float(tech.get("reference_price") or tech.get("entry_trigger") or 0.0)
            if (spot <= 0 or (spot == default_spot and ref_p > 0 and abs(ref_p - default_spot) / max(1.0, ref_p) > 0.01)):
                spot = ref_p or default_spot
            elif spot <= 0:
                spot = ref_p or default_spot

            # 2. Check conditional trigger confirmation unless force_immediate is True
            if not force_immediate:
                now_dt = now_ist()
                is_testing = (os.environ.get("TESTING_MODE") == "1")

                # 09:15 - 09:45 IST Opening Range & Institutional Footprint Stabilization Lock
                if not is_testing and is_market_hours(now_dt) and dt_time(9, 15) <= now_dt.time() < dt_time(9, 45):
                    logger.info(f"[PAPER_AGENT] ⏳ Setup for {sym} held in armed state: Opening footprint lock active (09:15-09:45 IST). Awaiting opening chop settlement.")
                    return self.arm_candidate(candidate, plan_id=plan_id, current_spot=spot, reason="Opening range footprint stabilization (09:15-09:45 IST)")

                # 13:45 IST Entry Cutoff Guard: Block late afternoon entries during live market hours
                if not is_testing and is_market_hours(now_dt) and now_dt.time() >= dt_time(13, 45):
                    logger.warning(f"[PAPER_AGENT] Rejected {sym}: Entry cutoff reached (13:45 IST). Intraday option buying is closed to prevent late-session theta decay.")
                    return {"status": "rejected", "reason": "Entry cutoff reached (13:45 IST). Intraday option buying is closed."}

                # Same-day Stop-Loss Cooldown Guard: Block re-entry if stock was stopped out earlier today
                if self.storage:
                    try:
                        stopped_symbols = self.storage.get_stopped_out_underlyings_today()
                        if sym in stopped_symbols:
                            logger.warning(f"[PAPER_AGENT] Rejected {sym}: Daily Cooldown active. Stock stopped out earlier today.")
                            return {"status": "rejected", "reason": f"Daily Cooldown Active: {sym} was stopped out earlier today. Same-day re-entry blocked."}
                    except Exception:
                        pass

                # Concurrent open positions cap (default 3)
                max_sim_positions = int(self.storage.get_setting("max_concurrent_paper_positions") or 3)
                current_open = self.storage.get_positions(is_paper=True, open_only=True)
                if len(current_open) >= max_sim_positions:
                    logger.warning(f"[PAPER_AGENT] Rejected {sym}: Maximum open paper positions limit reached ({len(current_open)}/{max_sim_positions}).")
                    return {"status": "rejected", "reason": f"Maximum open paper positions limit reached ({len(current_open)}/{max_sim_positions})."}

                # Prevent duplicate active positions in the same underlying
                if any(p.get("underlying") == sym for p in current_open):
                    logger.warning(f"[PAPER_AGENT] Rejected {sym}: Position in {sym} is already active.")
                    return {"status": "rejected", "reason": f"Position in {sym} is already active."}

                is_trig, is_inval, trig_reason = check_trigger_status(candidate, spot)
                if is_inval:
                    logger.warning(f"[PAPER_AGENT] Candidate {sym} rejected at submission: {trig_reason}")
                    return {"status": "rejected", "reason": trig_reason}

                if not is_trig:
                    # Stock has not reached entry trigger yet -> Arm it and wait for entry price!
                    return self.arm_candidate(candidate, plan_id=plan_id, current_spot=spot, reason=trig_reason)

            # 3. If triggered or force_immediate: remove from armed candidates if present
            self.armed_candidates.pop(sym, None)
            self._persist_armed_candidates()

            # Query real live market LTP, best_bid, best_ask, and exchange timestamp
            real_bid = 0.0
            real_ask = 0.0
            if self.market_data:
                try:
                    c_token = contract.get("instrument_token") or contract.get("symboltoken") or contract.get("token")
                    c_strike = float(contract.get("strike_price") or contract.get("strike") or 0.0)
                    c_symbol = contract.get("tradingsymbol") or contract.get("symbol", "")
                    c_opt_type = contract.get("option_type") or ("CE" if "CE" in c_symbol else "PE")
                    if hasattr(self.market_data, "get_option_quote"):
                        q = self.market_data.get_option_quote(symbol=c_symbol, underlying=sym, token=c_token, strike=c_strike, option_type=c_opt_type)
                        if isinstance(q, dict):
                            if float(q.get("ltp", 0) or 0) > 0:
                                indicative_prem = float(q["ltp"])
                            real_bid = float(q.get("best_bid", 0) or 0)
                            real_ask = float(q.get("best_ask", 0) or 0)
                            if q.get("token") and not contract.get("instrument_token"):
                                contract["instrument_token"] = str(q["token"])
                            if q.get("symbol") and (" " in str(contract.get("tradingsymbol", ""))):
                                contract["tradingsymbol"] = str(q["symbol"])
                            if q.get("timestamp") is not None:
                                candidate["quote_age_sec"] = max(0.0, time.time() - float(q["timestamp"]))
                    else:
                        live_opt_ltp = self.market_data.get_option_ltp(
                            symbol=c_symbol,
                            underlying=sym,
                            token=c_token,
                            strike=c_strike,
                            option_type=c_opt_type
                        )
                        if live_opt_ltp > 0:
                            indicative_prem = live_opt_ltp
                        stream = getattr(self.market_data, "_get_active_stream_client", lambda: None)()
                        tick = stream.latest_ticks.get(str(c_token)) if (stream and c_token) else None
                        if tick:
                            real_bid = float(getattr(tick, "best_bid", 0) or 0)
                            real_ask = float(getattr(tick, "best_ask", 0) or 0)
                            if getattr(tick, "tick_time", ""):
                                try:
                                    candidate["quote_age_sec"] = max(0.0, time.time() - float(tick.tick_time))
                                except Exception:
                                    pass
                except Exception as ex:
                    logger.debug(f"[PAPER_AGENT] Live option quote query failed for {sym}: {ex}")

            is_valid, reason, params = self.validator.validate_candidate_for_execution(
                candidate=candidate,
                current_spot=spot,
                current_option_ltp=indicative_prem,
                bid_price=real_bid,
                ask_price=real_ask,
                is_paper=True
            )

            if not is_valid:
                return {"status": "rejected", "reason": reason}

            # 1b. RS-VCP-OI deterministic shadow evaluation (logs every decision to SQLite; enforces only if toggled on)
            try:
                from smartapi_trader.strategy.rs_vcp_oi.shadow_runner import RSVCPShadowRunner
                if not hasattr(self, "_rs_vcp_runner"):
                    db_p = getattr(self.storage, "db_path", "data/stock_options.db")
                    self._rs_vcp_runner = RSVCPShadowRunner(db_path=db_p)
                enforce_rs = bool(self.storage.get_setting("enforce_rs_vcp_oi_paper", False)) if self.storage else False
                rs_ok, rs_reasons, _ = self._rs_vcp_runner.evaluate_and_log(
                    mode="PAPER",
                    candidate=candidate,
                    params=params,
                    bid_price=real_bid,
                    ask_price=real_ask,
                    plan_id=plan_id,
                    enforce=enforce_rs,
                    market_data=self.market_data,
                    enforce_session_window=(os.environ.get("TESTING_MODE") != "1"),
                )
                if enforce_rs and not rs_ok:
                    return {"status": "rejected", "reason": f"RS-VCP-OI Gate: {'; '.join(rs_reasons)}"}
            except Exception as rs_err:
                logger.debug(f"[PAPER_AGENT] RS-VCP-OI shadow eval error: {rs_err}")

            # 2. 0.5% Risk-Based Position Sizing (size on lower of stop_loss or -15% floor, incl. round-trip charges)
            from smartapi_trader.utils.charges import calculate_option_charges
            lot_sz = params["lot_size"]
            sizing_sl = min(float(params["stop_loss"]), round(float(params["entry_price"]) * 0.85, 2))
            est_rt_chg = calculate_option_charges(params["entry_price"], sizing_sl, lot_sz, exchange="NFO")["total_charges"]
            unit_risk_incl_chg = max(0.05, (params["entry_price"] - sizing_sl) + (est_rt_chg / max(1, lot_sz)))
            max_allowed_lots = self.validator.compute_position_lots(
                capital=self.simulation_engine.virtual_balance,
                risk_per_unit=unit_risk_incl_chg,
                lot_size=lot_sz,
                risk_pct=0.005
            )
            allowed_risk_rs = round(self.simulation_engine.virtual_balance * 0.005, 2)
            req_one_lot_risk = round(unit_risk_incl_chg * lot_sz, 2)
            if max_allowed_lots <= 0:
                logger.warning(f"[PAPER_AGENT] Sizing skip {sym}: 1-lot risk ₹{req_one_lot_risk:.2f} > 0.5% limit ₹{allowed_risk_rs:.2f}.")
                return {"status": "rejected", "reason": f"0.5% Risk Limit: 1 lot risk ₹{req_one_lot_risk:.2f} exceeds allowed ₹{allowed_risk_rs:.2f}."}

            configured_lots = int(self.storage.get_setting("stock_options_default_lots") or 1)
            requested_lots = int(candidate.get("lots") or configured_lots or 1)
            lots = min(requested_lots, max_allowed_lots)
            qty = lot_sz * lots

            fill_result = self.simulation_engine.simulate_order_fill(
                symbol=params["symbol"],
                transaction_type="BUY",
                quantity=qty,
                nominal_price=params["entry_price"],
                bid_price=real_bid,
                ask_price=real_ask
            )

            executed_entry = fill_result["executed_price"]
            # Recalculate SL, T1, T2 from actual fill price, preserving validator's risk% and R-multiples
            v_entry = max(0.05, float(params["entry_price"]))
            v_risk = max(0.05, v_entry - float(params["stop_loss"]))
            risk_pct = v_risk / v_entry
            rr1 = (float(params["target_1"]) - v_entry) / v_risk
            rr2 = (float(params["target_2"]) - v_entry) / v_risk

            planned_prem = float(contract.get("indicative_premium") or 0.0)
            if planned_prem > 0 and ((executed_entry - planned_prem) / planned_prem) > 0.20:
                return {"status": "rejected", "reason": f"Anti-Chasing Guard: Fill ₹{executed_entry:.2f} > +20% above planned ₹{planned_prem:.2f}."}

            unit_risk = round(max(0.05, executed_entry * risk_pct), 2)
            final_sl = round(executed_entry - unit_risk, 2)
            final_t1 = round(executed_entry + (unit_risk * rr1), 2)
            final_t2 = round(executed_entry + (unit_risk * rr2), 2)
            if not (0 < final_sl < executed_entry < final_t1 < final_t2):
                return {"status": "rejected", "reason": f"Invalid post-fill brackets: SL={final_sl}, Fill={executed_entry}, T1={final_t1}, T2={final_t2}."}

            params["stop_loss"] = final_sl
            params["target_1"] = final_t1
            params["target_2"] = final_t2
            params["initial_stop_loss"] = final_sl

            cost = fill_result["trade_value"] + fill_result["charges"]

            if cost > self.simulation_engine.virtual_balance:
                return {
                    "status": "rejected",
                    "reason": f"Insufficient virtual paper capital (Required: ₹{cost:.2f}, Available: ₹{self.simulation_engine.virtual_balance:.2f})."
                }

            # Deduct virtual capital
            self.simulation_engine.virtual_balance -= cost

            # 3. Record simulated order
            order_id = f"SIM_ORD_{int(time.time() * 1000)}"
            order_record = {
                "order_id": order_id,
                "plan_id": plan_id,
                "symbol": params["symbol"],
                "underlying": params["underlying"],
                "option_type": params["option_type"],
                "strike": params["strike"],
                "expiry": params["expiry"],
                "transaction_type": "BUY",
                "order_type": "LIMIT",
                "quantity": qty,
                "price": params["entry_price"],
                "trigger_price": 0.0,
                "status": "FILLED",
                "filled_qty": qty,
                "average_price": executed_entry,
                "is_paper": True,
                "execution_mode": "PAPER"
            }
            self.storage.save_order(order_record)

            # 4. Record simulated position with brackets anchored to actual executed fill
            exec_sl = params["stop_loss"] if params["stop_loss"] < executed_entry else round(executed_entry * 0.88, 2)
            exec_t1 = params["target_1"] if params["target_1"] > executed_entry else round(executed_entry + ((executed_entry - exec_sl) * 2.0), 2)
            exec_t2 = params.get("target_2") or round(executed_entry + ((executed_entry - exec_sl) * 3.0), 2)

            pos_record = {
                "symbol": params["symbol"],
                "underlying": params["underlying"],
                "token": params.get("token", ""),
                "option_type": params["option_type"],
                "strike": params["strike"],
                "expiry": params["expiry"],
                "quantity": qty,
                "lot_size": lot_sz,
                "lots": lots,
                "entry_price": executed_entry,
                "current_ltp": executed_entry,
                "stop_loss": exec_sl,
                "target_1": exec_t1,
                "target_2": exec_t2,
                "invalidation_level": float(candidate.get("technical", {}).get("invalidation_level", 0.0) or params.get("invalidation_level", 0.0)),
                "tranche_stage": 0,
                "is_open": True,
                "is_paper": True,
                "execution_mode": "PAPER",
                "entry_time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            }
            self.storage.save_position(pos_record)
            self._ensure_monitor_task()

            # Subscribe to real-time WebSocket ticks for position
            try:
                if hasattr(self.market_data, "_get_active_stream_client"):
                    stream = self.market_data._get_active_stream_client()
                    c_tok = str(params.get("token") or "").strip()
                    if stream and c_tok and c_tok.isdigit():
                        stream.subscribe(token=c_tok, symbol=params["symbol"], exchange="NFO", mode=2)
            except Exception as e:
                logger.debug(f"[PAPER_AGENT] Auto-subscribe for executed position failed: {e}")

            logger.info(
                f"[PAPER_AGENT] ✅ Virtual trade executed: {params['symbol']} Qty={qty} "
                f"Fill=₹{executed_entry} (Slippage: {fill_result['slippage_points']} pts)."
            )

            if self.notifier:
                try:
                    self.notifier.notify_trade_entry({
                        "symbol": params["symbol"],
                        "strategy_name": f"StockOpt_{candidate.get('setup_type', 'Momentum')}",
                        "lots": 1,
                        "quantity": qty,
                        "entry_price": executed_entry,
                        "slippage_points": fill_result.get("slippage_points", 0.0),
                        "stop_loss": params["stop_loss"],
                        "target_1": params["target_1"],
                        "mode": "PAPER"
                    })
                except Exception as e:
                    logger.warning(f"[PAPER_AGENT] Telegram notification error: {e}")

            return {
                "status": "success",
                "message": f"Simulated fill for {params['symbol']} @ ₹{executed_entry}",
                "order": order_record,
                "fill": fill_result,
                "remaining_virtual_capital": self.simulation_engine.virtual_balance
            }

    def _fetch_fresh_exit_bid(self, target: Dict[str, Any], fallback_price: float, reason: str) -> tuple[float, bool, bool]:
        """Returns (bid_price, is_estimated, should_retry)."""
        fresh_bid = 0.0
        if self.market_data and hasattr(self.market_data, "get_option_quote"):
            try:
                q = self.market_data.get_option_quote(
                    symbol=target.get("symbol", ""),
                    underlying=target.get("underlying", ""),
                    token=target.get("token", ""),
                    strike=float(target.get("strike") or 0.0),
                    option_type=target.get("option_type", "CE"),
                )
                if isinstance(q, dict) and q.get("timestamp") is not None:
                    age = max(0.0, time.time() - float(q["timestamp"]))
                    if age <= 15.0 and float(q.get("best_bid", 0) or 0) > 0:
                        fresh_bid = float(q["best_bid"])
            except Exception as ex:
                logger.warning(f"[PAPER_AGENT] Exit bid fetch failed for {target.get('symbol')}: {ex}")

        if fresh_bid > 0:
            return fresh_bid, False, False

        is_eod = ("EOD" in reason.upper() or "15:15" in reason)
        if not is_eod:
            logger.warning(f"[PAPER_AGENT] No fresh bid for {target.get('symbol')} ({reason}); keeping position open to retry.")
            return 0.0, False, True

        penalized = round(max(0.05, fallback_price * 0.99), 2)
        logger.warning(f"[PAPER_AGENT] EOD estimated exit for {target.get('symbol')} @ ₹{penalized} (conservative penalty).")
        return penalized, True, False

    def record_1m_bar_for_symbol(self, symbol: str, bar_minute: str, quote: Optional[Dict[str, Any]] = None):
        """Records 1m option bar (or logs gap without inventing prices), deduplicated by bar_minute."""
        if not quote or float(quote.get("ltp", 0) or 0) <= 0:
            self.storage.save_option_bar_1m(symbol=symbol, bar_minute=bar_minute, is_gap=True)
            return
        self.storage.save_option_bar_1m(
            symbol=symbol,
            bar_minute=bar_minute,
            bid=float(quote.get("best_bid", 0) or 0),
            ask=float(quote.get("best_ask", 0) or 0),
            ltp=float(quote.get("ltp", 0) or 0),
            volume=int(quote.get("volume", 0) or 0),
            oi=int(quote.get("oi", 0) or 0),
            is_gap=False,
        )

    def close_simulated_position(self, symbol: str, exit_nominal_price: float, reason: str = "Manual Exit"):
        """Simulates exit at real best_bid and records completed paper trade."""
        positions = self.storage.get_positions(is_paper=True, open_only=True)
        target = next((p for p in positions if p["symbol"] == symbol), None)
        if not target:
            return {"status": "error", "message": f"No open paper position found for {symbol}."}

        bid_p, is_est, should_retry = self._fetch_fresh_exit_bid(target, exit_nominal_price, reason)
        if should_retry:
            return {"status": "retry", "reason": "No fresh bid quote"}

        qty = target["quantity"]
        fill_result = self.simulation_engine.simulate_order_fill(
            symbol=symbol,
            transaction_type="SELL",
            quantity=qty,
            nominal_price=exit_nominal_price,
            bid_price=bid_p,
            is_estimated=is_est
        )

        exec_exit = fill_result["executed_price"]
        proceeds = fill_result["trade_value"] - fill_result["charges"]
        self.simulation_engine.virtual_balance += proceeds

        self.storage.close_position(
            symbol=symbol,
            is_paper=True,
            exit_price=exec_exit,
            exit_reason=reason,
            is_estimated=bool(fill_result.get("is_estimated", False))
        )

        entry_p = float(target.get("entry_price") or 0.0)
        gross_pnl = round((exec_exit - entry_p) * qty, 2)
        charges = float(fill_result.get("charges") or 20.0)
        net_pnl = round(gross_pnl - charges, 2)
        if self.notifier:
            try:
                self.notifier.notify_trade_exit({
                    "symbol": symbol,
                    "entry_price": entry_p,
                    "exit_price": exec_exit,
                    "quantity": qty,
                    "gross_pnl": gross_pnl,
                    "total_charges": charges,
                    "net_pnl": net_pnl,
                    "reason": reason,
                    "mode": "PAPER",
                    "strategy_name": "StockOptions_Paper"
                })
            except Exception as e:
                logger.warning(f"[PAPER_AGENT] Telegram exit alert error: {e}")

        logger.info(f"[PAPER_AGENT] Closed virtual position {symbol} @ ₹{exec_exit} ({reason}).")
        return {"status": "success", "exit_price": exec_exit, "proceeds": proceeds}

    def partially_close_simulated_position(
        self,
        symbol: str,
        closed_qty: int,
        exit_nominal_price: float,
        new_sl: float,
        new_target: float,
        reason: str = "Partial Target 1 Hit"
    ) -> Dict[str, Any]:
        """Executes a partial simulated exit (e.g. 50% lots), moves SL to Breakeven, and trails remainder to T2."""
        positions = self.storage.get_positions(is_paper=True, open_only=True)
        target = next((p for p in positions if p["symbol"] == symbol), None)
        if not target:
            return {"status": "error", "message": f"No open paper position found for {symbol}."}

        bid_p, is_est, should_retry = self._fetch_fresh_exit_bid(target, exit_nominal_price, reason)
        if should_retry:
            return {"status": "retry", "reason": "No fresh bid quote"}

        fill_result = self.simulation_engine.simulate_order_fill(
            symbol=symbol,
            transaction_type="SELL",
            quantity=closed_qty,
            nominal_price=exit_nominal_price,
            bid_price=bid_p,
            is_estimated=is_est
        )

        exec_exit = fill_result["executed_price"]
        proceeds = fill_result["trade_value"] - fill_result["charges"]
        self.simulation_engine.virtual_balance += proceeds

        res = self.storage.partially_close_position(
            symbol=symbol,
            is_paper=True,
            closed_qty=closed_qty,
            exit_price=exec_exit,
            new_sl=new_sl,
            new_target=new_target,
            exit_reason=reason
        )

        entry_p = float(target.get("entry_price") or 0.0)
        gross_pnl = round((exec_exit - entry_p) * closed_qty, 2)
        charges = float(fill_result.get("charges") or 20.0)
        net_pnl = round(gross_pnl - charges, 2)

        if self.notifier:
            try:
                self.notifier.send_message(
                    f"🎯 <b>PARTIAL TARGET 1 HIT (+1:2.0 R:R)</b>\n\n"
                    f"Symbol: <b>{symbol}</b>\n"
                    f"Booked 50%: <b>{closed_qty} Qty @ ₹{exec_exit:.2f}</b>\n"
                    f"Realized PnL: <b>+₹{net_pnl:,.2f}</b> (Charges: ₹{charges:.2f})\n\n"
                    f"🛡️ <b>Risk Lock:</b> Stop-Loss moved to Breakeven <b>₹{new_sl:.2f}</b> (Zero Risk)\n"
                    f"🚀 <b>Runner Mode:</b> Remaining {res.get('remaining_qty', 0)} Qty trailing to Target 2 <b>₹{new_target:.2f}</b>"
                )
            except Exception as e:
                logger.warning(f"[PAPER_AGENT] Telegram partial exit alert error: {e}")

        logger.info(f"[PAPER_AGENT] Partially closed virtual position {symbol}: {closed_qty} qty @ ₹{exec_exit} ({reason}).")
        return {"status": "success", "exit_price": exec_exit, "proceeds": proceeds, "pnl": net_pnl}
