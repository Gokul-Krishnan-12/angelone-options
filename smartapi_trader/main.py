import os
import sys
import yaml
import asyncio
import signal
import time
from datetime import datetime, time as dtime
import uvicorn
from typing import Dict, Any, List, Optional

from smartapi_trader.utils.logger import logger
from smartapi_trader.utils.auth import AngelAuthManager
from smartapi_trader.utils.telegram_notifier import TelegramNotifier, TelegramBotController
from smartapi_trader.core.event_bus import EventBus
from smartapi_trader.core.state_manager import StateManager
from smartapi_trader.core.events import EventType
from smartapi_trader.data.trade_storage import TradeStorage
from smartapi_trader.data.instrument_loader import InstrumentLoader
from smartapi_trader.data.candle_builder import CandleAggregator
from smartapi_trader.data.stream_client import SmartStreamClient
from smartapi_trader.strategy.sniper_ilsme import SniperILSMEStrategy
from smartapi_trader.risk.risk_manager import RiskManager
from smartapi_trader.execution.paper_engine import PaperExecutionEngine
from smartapi_trader.execution.live_smartapi import LiveSmartAPIExecutionEngine
from smartapi_trader.web.app import app, ctx

def load_yaml(file_path: str) -> Dict[str, Any]:
    if not os.path.exists(file_path):
        example_path = file_path.replace("settings.yaml", "settings.example.yaml")
        if os.path.exists(example_path):
            import shutil
            shutil.copy(example_path, file_path)
    with open(file_path, "r") as f:
        return yaml.safe_load(f)

class TradingOrchestrator:
    """
    Main engine orchestrator tying together data streams, candle assembly,
    strategy signals, risk filters, execution venues, and the web control plane.
    """
    def __init__(self, config_dir: str = "smartapi_trader/config"):
        self.settings_file = os.path.join(config_dir, "settings.yaml")
        self.symbols_file = os.path.join(config_dir, "symbols.yaml")
        self.settings = load_yaml(self.settings_file)
        self.symbols = load_yaml(self.symbols_file)
        
        self.event_bus = EventBus()
        self.mode = self.settings.get("execution", {}).get("execution_mode", "PAPER")

        # Persistent SQLite storage layer for positions, orders, trades, and daily ledger
        storage_db = self.settings.get("data", {}).get("storage_db_path", "data/trading_storage.db")
        self.trade_storage = TradeStorage(storage_db)
        
        initial_cap = self.settings.get("execution", {}).get("paper_initial_capital", 100000.0)
        max_trades = self.settings.get("risk", {}).get("max_trades_per_day", 2)
        self.state_mgr = StateManager(self.event_bus, execution_mode=self.mode, initial_capital=initial_cap, storage=self.trade_storage, max_trades_allowed=max_trades)
        
        # Telegram Notifier & 2-Way Remote Controller (same keys as angelone-swing)
        telegram_cfg = self.settings.get("telegram", {})
        self.notifier = TelegramNotifier(telegram_cfg)
        self.telegram_bot = TelegramBotController(self.notifier, self.state_mgr, self)
        self._eod_task = None

        # Data & Market components
        self.instrument_loader = InstrumentLoader(self.settings.get("data", {}).get("db_path", "data/instruments.db"))
        self.candle_aggregator = CandleAggregator(self.event_bus, timeframes=[3, 15])
        
        broker_cfg = self.settings.get("broker", {})
        self.auth_manager = AngelAuthManager(
            api_key=broker_cfg.get("api_key", ""),
            client_code=broker_cfg.get("client_code", ""),
            pin=broker_cfg.get("pin", ""),
            totp_secret=broker_cfg.get("totp_secret", "")
        )
        self.smart_api, self.jwt_token, self.feed_token = self.auth_manager.initialize_session()

        # Strategy & Risk
        self.strategy = SniperILSMEStrategy(
            event_bus=self.event_bus,
            state_manager=self.state_mgr,
            instrument_loader=self.instrument_loader,
            config=self.settings,
            symbols_config=self.symbols,
            auth_manager=self.auth_manager
        )
        # Stock Options Only mode: disable Index Options strategy execution
        self.strategy.is_active = False
        self.risk_manager = RiskManager(
            event_bus=self.event_bus,
            state_manager=self.state_mgr,
            config=self.settings,
            notifier=self.notifier
        )

        # Execution venues
        self.paper_engine = PaperExecutionEngine(
            event_bus=self.event_bus,
            state_manager=self.state_mgr,
            config=self.settings
        )
        
        self.live_engine = LiveSmartAPIExecutionEngine(
            event_bus=self.event_bus,
            state_manager=self.state_mgr,
            config=self.settings,
            smart_connect_instance=self.smart_api,
            jwt_token=self.jwt_token,
            api_key=broker_cfg.get("api_key", "")
        )

        # Wire execution venues into RiskManager for native exchange SL placement, modification & cancellation
        self.risk_manager.set_engines(self.live_engine, self.paper_engine)

        # Only simulate market feed if broker credentials are not configured or session failed
        is_sim = bool(self.auth_manager.is_simulated)
        self.stream_client = SmartStreamClient(
            event_bus=self.event_bus,
            auth_token=self.jwt_token,
            api_key=broker_cfg.get("api_key", ""),
            client_code=broker_cfg.get("client_code", ""),
            feed_token=self.feed_token,
            is_simulated=is_sim,
            auth_manager=self.auth_manager
        )

        # Connect pipeline event listeners
        self.event_bus.subscribe(EventType.TICK, self.candle_aggregator.on_tick)
        self.event_bus.subscribe(EventType.TICK, self.strategy.on_tick)
        self.event_bus.subscribe(EventType.BAR, self.strategy.on_bar)
        self.event_bus.subscribe(EventType.POSITION_UPDATE, self._on_position_update)

        # Inject context for Web UI
        ctx.event_bus = self.event_bus
        ctx.state_manager = self.state_mgr
        ctx.trade_storage = self.trade_storage
        ctx.strategy = self.strategy
        ctx.execution_engine = self.paper_engine if self.mode == "PAPER" else self.live_engine
        ctx.auth_manager = self.auth_manager
        ctx.orchestrator = self
        ctx.risk_manager = self.risk_manager
        ctx.notifier = self.notifier
        ctx.telegram_bot = self.telegram_bot

        # AI Stock Options Subsystem (Overnight Planner, Intraday Scanner, Live & Paper Agents)
        from smartapi_trader.ai.ai_service import AIService
        from smartapi_trader.stock_options.universe import StockUniverseManager
        from smartapi_trader.stock_options.market_data_service import StockMarketDataService
        from smartapi_trader.stock_options.storage import StockOptionsStorage
        from smartapi_trader.stock_options.validator import StockOptionsValidator
        from smartapi_trader.stock_options.planner import OvernightAIPlanner
        from smartapi_trader.stock_options.scanner import IntradayAIScanner
        from smartapi_trader.stock_options.live_agent import StockOptionsLiveAgent
        from smartapi_trader.stock_options.paper_agent import StockOptionsPaperAgent
        from smartapi_trader.stock_options.routes import so_ctx

        self.stock_storage = StockOptionsStorage()
        if self.notifier:
            self.notifier.stock_storage = self.stock_storage
        self.stock_universe = StockUniverseManager()
        self.stock_market_data = StockMarketDataService(self.stock_universe, self.smart_api)
        
        # Resilient AI configuration resolution (settings.yaml -> SQLite persistent storage -> env)
        ai_cfg = dict(self.settings.get("ai", {}))
        if self.stock_storage:
            if not ai_cfg.get("gemini_api_key"):
                ai_cfg["gemini_api_key"] = self.stock_storage.get_setting("gemini_api_key", "")
            if not ai_cfg.get("openai_api_key"):
                ai_cfg["openai_api_key"] = self.stock_storage.get_setting("openai_api_key", "")
            if not ai_cfg.get("provider"):
                ai_cfg["provider"] = self.stock_storage.get_setting("ai_provider", "GEMINI")
            if not ai_cfg.get("model"):
                ai_cfg["model"] = self.stock_storage.get_setting("ai_model", "gemini-2.5-flash")
        self.ai_service = AIService(ai_cfg)
        self.strategy.ai_service = self.ai_service
        self.stock_validator = StockOptionsValidator(self.stock_universe, storage=self.stock_storage, market_data=self.stock_market_data)
        self.overnight_planner = OvernightAIPlanner(self.ai_service, self.stock_market_data, self.stock_storage, self.notifier)
        self.intraday_scanner = IntradayAIScanner(self.ai_service, self.stock_market_data, self.stock_storage, default_interval_mins=5, notifier=self.notifier)
        self.stock_live_agent = StockOptionsLiveAgent(
            event_bus=self.event_bus,
            risk_manager=self.risk_manager,
            live_engine=self.live_engine,
            storage=self.stock_storage,
            validator=self.stock_validator,
            notifier=self.notifier,
            market_data=self.stock_market_data
        )
        self.stock_paper_agent = StockOptionsPaperAgent(
            storage=self.stock_storage,
            validator=self.stock_validator,
            initial_capital=float(initial_cap),
            notifier=self.notifier,
            market_data=self.stock_market_data,
            event_bus=self.event_bus
        )

        so_ctx.ai_service = self.ai_service
        so_ctx.market_data = self.stock_market_data
        so_ctx.storage = self.stock_storage
        so_ctx.planner = self.overnight_planner
        so_ctx.scanner = self.intraday_scanner
        so_ctx.live_agent = self.stock_live_agent
        so_ctx.paper_agent = self.stock_paper_agent
        so_ctx.universe_mgr = self.stock_universe
        so_ctx.notifier = self.notifier
        from smartapi_trader.stock_options.routes import bind_dispatch_callbacks
        bind_dispatch_callbacks()

        # Equity Delivery (CNC) Swing Trading Subsystem (separate DB, risk, scheduled post-market scan)
        from smartapi_trader.swing.storage import SwingStorage
        from smartapi_trader.swing.screener import SwingScreener
        from smartapi_trader.swing.ai_analyst import SwingAIAnalyst
        from smartapi_trader.swing.executor import SwingExecutor
        from smartapi_trader.swing.scheduler import SwingScheduler
        from smartapi_trader.swing.routes import swing_ctx

        self.swing_storage = SwingStorage()
        self.swing_screener = SwingScreener()
        self.swing_ai = SwingAIAnalyst(ai_service=self.ai_service)
        self.swing_executor = SwingExecutor(
            storage=self.swing_storage,
            screener=self.swing_screener,
            ai_analyst=self.swing_ai,
            notifier=self.notifier,
            auth_manager=self.auth_manager,
            stock_market_data=self.stock_market_data,
        )
        self.swing_scheduler = SwingScheduler(self.swing_executor)
        swing_ctx.storage = self.swing_storage
        swing_ctx.executor = self.swing_executor
        swing_ctx.scheduler = self.swing_scheduler

        # Causal RS-VCP-OI Index Options Shadow Bridge (PAPER shadow logging only; never submits orders)
        from smartapi_trader.strategy.rs_vcp_oi.index_runner import IndexRSVCPShadowBridge
        self.index_rs_vcp_bridge = IndexRSVCPShadowBridge(
            symbols_config=self.symbols,
            instrument_loader=self.instrument_loader,
            auth_manager=self.auth_manager,
            shadow_db_path=self.stock_storage.db_path,
            mode="INDEX_PAPER",
        )
        self.event_bus.subscribe(EventType.BAR, self.index_rs_vcp_bridge.on_bar)

    def _notify_regulatory_sync_if_any(self, idx_changes: Optional[Dict[str, Any]] = None, fo_changes: Optional[Dict[str, Any]] = None):
        """Dispatches an institutional Telegram alert if SEBI or NSE circular changes are detected."""
        has_idx = bool(idx_changes)
        lot_changes = fo_changes.get("lot_size_changes", {}) if fo_changes else {}
        added = fo_changes.get("added_stocks", []) if fo_changes else []
        removed = fo_changes.get("removed_stocks", []) if fo_changes else []

        if not (has_idx or lot_changes or added or removed):
            return

        lines = [
            "📋 <b>REGULATORY & F&O UNIVERSE SYNC</b>",
            "━━━━━━━━━━━━━━━━━━━━━━━"
        ]

        if has_idx:
            lines.append("🏛 <b>SEBI Index Lot Size Revisions:</b>")
            for k, v in idx_changes.items():
                lines.append(f"• <b>{k}:</b> {v.get('old')} ➔ <b>{v.get('new')}</b> (Expiry: {v.get('expiry')})")
            lines.append("")

        if lot_changes:
            lines.append(f"📦 <b>NSE Stock Option Lot Size Revisions ({len(lot_changes)} stocks):</b>")
            for sym, v in list(lot_changes.items())[:10]:
                lines.append(f"• <b>{sym}:</b> {v.get('old')} ➔ <b>{v.get('new')}</b>")
            if len(lot_changes) > 10:
                lines.append(f"<i>...and {len(lot_changes) - 10} more stocks.</i>")
            lines.append("")

        if added:
            lines.append(f"🆕 <b>Newly Added F&O Stocks ({len(added)} stocks):</b>")
            lines.append(f"• {', '.join(added[:15])}")
            if len(added) > 15:
                lines.append(f"<i>...and {len(added) - 15} more.</i>")
            lines.append("")

        if removed:
            lines.append(f"🚫 <b>Excluded F&O Stocks ({len(removed)} stocks):</b>")
            lines.append(f"• {', '.join(removed)}")
            lines.append("")

        lines.append("━━━━━━━━━━━━━━━━━━━━━━━")
        lines.append("<i>All scanners, validators, order execution engines, and symbols.yaml are synchronized.</i>")

        msg = "\n".join(lines)
        logger.info(f"[REGULATORY] Dispatching regulatory sync alert to Telegram:\n{msg}")
        if self.notifier:
            self.notifier.send_message_async(msg)


    async def _on_position_update(self, event: Any):
        """Dynamically registers WebSocket feed subscription for any opened options contract."""
        if getattr(event, 'is_open', False) and getattr(event, 'token', None):
            exch = getattr(event, 'exchange', '') or ("BFO" if "SENSEX" in getattr(event, 'symbol', '') else "NFO")
            token_str = str(event.token)
            symbol_str = str(event.symbol)
            self.stream_client.subscribe(token=token_str, symbol=symbol_str, exchange=exch, mode=2)
            logger.info(f"[ORCHESTRATOR] 🎯 Live tick subscription active for open position: {symbol_str} (Token: {token_str}, Exch: {exch})")

    async def _market_health_watchdog_loop(self):
        """
        Actively monitors stream connectivity, agent status, and server health during market hours (09:15 - 15:15 IST).
        Runs every 2 minutes to minimize CPU load and sends high-priority Telegram alerts if issues are detected.
        """
        last_alert_time = 0.0
        last_panic_alert_time = 0.0
        while True:
            try:
                await asyncio.sleep(120)  # Every 2 minutes
                from smartapi_trader.utils.tz import now_ist, is_market_hours
                from datetime import time as dt_time
                now = now_ist()
                
                # Check target EOD cutoff (default 15:15 IST) so alerts do not fire post-EOD report
                eod_time_str = self.settings.get("telegram", {}).get("eod_report_time", "15:15")
                try:
                    parts = eod_time_str.split(":")
                    eod_cutoff = dt_time(int(parts[0]), int(parts[1]) if len(parts) > 1 else 15)
                except Exception:
                    eod_cutoff = dt_time(15, 15)

                # Check if market is active (Mon-Fri 09:15 - EOD cutoff IST, excluding exchange holidays)
                is_mkt_hours = is_market_hours(now) and (now.time() < eod_cutoff)
                
                if is_mkt_hours:
                    issues = []
                    
                    # 1. Check WebSocket connection
                    is_ws_conn = getattr(self.stream_client, "is_connected", False)
                    last_tick = getattr(self.stream_client, "last_tick_time", 0.0)
                    time_since_tick = time.time() - last_tick if last_tick > 0 else 9999
                    
                    if not self.stream_client.is_simulated:
                        if not is_ws_conn:
                            issues.append("🔴 SmartWebSocket is DISCONNECTED from Angel One feed.")
                        elif time_since_tick > 120:
                            issues.append(f"⚠️ Live market ticks stalled (No ticks received for {int(time_since_tick)}s).")
                    
                    # 2. Check Agent Status
                    paper_st = getattr(self.state_mgr, "paper_agent_status", "PAUSED")
                    real_st = getattr(self.state_mgr, "real_agent_status", "PAUSED")
                    is_panic = getattr(self.state_mgr, "is_panic_active", False)
                    
                    # Anti-spam: Emergency panic is an intentional safety shutdown (e.g. daily drawdown circuit breaker).
                    # It is already alerted once by the RiskManager. Only remind the operator at most once per 60 minutes.
                    if is_panic:
                        now_ts = time.time()
                        if (now_ts - last_panic_alert_time) > 3600:
                            issues.append("🚨 System is in EMERGENCY PANIC / HALT state!")
                            last_panic_alert_time = now_ts
                    elif self.mode == "LIVE" and real_st != "RUNNING":
                        issues.append(f"⚠️ Mode is LIVE but Real Agent is {real_st} (not RUNNING).")
                    elif self.mode == "PAPER" and paper_st != "RUNNING":
                        issues.append(f"⚠️ Mode is PAPER but Paper Agent is {paper_st} (not RUNNING).")
                    
                    # If issues detected, alert via Telegram (throttled to once every 5 minutes)
                    if issues and (time.time() - last_alert_time > 300):
                        last_alert_time = time.time()
                        alert_body = "\n".join([f"• {iss}" for iss in issues])
                        alert_msg = (
                            f"🚨 <b>MARKET HOURS HEALTH WARNING</b>\n"
                            f"━━━━━━━━━━━━━━━━━━━━━━━\n"
                            f"⏰ <b>Time:</b> {now.strftime('%H:%M:%S')} IST\n"
                            f"⚠️ <b>Detected Issues:</b>\n{alert_body}\n\n"
                            f"<i>Use /status to diagnose, /resume to reset panic, or /start to resume execution.</i>\n"
                            f"━━━━━━━━━━━━━━━━━━━━━━━"
                        )
                        if self.notifier:
                            self.notifier.send_message_async(alert_msg)
                            logger.warning(f"[WATCHDOG] Market hours alert dispatched to Telegram: {issues}")
                            
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"[WATCHDOG] Error in watchdog loop: {e}")
                await asyncio.sleep(60)

    async def _eod_monitor_loop(self):
        """Monitors clock and dispatches daily EOD report to Telegram at 15:15 IST on active trading days."""
        last_sent_date = None
        last_holiday_alert_date = None
        while True:
            try:
                await asyncio.sleep(15)
                from smartapi_trader.utils.tz import (
                    now_ist, is_trading_day, is_market_holiday,
                    get_holiday_description, sync_nse_holidays
                )
                now = now_ist()
                now_str = now.strftime("%Y-%m-%d")

                # Continuously ensure daily rollover occurs cleanly across midnight
                if hasattr(self, "state_mgr") and self.state_mgr:
                    rolled = self.state_mgr.check_and_perform_daily_rollover()
                    if rolled:
                        if hasattr(self, "auth_manager") and self.auth_manager and not self.auth_manager.is_simulated:
                            logger.info("[ORCHESTRATOR] 🌅 Daily rollover: Refreshing Angel One authentication session...")
                            try:
                                self.auth_manager.initialize_session()
                                self.smart_api = self.auth_manager.smart_api
                                self.jwt_token = self.auth_manager.jwt_token
                                self.feed_token = self.auth_manager.feed_token
                                if hasattr(self, "stock_market_data") and self.stock_market_data:
                                    self.stock_market_data.smart_api = self.auth_manager.smart_api
                                if hasattr(self, "stream_client") and self.stream_client:
                                    self.stream_client.update_tokens(self.auth_manager.jwt_token, self.auth_manager.feed_token)
                                if hasattr(self, "live_engine") and self.live_engine:
                                    self.live_engine.update_jwt_token(self.auth_manager.jwt_token)
                            except Exception as reauth_err:
                                logger.error(f"[ORCHESTRATOR] Daily rollover reauth error: {reauth_err}")
                        if hasattr(self, "strategy") and self.strategy:
                            self.strategy.reset_daily_state()
                            logger.info("[ORCHESTRATOR] 🌅 Strategy daily state successfully reset with fresh levels for new session.")
                        if hasattr(self, "risk_manager") and self.risk_manager:
                            self.risk_manager.reset_daily_limits()
                            logger.info("[ORCHESTRATOR] 🌅 Risk manager daily limits successfully reset for new session.")

                        # Dynamic background holiday sync on daily rollover
                        try:
                            asyncio.create_task(asyncio.to_thread(sync_nse_holidays))
                        except Exception as sync_err:
                            logger.debug(f"[ORCHESTRATOR] Rollover holiday sync dispatch error: {sync_err}")

                        # Automated Regulatory & Universe Rollover Check (SEBI index lots + NSE quarterly review)
                        try:
                            idx_changes = self.instrument_loader.load_instruments(force_refresh=True)
                            fo_changes = self.stock_universe.sync_fo_universe()
                            if idx_changes:
                                self.symbols = load_yaml(self.symbols_file)
                                if hasattr(self, "strategy") and self.strategy:
                                    self.strategy.symbols_config = self.symbols
                            self._notify_regulatory_sync_if_any(idx_changes, fo_changes)
                        except Exception as reg_err:
                            logger.error(f"[ORCHESTRATOR] Rollover regulatory sync error: {reg_err}")

                # Weekday exchange holiday reminder at 09:00 IST (Mon-Fri only, excludes weekends)
                if now.weekday() < 5 and is_market_holiday(now):
                    if (now.hour == 9 and now.minute >= 0) or (9 < now.hour < 16):
                        if last_holiday_alert_date != now_str:
                            holiday_name = get_holiday_description(now) or "Exchange Trading Holiday"
                            logger.info(f"[HOLIDAY] Weekday holiday detected ({holiday_name} on {now_str}). Sending 09:00 AM Telegram reminder...")
                            if self.notifier:
                                self.notifier.notify_market_holiday(now, holiday_name)
                            last_holiday_alert_date = now_str
                    continue

                # Automated daily EOD reports only run on active trading days (Mon-Fri, non-holiday)
                if not is_trading_day(now):
                    continue
                
                # Check target EOD time (default 15:15 IST)
                eod_time_str = self.settings.get("telegram", {}).get("eod_report_time", "15:15")
                parts = eod_time_str.split(":")
                target_hour = int(parts[0])
                target_min = int(parts[1]) if len(parts) > 1 else 15
                
                if (now.hour == target_hour and now.minute >= target_min) or (now.hour > target_hour):
                    if last_sent_date != now_str:
                        logger.info(f"[EOD] Triggering automated Telegram EOD session report at {now.strftime('%H:%M:%S')} IST...")
                        if self.notifier:
                            self.notifier.notify_eod_summary(self.state_mgr, stock_storage=self.stock_storage)
                        last_sent_date = now_str
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"[EOD_MONITOR] Error in EOD loop: {e}")
                await asyncio.sleep(30)


    async def initialize(self):
        """Pre-flight setup: indexes scrip master and subscribes to index spot contracts."""
        logger.info("[ORCHESTRATOR] Initializing SmartAPI Index Options Engine...")
        self.event_bus.start()

        # Load & index scrip master and synchronize regulatory lot sizes
        logger.info("[ORCHESTRATOR] Loading scrip master index and verifying regulatory lot sizes...")
        idx_changes = self.instrument_loader.load_instruments()
        fo_changes = self.stock_universe.sync_fo_universe()
        if idx_changes:
            self.symbols = load_yaml(self.symbols_file)
            if hasattr(self, "strategy") and self.strategy:
                self.strategy.symbols_config = self.symbols
        self._notify_regulatory_sync_if_any(idx_changes, fo_changes)

        # Subscribe to spot indices and near-month NFO Futures (for real volume & delta footprint)
        for sym_name, sym_info in self.symbols.get("indices", {}).items():
            if sym_info.get("is_active"):
                token = str(sym_info.get("spot_token"))
                exch = sym_info.get("exchange", "NSE")
                self.stream_client.subscribe(token=token, symbol=sym_name, exchange=exch, mode=2)
                try:
                    fut_contract = self.stock_universe.resolve_near_month_future(sym_name, "FUTIDX")
                    if fut_contract and str(fut_contract.get("symboltoken", "")).isdigit():
                        f_tok = str(fut_contract["symboltoken"])
                        f_sym = fut_contract["tradingsymbol"]
                        f_exch = fut_contract.get("exchange", "NFO")
                        self.stream_client.subscribe(token=f_tok, symbol=f_sym, exchange=f_exch, mode=2)
                        if hasattr(self.strategy, "register_index_future_token"):
                            self.strategy.register_index_future_token(sym_name, f_tok)
                        if hasattr(self, "index_rs_vcp_bridge") and self.index_rs_vcp_bridge:
                            self.index_rs_vcp_bridge.register_future_token(sym_name, f_tok)
                        logger.info(f"[ORCHESTRATOR] 📊 Subscribed to Index Future {f_sym} ({f_tok}) for real volume footprint.")
                except Exception as fe:
                    logger.debug(f"[ORCHESTRATOR] Index Future subscription skipped for {sym_name}: {fe}")

        # Re-subscribe to any active open positions recovered from storage for SL/TP management
        for sym, pos in self.state_mgr.positions.items():
            if pos.is_open and pos.token:
                pos_exch = pos.exchange or ("BFO" if "SENSEX" in sym else "NFO")
                self.stream_client.subscribe(token=str(pos.token), symbol=sym, exchange=pos_exch, mode=2)
                logger.info(f"[ORCHESTRATOR] 🛡️ Subscribed to recovered position: {sym} (Token: {pos.token}, Exch: {pos_exch})")

        # Sync live spot quotes and RMS margin balance from Angel One if authenticated
        if self.auth_manager and not self.auth_manager.is_simulated:
            try:
                live_spots = self.auth_manager.fetch_spot_ltp()
                for k, v in live_spots.items():
                    # Preserve correctly resolved PDH/PDL from strategy / historical store
                    strat_state = getattr(self, "strategy", None)
                    strat_st = strat_state.state.get(k, {}) if strat_state else {}
                    true_pdh = strat_st.get("pdh", 0.0) or self.state_mgr.spot_levels.get(k, {}).get("pdh", 0.0)
                    true_pdl = strat_st.get("pdl", 0.0) or self.state_mgr.spot_levels.get(k, {}).get("pdl", 0.0)

                    # Ensure PDH >= PDL integrity
                    if true_pdh > 0 and true_pdl > 0 and true_pdh < true_pdl:
                        true_pdh, true_pdl = true_pdl, true_pdh

                    self.state_mgr.update_spot_telemetry(
                        underlying=k,
                        spot=v["spot"],
                        vwap=v.get("vwap", v["spot"]),
                        pdh=true_pdh,
                        pdl=true_pdl,
                        high=v.get("high", 0.0),
                        low=v.get("low", 0.0)
                    )
                    if strat_state and k in strat_state.state:
                        strat_state.state[k]["last_spot"] = v["spot"]
                        strat_state.state[k]["vwap"] = v.get("vwap", v["spot"])
                        if v.get("high", 0) > 0:
                            strat_state.state[k]["session_high"] = max(strat_state.state[k].get("session_high", 0.0), v["high"])
                        if v.get("low", 0) > 0:
                            cur_low = strat_state.state[k].get("session_low", 0.0)
                            strat_state.state[k]["session_low"] = min(cur_low, v["low"]) if cur_low > 0 else v["low"]
            except Exception as e:
                logger.error(f"[ORCHESTRATOR] Error querying spot LTP: {e}")

            try:
                rms_res = self.auth_manager.fetch_rms_balance()
                if rms_res.get("status") and "data" in rms_res:
                    min_cap = float(self.settings.get("risk", {}).get("min_capital_required", 50000.0))
                    self.state_mgr.update_broker_rms(rms_res["data"], min_capital=min_cap)
                    logger.info("[ORCHESTRATOR] ✅ Live Angel One RMS balance automatically synced on boot.")
            except Exception as e:
                logger.error(f"[ORCHESTRATOR] Error fetching initial RMS balance: {e}")

        # Start WebSocket or synthetic stream
        self.loop = asyncio.get_running_loop()
        await self.stream_client.start()

        # Start 2-way Telegram Bot, Automated EOD Report Scheduler, and Market Health Watchdog
        if self.settings.get("telegram", {}).get("enabled", True):
            if self.settings.get("telegram", {}).get("enable_bot_commands", True):
                self.telegram_bot.start()
            self._eod_task = asyncio.create_task(self._eod_monitor_loop())
            self._watchdog_task = asyncio.create_task(self._market_health_watchdog_loop())
            from smartapi_trader.utils.go_live_monitor import GoLiveReadinessMonitor
            self.go_live_monitor = GoLiveReadinessMonitor()
            self._readiness_task = asyncio.create_task(self.go_live_monitor.run_1600_ist_loop(self.notifier))
        # Start Stock Options Autonomous Monitor and Scanner
        self.stock_paper_agent.start()
        if hasattr(self, "swing_scheduler") and self.swing_scheduler:
            self.swing_scheduler.start()
        auto_start_scanner = self.settings.get("stock_options", {}).get("auto_start_scanner", True)
        persisted_scanner = self.stock_storage.get_setting("scanner_is_active", None)
        # Auto-start if enabled in settings or previously armed
        should_start = auto_start_scanner if persisted_scanner is None else (auto_start_scanner or persisted_scanner)
        if should_start:
            try:
                await self.intraday_scanner.start()
                logger.info("[ORCHESTRATOR] 🎯 Resumed autonomous intraday stock options scanner on boot.")
            except Exception as e:
                logger.warning(f"[ORCHESTRATOR] Could not auto-resume scanner: {e}")

        logger.info(f"[ORCHESTRATOR] System ready! Active Execution Mode: {self.mode}")

        # Dispatch background NSE holiday sync to ensure current and next year calendars are fresh
        try:
            from smartapi_trader.utils.tz import sync_nse_holidays
            asyncio.create_task(asyncio.to_thread(sync_nse_holidays))
        except Exception as e:
            logger.debug(f"[ORCHESTRATOR] Holiday background sync launch error: {e}")

    async def shutdown(self):
        """Gracefully halts all components once and exits promptly."""
        if getattr(self, "_shutdown_started", False):
            return
        self._shutdown_started = True
        logger.warning("[ORCHESTRATOR] Initiating graceful shutdown...")
        if hasattr(self, "stock_paper_agent") and self.stock_paper_agent:
            self.stock_paper_agent.stop()
        if hasattr(self, "swing_scheduler") and self.swing_scheduler:
            self.swing_scheduler.stop()
        if hasattr(self, "intraday_scanner") and self.intraday_scanner:
            try:
                # Gracefully cancel runtime loop without resetting persisted user configuration
                if self.intraday_scanner._task and not self.intraday_scanner._task.done():
                    self.intraday_scanner._task.cancel()
                self.intraday_scanner.is_active = False
            except Exception:
                pass
        if self._eod_task:
            self._eod_task.cancel()
        if hasattr(self, "_watchdog_task") and self._watchdog_task:
            self._watchdog_task.cancel()
        if hasattr(self, "telegram_bot") and self.telegram_bot:
            self.telegram_bot.stop()
        await self.stream_client.stop()
        await self.event_bus.stop()
        logger.info("[ORCHESTRATOR] Shutdown sequence complete.")

async def run_server():
    orchestrator = TradingOrchestrator()
    await orchestrator.initialize()

    host = orchestrator.settings.get("web", {}).get("host", "0.0.0.0")
    port = orchestrator.settings.get("web", {}).get("port", 5000)

    config = uvicorn.Config(app=app, host=host, port=port, log_level="warning")
    server = uvicorn.Server(config)

    def _request_shutdown():
        server.should_exit = True
        asyncio.create_task(orchestrator.shutdown())

    loop = asyncio.get_event_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, _request_shutdown)
        except NotImplementedError:
            pass

    logger.info(f"[WEB] Dashboard active at http://localhost:{port} (Binding: {host}:{port})")
    await server.serve()

def main():
    try:
        asyncio.run(run_server())
    except (KeyboardInterrupt, SystemExit):
        logger.info("[MAIN] Engine exited gracefully.")

if __name__ == "__main__":
    main()
