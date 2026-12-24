import os
import json
import time
import secrets
import asyncio
from datetime import datetime
from typing import List, Dict, Any, Optional

from fastapi import FastAPI, WebSocket, WebSocketDisconnect, Request, HTTPException, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse, FileResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel

from smartapi_trader.core.event_bus import EventBus
from smartapi_trader.core.state_manager import StateManager
from smartapi_trader.core.events import EventType, BaseEvent
from smartapi_trader.utils.logger import logger, add_log_listener, remove_log_listener

# Paths
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
TEMPLATES_DIR = os.path.join(BASE_DIR, "templates")
STATIC_DIR = os.path.join(BASE_DIR, "static")
REACT_DIST = os.path.abspath(os.path.join(BASE_DIR, "../../frontend/dist"))
REACT_ASSETS = os.path.join(REACT_DIST, "assets")

app = FastAPI(title="Angel One SmartAPI Options Sniper Control Plane", version="2.0.0")

# Enable CORS for React Vite dev server
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
os.makedirs(REACT_ASSETS, exist_ok=True)
app.mount("/assets", StaticFiles(directory=REACT_ASSETS), name="react_assets")

templates = Jinja2Templates(directory=TEMPLATES_DIR)

# Mount AI Stock Options Subsystem Router
from smartapi_trader.stock_options.routes import router as stock_options_router, so_ctx
app.include_router(stock_options_router)

# Mount Equity Delivery (CNC) Swing Trading Subsystem Router
from smartapi_trader.swing.routes import router as swing_router, swing_ctx
app.include_router(swing_router)


# Global references injected on startup
class WebContext:
    event_bus: Optional[EventBus] = None
    state_manager: Optional[StateManager] = None
    strategy: Optional[Any] = None
    execution_engine: Optional[Any] = None
    auth_manager: Optional[Any] = None
    orchestrator: Optional[Any] = None
    risk_manager: Optional[Any] = None
    notifier: Optional[Any] = None
    telegram_bot: Optional[Any] = None
    institutional_runner: Optional[Any] = None

ctx = WebContext()

# Active WebSocket connections
class ConnectionManager:
    def __init__(self):
        self.active_connections: List[WebSocket] = []

    async def connect(self, websocket: WebSocket):
        await websocket.accept()
        self.active_connections.append(websocket)

    def disconnect(self, websocket: WebSocket):
        if websocket in self.active_connections:
            self.active_connections.remove(websocket)

    async def broadcast(self, message: Dict[str, Any]):
        for connection in list(self.active_connections):
            try:
                await connection.send_json(message)
            except Exception:
                self.disconnect(connection)

ws_manager = ConnectionManager()

# Forward logs to WebSocket clients
def _on_log_entry(record: Dict[str, Any]):
    try:
        loop = asyncio.get_running_loop()
        if loop.is_running() and ws_manager.active_connections:
            loop.create_task(ws_manager.broadcast({
                "type": "LOG_ENTRY",
                "data": record
            }))
    except RuntimeError:
        pass

add_log_listener(_on_log_entry)

@app.on_event("startup")
async def startup_event():
    logger.info("[WEB] FastAPI Control Plane initialized.")

    # Forward event bus events to connected UI clients
    async def _forward_bus_events(event: BaseEvent):
        try:
            await ws_manager.broadcast({
                "type": event.event_type.value,
                "data": event.to_dict()
            })
        except Exception:
            pass

    if ctx.event_bus:
        ctx.event_bus.subscribe("*", _forward_bus_events)

@app.get("/institutional", response_class=HTMLResponse)
async def serve_institutional_ui(request: Request):
    """Renders the Groww-style Institutional Intelligence UI."""
    snapshot = ctx.state_manager.get_snapshot() if ctx.state_manager else {}
    return templates.TemplateResponse(request=request, name="index.html", context={"snapshot": snapshot})

@app.get("/", response_class=HTMLResponse)
async def serve_dashboard(request: Request):
    """Renders the React trading control plane (or fallback template)."""
    react_index = os.path.join(REACT_DIST, "index.html")
    if os.path.exists(react_index):
        return FileResponse(react_index)
    snapshot = ctx.state_manager.get_snapshot() if ctx.state_manager else {}
    return templates.TemplateResponse(request=request, name="index.html", context={"snapshot": snapshot})

# ==========================================
# 2FA TELEGRAM AUTHENTICATION & SESSIONS
# ==========================================
AUTH_TOKEN_COOKIE = "sniper_session_token"
valid_sessions: Dict[str, float] = {}  # token -> expires_at
otp_store: Dict[str, Any] = {
    "code": None,
    "expires_at": 0.0,
    "last_sent_at": 0.0,
    "attempts": 0,
}

def verify_authenticated_request(request: Request) -> bool:
    auth_header = request.headers.get("Authorization", "")
    token = None
    if auth_header.startswith("Bearer "):
        token = auth_header[7:].strip()
    if not token:
        token = request.cookies.get(AUTH_TOKEN_COOKIE)
    if not token:
        return False
    exp = valid_sessions.get(token)
    if not exp or time.time() > exp:
        valid_sessions.pop(token, None)
        return False
    return True

@app.middleware("http")
async def auth_middleware(request: Request, call_next):
    path = request.url.path
    # Allow non-API routes (frontend SPA, static assets, templates) and auth routes
    if not path.startswith("/api/") or path.startswith("/api/auth/"):
        return await call_next(request)
    
    if not verify_authenticated_request(request):
        return JSONResponse(
            status_code=401,
            content={"detail": "Authentication required. Please verify via Telegram OTP."}
        )
    return await call_next(request)

class VerifyOTPRequest(BaseModel):
    otp: str

@app.get("/api/auth/status")
async def auth_status(request: Request):
    """Checks whether the current user is authenticated."""
    is_auth = verify_authenticated_request(request)
    return {"authenticated": is_auth}

@app.post("/api/auth/send_otp")
async def send_login_otp(request: Request):
    """Generates a secure 6-digit OTP and delivers it via Telegram."""
    now = time.time()
    # Rate limit: 25 seconds cooldown between resends
    if now - otp_store.get("last_sent_at", 0) < 25:
        remaining = int(25 - (now - otp_store.get("last_sent_at", 0)))
        raise HTTPException(
            status_code=429,
            detail=f"Please wait {remaining} seconds before requesting a new code."
        )

    code = f"{secrets.randbelow(900000) + 100000}"
    otp_store["code"] = code
    otp_store["expires_at"] = now + 300  # 5 minutes
    otp_store["last_sent_at"] = now
    otp_store["attempts"] = 0

    client_ip = (request.headers.get("x-forwarded-for") or (request.client.host if request.client else "unknown")).split(",")[0].strip()
    time_str = datetime.now().strftime("%I:%M:%S %p")

    msg = (
        f"🔐 <b>Angel One Sniper Web Access</b>\n\n"
        f"Your One-Time Passcode (OTP):\n"
        f"👉 <code>{code}</code> 👈\n\n"
        f"⏱ Valid for: <b>5 minutes</b>\n"
        f"🌐 IP: <code>{client_ip}</code>\n"
        f"⏰ Time: <code>{time_str}</code>\n\n"
        f"<i>Enter this code in your browser to access the control plane.</i>"
    )

    notifier = ctx.notifier
    if not notifier:
        cfg_path = os.path.join(BASE_DIR, "../config/settings.yaml")
        if os.path.exists(cfg_path):
            import yaml
            with open(cfg_path, "r") as f:
                cfg = yaml.safe_load(f)
                from smartapi_trader.utils.telegram_notifier import TelegramNotifier
                notifier = TelegramNotifier(cfg.get("telegram", {}))

    if not notifier or not notifier.bot_token or not notifier.chat_id:
        raise HTTPException(
            status_code=500,
            detail="Telegram notifier is not configured. Please check telegram.bot_token and chat_id in settings.yaml."
        )

    ok, err = notifier.send_message_sync(msg)
    if not ok:
        logger.error(f"[AUTH] Failed to send Telegram OTP: {err}")
        raise HTTPException(
            status_code=500,
            detail=f"Failed to deliver code to Telegram: {err}"
        )

    cid = notifier.chat_id
    masked_cid = f"...{cid[-4:]}" if len(cid) > 4 else cid
    return {
        "status": "success",
        "message": f"Passcode sent to Telegram (Chat ID ending in {masked_cid})",
        "expires_in": 300,
        "cooldown": 25,
    }

@app.post("/api/auth/verify_otp")
async def verify_login_otp(req: VerifyOTPRequest, request: Request):
    """Validates the 6-digit OTP and issues a persistent session token."""
    now = time.time()
    if not otp_store.get("code") or now > otp_store.get("expires_at", 0):
        raise HTTPException(
            status_code=400,
            detail="Verification code has expired or was not requested. Please click 'Send Code' again."
        )

    if otp_store.get("attempts", 0) >= 5:
        otp_store["code"] = None
        raise HTTPException(
            status_code=400,
            detail="Too many incorrect attempts. Passcode invalidated. Please request a new code."
        )

    user_code = req.otp.strip()
    if user_code != otp_store.get("code"):
        otp_store["attempts"] = otp_store.get("attempts", 0) + 1
        rem = 5 - otp_store["attempts"]
        raise HTTPException(
            status_code=400,
            detail=f"Incorrect verification code. {rem} attempt(s) remaining."
        )

    # Valid! Issue session token
    token = secrets.token_urlsafe(32)
    valid_sessions[token] = now + (86400 * 30)  # 30 days validity
    otp_store["code"] = None  # Consume OTP

    client_ip = (request.headers.get("x-forwarded-for") or (request.client.host if request.client else "unknown")).split(",")[0].strip()
    logger.info(f"[AUTH] Successful operator login from IP {client_ip}.")

    response = JSONResponse(content={
        "status": "success",
        "message": "Authentication successful",
        "token": token
    })
    response.set_cookie(
        key=AUTH_TOKEN_COOKIE,
        value=token,
        max_age=86400 * 30,
        httponly=True,
        samesite="lax",
        path="/"
    )
    return response

@app.post("/api/auth/logout")
async def logout(request: Request):
    """Terminates session and clears credentials."""
    auth_header = request.headers.get("Authorization", "")
    token = None
    if auth_header.startswith("Bearer "):
        token = auth_header[7:].strip()
    if not token:
        token = request.cookies.get(AUTH_TOKEN_COOKIE)
    if token:
        valid_sessions.pop(token, None)

    response = JSONResponse(content={"status": "success", "message": "Logged out successfully"})
    response.delete_cookie(key=AUTH_TOKEN_COOKIE, path="/")
    return response

@app.get("/api/state")
async def get_state():
    """Returns current system snapshot."""
    if not ctx.state_manager:
        raise HTTPException(status_code=503, detail="State manager not initialized")
    return ctx.state_manager.get_snapshot()

class ModeRequest(BaseModel):
    mode: str # "PAPER" or "LIVE"

@app.post("/api/mode")
async def toggle_mode(req: ModeRequest):
    """Switches execution mode between PAPER and LIVE with safety validation."""
    if not ctx.state_manager:
        raise HTTPException(status_code=503, detail="State manager not initialized")
    if req.mode not in ["PAPER", "LIVE"]:
        raise HTTPException(status_code=400, detail="Invalid mode. Must be 'PAPER' or 'LIVE'")
    
    min_cap = 50000.0
    if ctx.orchestrator and hasattr(ctx.orchestrator, "settings"):
        min_cap = float(ctx.orchestrator.settings.get("risk", {}).get("min_capital_required", 50000.0))

    if req.mode == "LIVE":
        if not ctx.auth_manager or not ctx.auth_manager.is_configured() or ctx.auth_manager.is_simulated:
            raise HTTPException(
                status_code=400,
                detail="Cannot switch to LIVE: Angel One SmartAPI credentials are not configured or invalid."
            )
        rms_res = ctx.auth_manager.fetch_rms_balance()
        if rms_res.get("status") and "data" in rms_res:
            ctx.state_manager.update_broker_rms(rms_res["data"])
        else:
            err = rms_res.get("message", "Unknown error")
            raise HTTPException(
                status_code=400,
                detail=f"Cannot switch to LIVE: Failed to verify RMS balance with Angel One ({err})."
            )

    success, msg = ctx.state_manager.set_execution_mode(req.mode, min_capital=min_cap)
    if not success:
        raise HTTPException(status_code=400, detail=msg)

    logger.warning(f"[OPERATOR] Execution mode toggled to {req.mode} via UI control plane.")
    await ws_manager.broadcast({
        "type": "MODE_CHANGED",
        "mode": req.mode
    })
    return {"status": "success", "mode": req.mode}

@app.post("/api/panic")
async def trigger_panic():
    """Global Emergency Panic Switch: cancels all orders, liquidates all positions, halts runner."""
    if not ctx.state_manager:
        raise HTTPException(status_code=503, detail="State manager not initialized")
    
    ctx.state_manager.trigger_panic()
    # Trigger position liquidation
    for pos in list(ctx.state_manager.positions.values()):
        if pos.is_open:
            # Cancel resting exchange stop-loss order first
            if getattr(pos, "sl_order_id", "") and ctx.execution_engine:
                try:
                    await ctx.execution_engine.cancel_order(pos.sl_order_id, variety="STOPLOSS")
                except Exception as e:
                    logger.error(f"[PANIC] Error cancelling resting SL {pos.sl_order_id}: {e}")
                pos.sl_order_id = ""

            # Emit full exit order
            from smartapi_trader.core.events import OrderEvent
            exit_order = OrderEvent(
                order_id=f"PANIC_EXIT_{pos.symbol}",
                symbol=pos.symbol,
                token=pos.token,
                transaction_type="SELL",
                order_type="MARKET",
                quantity=pos.quantity,
                price=pos.current_ltp,
                status="PENDING"
            )
            await ctx.event_bus.publish(exit_order)
            pos.is_open = False
            ctx.state_manager.record_completed_trade(
                pnl=pos.unrealized_pnl,
                entry_price=pos.entry_price,
                exit_price=pos.current_ltp,
                quantity=pos.quantity,
                symbol=pos.symbol,
                is_paper=(ctx.state_manager.execution_mode == "PAPER"),
                strike_price=getattr(pos, 'strike_price', 0.0),
                option_type=getattr(pos, 'option_type', ''),
                exit_reason="Emergency Panic Liquidation"
            )

    # Liquidate stock options positions & pause live agent as part of common kill switch
    try:
        from smartapi_trader.stock_options.routes import so_ctx
        if so_ctx.live_agent:
            await so_ctx.live_agent.emergency_kill_switch()
            logger.critical("[PANIC] Stock options live positions liquidated via unified emergency kill switch.")
        if so_ctx.paper_agent:
            so_ctx.paper_agent.pause()
    except Exception as e:
        logger.error(f"[PANIC] Error liquidating stock options in common panic: {e}")

    logger.critical("[OPERATOR] GLOBAL PANIC SWITCH ACTIVATED! Liquidating all positions.")
    await ws_manager.broadcast({
        "type": "PANIC_TRIGGERED",
        "message": "Emergency liquidation and engine halt executed across Index & Stock Options."
    })
    return {"status": "panic_activated"}

@app.post("/api/reset_panic")
async def reset_panic():
    """Resets panic state and re-arms strategy scanner."""
    if not ctx.state_manager:
        raise HTTPException(status_code=503, detail="State manager not initialized")
    ctx.state_manager.reset_panic()
    if ctx.risk_manager:
        ctx.risk_manager.reset_daily_limits()
    elif ctx.orchestrator and hasattr(ctx.orchestrator, "risk_manager") and ctx.orchestrator.risk_manager:
        ctx.orchestrator.risk_manager.reset_daily_limits()
    await ws_manager.broadcast({
        "type": "PANIC_CLEARED",
        "message": "System operational. Scanner re-armed."
    })
    return {"status": "panic_cleared"}

@app.post("/api/exit_position/{symbol}")
async def exit_single_position(symbol: str):
    """Surgical manual override to close a specific open position."""
    if not ctx.state_manager:
        raise HTTPException(status_code=503, detail="State manager not initialized")
    pos = ctx.state_manager.positions.get(symbol)
    if not pos or not pos.is_open:
        raise HTTPException(status_code=404, detail=f"No open position found for {symbol}")

    # Cancel resting exchange stop-loss order if active
    if getattr(pos, "sl_order_id", "") and ctx.execution_engine:
        try:
            await ctx.execution_engine.cancel_order(pos.sl_order_id, variety="STOPLOSS")
            logger.info(f"[OPERATOR] 🛡️ Cancelled resting Exchange Stop-Loss: {pos.sl_order_id}")
        except Exception as e:
            logger.error(f"[OPERATOR] Error cancelling resting SL {pos.sl_order_id}: {e}")
        pos.sl_order_id = ""

    from smartapi_trader.core.events import OrderEvent
    exit_order = OrderEvent(
        order_id=f"MANUAL_EXIT_{pos.symbol}",
        symbol=pos.symbol,
        token=pos.token,
        transaction_type="SELL",
        order_type="MARKET",
        quantity=pos.quantity,
        price=pos.current_ltp,
        status="PENDING"
    )
    await ctx.event_bus.publish(exit_order)
    pos.is_open = False
    ctx.state_manager.record_completed_trade(
        pnl=pos.unrealized_pnl,
        entry_price=pos.entry_price,
        exit_price=pos.current_ltp,
        quantity=pos.quantity,
        symbol=pos.symbol,
        is_paper=(ctx.state_manager.execution_mode == "PAPER"),
        strike_price=getattr(pos, 'strike_price', 0.0),
        option_type=getattr(pos, 'option_type', ''),
        exit_reason="Manual Surgical Exit"
    )
    logger.info(f"[OPERATOR] Surgical manual exit executed for position: {symbol}")
    return {"status": "success", "symbol": symbol}

@app.post("/api/positions/refresh_ltp")
async def refresh_positions_ltp():
    """Polls real exchange LTP for all active open positions and recalculates unrealized P&L."""
    if not ctx.state_manager:
        raise HTTPException(status_code=503, detail="State manager not initialized")
    
    updated_count = 0
    for symbol, pos in list(ctx.state_manager.positions.items()):
        if not pos.is_open:
            continue
        ltp = None
        if ctx.auth_manager and not ctx.auth_manager.is_simulated and pos.token:
            exch = pos.exchange or ("BFO" if "SENSEX" in symbol else "NFO")
            ltp = await asyncio.to_thread(ctx.auth_manager.get_token_ltp, exch, symbol, str(pos.token))
        
        if ltp and ltp > 0:
            pos.current_ltp = float(ltp)
            diff = pos.current_ltp - pos.entry_price
            pos.unrealized_pnl = round(diff * pos.quantity, 2)
            pos.unrealized_pnl_pct = round((diff / pos.entry_price) * 100.0, 2) if pos.entry_price > 0 else 0.0
            updated_count += 1
    
    if updated_count > 0:
        ctx.state_manager._recalculate_portfolio()
        ctx.state_manager.broadcast_state()
    
    return {
        "status": "success",
        "updated": updated_count,
        "positions": [p.to_dict() for p in ctx.state_manager.positions.values() if p.is_open]
    }

class TestSignalRequest(BaseModel):
    underlying: str = "NIFTY"
    signal_type: str = "BUY_CE"

@app.post("/api/test_signal")
async def trigger_test_signal(req: TestSignalRequest):
    """Triggers an interactive sniper test signal for UI verification."""
    if ctx.strategy and hasattr(ctx.strategy, "trigger_test_signal"):
        await ctx.strategy.trigger_test_signal(req.underlying, req.signal_type)
        return {"status": "test_signal_dispatched", "underlying": req.underlying, "type": req.signal_type}
    raise HTTPException(status_code=500, detail="Strategy not available")

# =========================================================================
# Enhanced Broker Balance & Dual Agent Controls
# =========================================================================

@app.get("/api/broker/balance")
@app.post("/api/broker/refresh_balance")
async def get_or_refresh_broker_balance():
    """Fetches real-time RMS balance from Angel One SmartAPI."""
    if not ctx.state_manager:
        raise HTTPException(status_code=503, detail="State manager not initialized")

    if ctx.auth_manager:
        rms_res = await asyncio.to_thread(ctx.auth_manager.fetch_rms_balance)
        if rms_res.get("status") and "data" in rms_res:
            ctx.state_manager.update_broker_rms(rms_res["data"])
            return {"status": "success", "data": ctx.state_manager.broker_rms}
    
    # Fallback to in-memory state
    return {"status": "success", "data": ctx.state_manager.broker_rms}

@app.post("/api/agent/paper/start")
async def start_paper_agent():
    """Starts the Paper Trading Agent with realistic adverse slippage simulation."""
    if not ctx.state_manager:
        raise HTTPException(status_code=503, detail="State manager not initialized")
    ctx.state_manager.start_paper_agent()
    await ws_manager.broadcast({"type": "AGENT_STATE", "agent": "paper", "status": "RUNNING"})
    return {"status": "success", "paper_agent": "RUNNING"}

@app.post("/api/agent/paper/pause")
async def pause_paper_agent():
    """Pauses the Paper Trading Agent."""
    if not ctx.state_manager:
        raise HTTPException(status_code=503, detail="State manager not initialized")
    ctx.state_manager.pause_paper_agent()
    await ws_manager.broadcast({"type": "AGENT_STATE", "agent": "paper", "status": "PAUSED"})
    return {"status": "success", "paper_agent": "PAUSED"}

class PaperCapitalRequest(BaseModel):
    capital: float

@app.post("/api/paper/capital")
async def update_paper_capital(req: PaperCapitalRequest):
    """Sets custom dummy capital for paper trading."""
    if not ctx.state_manager:
        raise HTTPException(status_code=503, detail="State manager not initialized")
    if req.capital <= 0:
        raise HTTPException(status_code=400, detail="Capital must be greater than zero")
    ctx.state_manager.set_paper_capital(req.capital)
    try:
        import yaml
        config_path = os.path.join(BASE_DIR, "../config/settings.yaml")
        with open(config_path, "r") as f:
            cfg = yaml.safe_load(f)
        cfg.setdefault("execution", {})["paper_initial_capital"] = float(req.capital)
        with open(config_path, "w") as f:
            yaml.safe_dump(cfg, f, default_flow_style=False)
    except Exception as e:
        logger.error(f"[SETTINGS] Error saving paper_initial_capital to settings.yaml: {e}")

    await ws_manager.broadcast({"type": "SYSTEM_STATE", "data": ctx.state_manager.get_snapshot()})
    return {"status": "success", "capital": req.capital}

@app.post("/api/paper/reset_trades")
async def reset_paper_trades():
    """Removes all paper trades and resets the trade quota to 0."""
    if not ctx.state_manager:
        raise HTTPException(status_code=503, detail="State manager not initialized")
    ctx.state_manager.reset_paper_trades()
    await ws_manager.broadcast({"type": "SYSTEM_STATE", "data": ctx.state_manager.get_snapshot()})
    logger.info("[OPERATOR] Paper trades ledger and trade quota reset to 0.")
    return {"status": "success", "message": "All paper trades removed and quota reset to 0"}

@app.delete("/api/paper/trade/{trade_id}")
async def delete_paper_trade(trade_id: str):
    """Removes a specific paper trade from the ledger and updates quota."""
    if not ctx.state_manager:
        raise HTTPException(status_code=503, detail="State manager not initialized")
    ctx.state_manager.remove_paper_trade(trade_id)
    await ws_manager.broadcast({"type": "SYSTEM_STATE", "data": ctx.state_manager.get_snapshot()})
    logger.info(f"[OPERATOR] Paper trade {trade_id} removed.")
    return {"status": "success", "removed": trade_id}


@app.get("/api/paper/calendar")
async def get_paper_calendar(month: Optional[str] = None):
    """Returns aggregated daily PnL and trade lists for paper calendar display."""
    if hasattr(ctx, "trade_storage") and ctx.trade_storage:
        data = ctx.trade_storage.get_calendar_pnl(is_paper=True, month=month)
        return {"status": "success", **data}
    return {
        "status": "success",
        "month": month,
        "days": {},
        "summary": {
            "total_days_traded": 0, "winning_days": 0, "losing_days": 0,
            "scratch_days": 0, "win_rate_pct": 0.0, "total_trades": 0,
            "total_gross_pnl": 0.0, "total_charges": 0.0, "total_net_pnl": 0.0
        }
    }


@app.post("/api/agent/real/start")
async def start_real_agent():
    """Starts the Real Trading Agent routing to Angel One RMS exchange matching."""
    if not ctx.state_manager:
        raise HTTPException(status_code=503, detail="State manager not initialized")
    
    # 1. Verify broker credentials & session
    if not ctx.auth_manager or not ctx.auth_manager.is_configured() or ctx.auth_manager.is_simulated:
        raise HTTPException(
            status_code=400,
            detail="Cannot start Real Trading Agent: Angel One SmartAPI credentials are not configured or invalid in Settings."
        )
    
    # 2. Refresh live RMS balance directly from Angel One
    rms_res = ctx.auth_manager.fetch_rms_balance()
    if rms_res.get("status") and "data" in rms_res:
        ctx.state_manager.update_broker_rms(rms_res["data"])
    else:
        err = rms_res.get("message", "Unknown RMS failure")
        raise HTTPException(
            status_code=400,
            detail=f"Cannot start Real Trading Agent: Failed to verify live RMS balance with Angel One ({err})."
        )

    # 3. Minimum required capital check
    min_cap = 50000.0
    if ctx.orchestrator and hasattr(ctx.orchestrator, "settings"):
        min_cap = float(ctx.orchestrator.settings.get("risk", {}).get("min_capital_required", 50000.0))

    success, msg = ctx.state_manager.start_real_agent(min_capital=min_cap)
    if not success:
        raise HTTPException(status_code=400, detail=msg)

    await ws_manager.broadcast({"type": "AGENT_STATE", "agent": "real", "status": "RUNNING"})
    return {"status": "success", "real_agent": "RUNNING", "message": msg}

@app.post("/api/agent/real/pause")
async def pause_real_agent():
    """Pauses the Real Trading Agent."""
    if not ctx.state_manager:
        raise HTTPException(status_code=503, detail="State manager not initialized")
    ctx.state_manager.pause_real_agent()
    await ws_manager.broadcast({"type": "AGENT_STATE", "agent": "real", "status": "PAUSED"})
    return {"status": "success", "real_agent": "PAUSED"}

@app.get("/api/orders")
async def get_all_orders(include_paper: bool = False):
    """Returns active positions, recent orders, and trade history for Orders page."""
    if not ctx.state_manager:
        raise HTTPException(status_code=503, detail="State manager not initialized")
    
    if include_paper:
        positions = [pos.to_dict() for pos in ctx.state_manager.positions.values() if pos.is_open and pos.quantity > 0]
        orders = [ord.to_dict() for ord in ctx.state_manager.orders.values()]
        trade_history = ctx.state_manager.trade_history
    else:
        # Strictly Live Angel One broker orders & trades
        positions = [
            pos.to_dict() for pos in ctx.state_manager.positions.values() 
            if pos.is_open and pos.quantity > 0 and not getattr(pos, 'is_paper', False) and getattr(pos, 'execution_mode', '') == 'LIVE'
        ]
        
        # Exclude paper simulated order prefixes and orders flagged as paper
        paper_prefixes = ("ORD_NIFTY_", "ORD_BANKNIFTY_", "ORD_SENSEX_", "ORD_EXIT_PARTIAL_", "ORD_SL_", "MANUAL_EXIT_")
        orders = [
            ord.to_dict() for ord in ctx.state_manager.orders.values()
            if not getattr(ord, 'is_paper', False) and not any(ord.order_id.startswith(p) for p in paper_prefixes)
        ]
        
        # Trade history: strictly real broker completed trades
        trade_history = [t for t in ctx.state_manager.trade_history if not t.get('is_paper')]

    return {
        "positions": positions,
        "orders": orders,
        "trade_history": trade_history,
        "realized_pnl": ctx.state_manager.realized_pnl,
        "unrealized_pnl": ctx.state_manager.unrealized_pnl
    }

@app.get("/api/trades/history")
async def get_trades_history(limit: int = 100, is_paper: Optional[bool] = None):
    """Returns persistent historical trades from SQLite storage."""
    if hasattr(ctx, "trade_storage") and ctx.trade_storage:
        return {
            "status": "success",
            "trades": ctx.trade_storage.load_all_trades(limit=limit, is_paper=is_paper)
        }
    if ctx.state_manager:
        trades = ctx.state_manager.trade_history
        if is_paper is not None:
            trades = [t for t in trades if t.get("is_paper") == is_paper]
        return {"status": "success", "trades": trades[:limit]}
    return {"status": "success", "trades": []}

class SettingsUpdateRequest(BaseModel):
    api_key: Optional[str] = None
    client_code: Optional[str] = None
    pin: Optional[str] = None
    totp_secret: Optional[str] = None
    risk_per_trade_pct: Optional[float] = None
    max_daily_drawdown_pct: Optional[float] = None
    max_trades_per_day: Optional[int] = None
    paper_initial_capital: Optional[float] = None
    partial_exit_r: Optional[float] = None
    target_2_r: Optional[float] = None
    breakeven_trigger_r: Optional[float] = None
    partial_exit_qty_pct: Optional[float] = None
    telegram_enabled: Optional[bool] = None
    telegram_bot_token: Optional[str] = None
    telegram_chat_id: Optional[str] = None
    telegram_eod_time: Optional[str] = None
    enable_ilsme_sweep: Optional[bool] = None
    enable_momentum_breakout: Optional[bool] = None
    enable_trend_pullback: Optional[bool] = None
    ema_fast_period: Optional[int] = None
    ema_slow_period: Optional[int] = None
    active_indices: Optional[List[str]] = None
    correlation_guard: Optional[bool] = None
    max_open_positions: Optional[int] = None
    orb_cutoff_time: Optional[str] = None
    sweep_ttl_minutes: Optional[float] = None
    max_spike_candle_pct: Optional[float] = None
    fvg_ttl_minutes: Optional[float] = None
    fvg_bounce_confirmation_pts: Optional[float] = None
    max_sl_percent: Optional[float] = None
    require_candle_confirmation: Optional[bool] = None
    real_execution_strategy: Optional[str] = None
    paper_execution_strategies: Optional[List[str]] = None
    debit_spread_strikes_otm: Optional[int] = None
    debit_spread_take_profit_pct: Optional[float] = None
    debit_spread_stop_loss_pct: Optional[float] = None
    consecutive_loss_limit: Optional[int] = None
    enable_structural_invalidation: Optional[bool] = None
    invalidation_buffer_pts: Optional[float] = None
    invalidation_buffer_pct: Optional[float] = None


@app.get("/api/settings")
async def get_settings():
    """Fetches current settings with masked credentials."""
    import yaml
    config_path = os.path.join(BASE_DIR, "../config/settings.yaml")
    try:
        with open(config_path, "r") as f:
            cfg = yaml.safe_load(f)
        
        # Mask sensitive keys for safety
        b = cfg.get("broker", {})
        api_k = b.get("api_key", "")
        masked_api = f"{api_k[:4]}****{api_k[-4:]}" if len(api_k) > 8 else ("configured" if api_k and api_k != "YOUR_SMARTAPI_API_KEY" else "")
        
        return {
            "broker": {
                "client_code": b.get("client_code", ""),
                "api_key_masked": masked_api,
                "has_totp": bool(b.get("totp_secret") and b.get("totp_secret") != "YOUR_BASE32_TOTP_SECRET"),
                "is_configured": ctx.auth_manager.is_configured() if ctx.auth_manager else False
            },
            "telegram": cfg.get("telegram", {}),
            "risk": cfg.get("risk", {}),
            "execution": cfg.get("execution", {}),
            "strategy": cfg.get("strategy", {})
        }
    except Exception as e:
        logger.error(f"[SETTINGS] Error loading settings: {e}")
        return {}

@app.post("/api/settings")
async def update_settings(req: SettingsUpdateRequest):
    """Updates settings.yaml and optionally re-authenticates broker session if credentials changed."""
    import yaml
    config_path = os.path.join(BASE_DIR, "../config/settings.yaml")
    try:
        with open(config_path, "r") as f:
            cfg = yaml.safe_load(f)

        old_broker = cfg.get("broker", {})
        credentials_changed = False

        if req.api_key and req.api_key.strip() and req.api_key.strip() != old_broker.get("api_key"):
            cfg.setdefault("broker", {})["api_key"] = req.api_key.strip()
            credentials_changed = True
        if req.client_code and req.client_code.strip() and req.client_code.strip() != old_broker.get("client_code"):
            cfg.setdefault("broker", {})["client_code"] = req.client_code.strip()
            credentials_changed = True
        if req.pin and req.pin.strip() and req.pin.strip() != old_broker.get("pin"):
            cfg.setdefault("broker", {})["pin"] = req.pin.strip()
            credentials_changed = True
        if req.totp_secret and req.totp_secret.strip() and req.totp_secret.strip() != old_broker.get("totp_secret"):
            cfg.setdefault("broker", {})["totp_secret"] = req.totp_secret.strip()
            credentials_changed = True

        if req.risk_per_trade_pct is not None:
            new_risk = float(req.risk_per_trade_pct)
            cfg.setdefault("risk", {})["risk_per_trade_pct"] = new_risk
            rm = ctx.risk_manager or getattr(ctx.orchestrator, "risk_manager", None)
            if rm: rm.risk_per_trade = new_risk

        if req.max_daily_drawdown_pct is not None:
            new_dd = float(req.max_daily_drawdown_pct)
            cfg.setdefault("risk", {})["max_daily_drawdown_pct"] = new_dd
            rm = ctx.risk_manager or getattr(ctx.orchestrator, "risk_manager", None)
            if rm: rm.max_drawdown_pct = new_dd

        if req.max_trades_per_day is not None:
            new_max = int(req.max_trades_per_day)
            cfg.setdefault("risk", {})["max_trades_per_day"] = new_max
            if ctx.state_manager:
                ctx.state_manager.max_trades_allowed = new_max
            rm = ctx.risk_manager or getattr(ctx.orchestrator, "risk_manager", None)
            if rm: rm.max_trades = new_max

        if req.partial_exit_r is not None:
            new_t1 = float(req.partial_exit_r)
            cfg.setdefault("risk", {})["partial_exit_r"] = new_t1
            rm = ctx.risk_manager or getattr(ctx.orchestrator, "risk_manager", None)
            if rm: rm.tp1_r = new_t1

        if req.target_2_r is not None:
            new_t2 = float(req.target_2_r)
            cfg.setdefault("risk", {})["target_2_r"] = new_t2
            rm = ctx.risk_manager or getattr(ctx.orchestrator, "risk_manager", None)
            if rm: rm.tp2_r = new_t2

        if req.breakeven_trigger_r is not None:
            new_be = float(req.breakeven_trigger_r)
            cfg.setdefault("risk", {})["breakeven_trigger_r"] = new_be
            rm = ctx.risk_manager or getattr(ctx.orchestrator, "risk_manager", None)
            if rm: rm.be_trigger_r = new_be

        if req.partial_exit_qty_pct is not None:
            new_qty_pct = float(req.partial_exit_qty_pct)
            cfg.setdefault("risk", {})["partial_exit_qty_pct"] = new_qty_pct
            rm = ctx.risk_manager or getattr(ctx.orchestrator, "risk_manager", None)
            if rm: rm.tp1_qty_pct = new_qty_pct

        if req.correlation_guard is not None:
            cfg.setdefault("risk", {})["correlation_guard"] = req.correlation_guard
            rm = ctx.risk_manager or getattr(ctx.orchestrator, "risk_manager", None)
            if rm: rm.correlation_guard = req.correlation_guard

        if req.max_open_positions is not None:
            new_max_pos = int(req.max_open_positions)
            cfg.setdefault("risk", {})["max_open_positions"] = new_max_pos
            rm = ctx.risk_manager or getattr(ctx.orchestrator, "risk_manager", None)
            if rm: rm.max_open_positions = new_max_pos

        if req.consecutive_loss_limit is not None:
            new_cl = int(req.consecutive_loss_limit)
            cfg.setdefault("risk", {})["consecutive_loss_limit"] = new_cl
            rm = ctx.risk_manager or getattr(ctx.orchestrator, "risk_manager", None)
            if rm: rm.consecutive_loss_limit = new_cl
            if ctx.strategy and hasattr(ctx.strategy, "consecutive_loss_limit"):
                ctx.strategy.consecutive_loss_limit = new_cl

        if req.enable_structural_invalidation is not None:
            cfg.setdefault("risk", {})["enable_structural_invalidation"] = req.enable_structural_invalidation
            rm = ctx.risk_manager or getattr(ctx.orchestrator, "risk_manager", None)
            if rm and hasattr(rm, "cfg"):
                rm.cfg["enable_structural_invalidation"] = req.enable_structural_invalidation

        if req.invalidation_buffer_pts is not None:
            new_ib = float(req.invalidation_buffer_pts)
            cfg.setdefault("risk", {})["invalidation_buffer_pts"] = new_ib
            rm = ctx.risk_manager or getattr(ctx.orchestrator, "risk_manager", None)
            if rm and hasattr(rm, "cfg"):
                rm.cfg["invalidation_buffer_pts"] = new_ib

        if req.invalidation_buffer_pct is not None:
            new_ib_pct = float(req.invalidation_buffer_pct)
            cfg.setdefault("risk", {})["invalidation_buffer_pct"] = new_ib_pct
            rm = ctx.risk_manager or getattr(ctx.orchestrator, "risk_manager", None)
            if rm and hasattr(rm, "cfg"):
                rm.cfg["invalidation_buffer_pct"] = new_ib_pct
            if ctx.strategy and hasattr(ctx.strategy, "risk_cfg"):
                ctx.strategy.risk_cfg["invalidation_buffer_pct"] = new_ib_pct

        if req.orb_cutoff_time is not None:
            cfg.setdefault("risk", {})["orb_cutoff_time"] = req.orb_cutoff_time.strip()
            if ctx.strategy and hasattr(ctx.strategy, "risk_cfg"):
                ctx.strategy.risk_cfg["orb_cutoff_time"] = req.orb_cutoff_time.strip()

        if req.paper_initial_capital is not None: cfg.setdefault("execution", {})["paper_initial_capital"] = req.paper_initial_capital

        if req.telegram_enabled is not None: cfg.setdefault("telegram", {})["enabled"] = req.telegram_enabled
        if req.telegram_bot_token: cfg.setdefault("telegram", {})["bot_token"] = req.telegram_bot_token.strip()
        if req.telegram_chat_id: cfg.setdefault("telegram", {})["chat_id"] = req.telegram_chat_id.strip()
        if req.telegram_eod_time: cfg.setdefault("telegram", {})["eod_report_time"] = req.telegram_eod_time.strip()

        if req.enable_ilsme_sweep is not None:
            cfg.setdefault("strategy", {})["enable_ilsme_sweep"] = req.enable_ilsme_sweep
            if ctx.strategy and hasattr(ctx.strategy, "cfg"):
                ctx.strategy.cfg["enable_ilsme_sweep"] = req.enable_ilsme_sweep

        if req.enable_momentum_breakout is not None:
            cfg.setdefault("strategy", {})["enable_momentum_breakout"] = req.enable_momentum_breakout
            if ctx.strategy and hasattr(ctx.strategy, "cfg"):
                ctx.strategy.cfg["enable_momentum_breakout"] = req.enable_momentum_breakout

        if req.enable_trend_pullback is not None:
            cfg.setdefault("strategy", {})["enable_trend_pullback"] = req.enable_trend_pullback
            if ctx.strategy and hasattr(ctx.strategy, "cfg"):
                ctx.strategy.cfg["enable_trend_pullback"] = req.enable_trend_pullback

        if req.ema_fast_period is not None:
            cfg.setdefault("strategy", {})["ema_fast_period"] = int(req.ema_fast_period)
            if ctx.strategy and hasattr(ctx.strategy, "cfg"):
                ctx.strategy.cfg["ema_fast_period"] = int(req.ema_fast_period)

        if req.ema_slow_period is not None:
            cfg.setdefault("strategy", {})["ema_slow_period"] = int(req.ema_slow_period)
            if ctx.strategy and hasattr(ctx.strategy, "cfg"):
                ctx.strategy.cfg["ema_slow_period"] = int(req.ema_slow_period)

        if req.active_indices is not None:
            cleaned_indices = [idx.strip().upper() for idx in req.active_indices if idx.strip()]
            cfg.setdefault("strategy", {})["active_indices"] = cleaned_indices
            if ctx.strategy and hasattr(ctx.strategy, "active_indices"):
                ctx.strategy.active_indices = cleaned_indices
                for idx in cleaned_indices:
                    if idx not in ctx.strategy.state:
                        ctx.strategy._init_index_state(idx)

        if req.sweep_ttl_minutes is not None:
            cfg.setdefault("strategy", {})["sweep_ttl_minutes"] = float(req.sweep_ttl_minutes)
            if ctx.strategy and hasattr(ctx.strategy, "cfg"):
                ctx.strategy.cfg["sweep_ttl_minutes"] = float(req.sweep_ttl_minutes)

        if req.max_spike_candle_pct is not None:
            cfg.setdefault("strategy", {})["max_spike_candle_pct"] = float(req.max_spike_candle_pct)
            if ctx.strategy and hasattr(ctx.strategy, "cfg"):
                ctx.strategy.cfg["max_spike_candle_pct"] = float(req.max_spike_candle_pct)

        if req.require_candle_confirmation is not None:
            cfg.setdefault("strategy", {})["require_candle_confirmation"] = req.require_candle_confirmation
            if ctx.strategy and hasattr(ctx.strategy, "cfg"):
                ctx.strategy.cfg["require_candle_confirmation"] = req.require_candle_confirmation

        if req.fvg_ttl_minutes is not None:
            cfg.setdefault("strategy", {})["fvg_ttl_minutes"] = float(req.fvg_ttl_minutes)
            if ctx.strategy and hasattr(ctx.strategy, "cfg"):
                ctx.strategy.cfg["fvg_ttl_minutes"] = float(req.fvg_ttl_minutes)

        if req.fvg_bounce_confirmation_pts is not None:
            cfg.setdefault("strategy", {})["fvg_bounce_confirmation_pts"] = float(req.fvg_bounce_confirmation_pts)
            if ctx.strategy and hasattr(ctx.strategy, "cfg"):
                ctx.strategy.cfg["fvg_bounce_confirmation_pts"] = float(req.fvg_bounce_confirmation_pts)

        if req.max_sl_percent is not None:
            cfg.setdefault("risk", {})["max_sl_percent"] = float(req.max_sl_percent)
            if ctx.risk_manager and hasattr(ctx.risk_manager, "cfg"):
                ctx.risk_manager.cfg["max_sl_percent"] = float(req.max_sl_percent)

        if req.real_execution_strategy is not None:
            r_strat = req.real_execution_strategy.strip().upper()
            if r_strat in ["NAKED", "DEBIT_SPREAD"]:
                cfg.setdefault("strategy", {})["real_execution_strategy"] = r_strat
                if ctx.strategy and hasattr(ctx.strategy, "cfg"):
                    ctx.strategy.cfg["real_execution_strategy"] = r_strat

        if req.paper_execution_strategies is not None:
            p_strats = [s.strip().upper() for s in req.paper_execution_strategies if s.strip().upper() in ["NAKED", "DEBIT_SPREAD"]]
            if p_strats:
                cfg.setdefault("strategy", {})["paper_execution_strategies"] = p_strats
                if ctx.strategy and hasattr(ctx.strategy, "cfg"):
                    ctx.strategy.cfg["paper_execution_strategies"] = p_strats

        if req.debit_spread_strikes_otm is not None:
            cfg.setdefault("strategy", {})["debit_spread_strikes_otm"] = int(req.debit_spread_strikes_otm)
            if ctx.strategy and hasattr(ctx.strategy, "cfg"):
                ctx.strategy.cfg["debit_spread_strikes_otm"] = int(req.debit_spread_strikes_otm)

        if req.debit_spread_take_profit_pct is not None:
            cfg.setdefault("strategy", {})["debit_spread_take_profit_pct"] = float(req.debit_spread_take_profit_pct)
            if ctx.strategy and hasattr(ctx.strategy, "cfg"):
                ctx.strategy.cfg["debit_spread_take_profit_pct"] = float(req.debit_spread_take_profit_pct)

        if req.debit_spread_stop_loss_pct is not None:
            cfg.setdefault("strategy", {})["debit_spread_stop_loss_pct"] = float(req.debit_spread_stop_loss_pct)
            if ctx.strategy and hasattr(ctx.strategy, "cfg"):
                ctx.strategy.cfg["debit_spread_stop_loss_pct"] = float(req.debit_spread_stop_loss_pct)

        with open(config_path, "w") as f:
            yaml.safe_dump(cfg, f, default_flow_style=False)

        if ctx.notifier:
            ctx.notifier.update_config(cfg.get("telegram", {}))

        # Real-time state push to WebSockets and UI
        if ctx.state_manager:
            ctx.state_manager.broadcast_state()
            if ws_manager.active_connections:
                await ws_manager.broadcast({
                    "type": "STATE_UPDATE",
                    "data": ctx.state_manager.get_snapshot()
                })

        auth_warning = None
        # Only re-initialize session if credentials actually changed
        if ctx.auth_manager and credentials_changed:
            b = cfg.get("broker", {})
            ctx.auth_manager.api_key = b.get("api_key", "")
            ctx.auth_manager.client_code = b.get("client_code", "")
            ctx.auth_manager.pin = b.get("pin", "")
            ctx.auth_manager.totp_secret = b.get("totp_secret", "")
            
            try:
                smart_api, jwt, feed = await asyncio.to_thread(ctx.auth_manager.initialize_session)
                if ctx.execution_engine and hasattr(ctx.execution_engine, "update_jwt_token"):
                    ctx.execution_engine.update_jwt_token(jwt)
                
                # Fetch live RMS
                rms = await asyncio.to_thread(ctx.auth_manager.fetch_rms_balance)
                if rms.get("status") and "data" in rms and ctx.state_manager:
                    ctx.state_manager.update_broker_rms(rms["data"])
            except Exception as auth_err:
                logger.warning(f"[SETTINGS] Broker authentication warning: {auth_err}")
                auth_warning = f"Settings saved, but broker authentication failed: {auth_err}"

        logger.info("[SETTINGS] Successfully updated and saved settings.yaml")
        if auth_warning:
            return {"status": "warning", "message": auth_warning}
        return {"status": "success", "message": "Settings updated and saved successfully"}
    except Exception as e:
        logger.error(f"[SETTINGS] Failed to save settings: {e}")
        raise HTTPException(status_code=500, detail=str(e))

class RealModeStrategyRequest(BaseModel):
    strategy: str  # "NAKED" or "DEBIT_SPREAD"

class PaperModeStrategyRequest(BaseModel):
    strategies: List[str]  # e.g. ["NAKED"], ["DEBIT_SPREAD"], or ["NAKED", "DEBIT_SPREAD"]

@app.post("/api/strategy/real_mode")
async def set_real_strategy_mode(req: RealModeStrategyRequest):
    """Sets execution structure mode for Real Agent (NAKED or DEBIT_SPREAD)."""
    import yaml
    val = req.strategy.strip().upper()
    if val not in ["NAKED", "DEBIT_SPREAD"]:
        raise HTTPException(status_code=400, detail="Invalid strategy. Must be NAKED or DEBIT_SPREAD.")
    config_path = os.path.join(BASE_DIR, "../config/settings.yaml")
    try:
        with open(config_path, "r") as f:
            cfg = yaml.safe_load(f)
        cfg.setdefault("strategy", {})["real_execution_strategy"] = val
        with open(config_path, "w") as f:
            yaml.safe_dump(cfg, f, default_flow_style=False)
        if ctx.strategy and hasattr(ctx.strategy, "cfg"):
            ctx.strategy.cfg["real_execution_strategy"] = val
        if ctx.state_manager:
            ctx.state_manager.broadcast_state()
        return {"status": "success", "real_execution_strategy": val}
    except Exception as e:
        logger.error(f"[STRATEGY] Error updating real mode strategy: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/strategy/paper_mode")
async def set_paper_strategy_mode(req: PaperModeStrategyRequest):
    """Sets execution structure mode(s) for Paper Agent (supports running both simultaneously!)."""
    import yaml
    val = [s.strip().upper() for s in req.strategies if s.strip().upper() in ["NAKED", "DEBIT_SPREAD"]]
    if not val:
        raise HTTPException(status_code=400, detail="Must select at least one strategy: NAKED or DEBIT_SPREAD.")
    config_path = os.path.join(BASE_DIR, "../config/settings.yaml")
    try:
        with open(config_path, "r") as f:
            cfg = yaml.safe_load(f)
        cfg.setdefault("strategy", {})["paper_execution_strategies"] = val
        with open(config_path, "w") as f:
            yaml.safe_dump(cfg, f, default_flow_style=False)
        if ctx.strategy and hasattr(ctx.strategy, "cfg"):
            ctx.strategy.cfg["paper_execution_strategies"] = val
        if ctx.state_manager:
            ctx.state_manager.broadcast_state()
        return {"status": "success", "paper_execution_strategies": val}
    except Exception as e:
        logger.error(f"[STRATEGY] Error updating paper mode strategies: {e}")
        raise HTTPException(status_code=500, detail=str(e))

class BacktestRunRequest(BaseModel):
    capital: Optional[float] = 50000.0
    risk_pct: Optional[float] = 0.03
    sl_pct: Optional[float] = 0.10
    dynamic_compounding: Optional[bool] = True
    start_date: Optional[str] = None
    end_date: Optional[str] = None

@app.get("/api/backtest/results")
async def get_backtest_results():
    """Returns cached backtest performance and trade-by-trade ledger."""
    results_path = "data/backtest_results.json"
    if os.path.exists(results_path):
        try:
            with open(results_path) as f:
                return json.load(f)
        except Exception as e:
            logger.error(f"[BACKTEST] Error reading cache: {e}")
    
    from smartapi_trader.strategy.backtest_engine import BacktestEngine
    engine = BacktestEngine(starting_capital=50000.0, dynamic_compounding=True)
    results = engine.run()
    with open(results_path, "w") as f:
        json.dump(results, f, indent=2)
    return results

@app.post("/api/backtest/run")
async def run_backtest_endpoint(req: BacktestRunRequest):
    """Executes a backtest simulation with user parameters."""
    try:
        from smartapi_trader.strategy.backtest_engine import BacktestEngine
        engine = BacktestEngine(
            starting_capital=req.capital or 50000.0,
            risk_per_trade_pct=req.risk_pct or 0.03,
            initial_sl_pct=req.sl_pct or 0.10,
            dynamic_compounding=req.dynamic_compounding if req.dynamic_compounding is not None else True,
            start_date=req.start_date,
            end_date=req.end_date
        )
        results = engine.run()
        results_path = "data/backtest_results.json"
        with open(results_path, "w") as f:
            json.dump(results, f, indent=2)
        return {"status": "success", "results": results}
    except Exception as e:
        logger.error(f"[BACKTEST] Run failed: {e}")
        raise HTTPException(status_code=500, detail=str(e))

# =========================================================================
# Telegram Integration Endpoints
# =========================================================================

@app.get("/api/telegram/status")
async def get_telegram_status():
    """Returns Telegram configuration and bot daemon status."""
    if not ctx.notifier:
        return {"enabled": False, "status": "Not initialized"}
    is_bot_running = ctx.telegram_bot.is_running() if ctx.telegram_bot else False
    return {
        "status": "success",
        "enabled": ctx.notifier.enabled,
        "chat_id": ctx.notifier.chat_id,
        "bot_active": is_bot_running,
        "target_chat": "Configured (@Trade_info_for_you_bot)"
    }

@app.post("/api/telegram/test")
async def send_telegram_test():
    """Sends a live test notification to verify Telegram Bot connectivity."""
    if not ctx.notifier:
        raise HTTPException(status_code=503, detail="Telegram notifier not initialized")
    now_str = datetime.now().strftime("%H:%M:%S")
    test_msg = (
        f"🔔 <b>TELEGRAM NOTIFICATION TEST SUCCESSFUL</b>\n\n"
        f"🚀 <b>Service:</b> Angel One Options Sniper Engine\n"
        f"🤖 <b>Bot:</b> Active & Listening for Commands\n"
        f"💬 <b>Chat ID:</b> <code>{ctx.notifier.chat_id}</code>\n"
        f"⏱ <b>Timestamp:</b> {now_str} IST\n\n"
        f"<i>Ready to send real-time trade alerts and automated 15:15 EOD summaries.</i>"
    )
    success, detail = ctx.notifier.send_message_sync(test_msg)
    if success:
        return {"status": "success", "message": "Test notification sent successfully to Telegram."}
    else:
        raise HTTPException(status_code=500, detail=f"Telegram API delivery failed: {detail}")

@app.get("/api/overview/summary")
async def get_overview_summary():
    """Unified real telemetry for Overview UI: Index Options, Stock Options, RS-VCP-OI, and Swing CNC."""
    sm = ctx.state_manager
    orch = ctx.orchestrator
    so_storage = getattr(orch, "stock_storage", None) if orch else None
    bridge = getattr(orch, "index_rs_vcp_bridge", None) if orch else None
    sw_storage = swing_ctx.storage
    sw_exec = swing_ctx.executor

    # Index Options telemetry
    idx_info: Dict[str, Any] = {
        "execution_mode": getattr(sm, "execution_mode", "PAPER") if sm else "PAPER",
        "legacy_ilsme_active": bool(getattr(ctx.strategy, "is_active", False)) if ctx.strategy else False,
        "paper_status": getattr(sm, "paper_agent_status", "IDLE") if sm else "IDLE",
        "real_status": getattr(sm, "real_agent_status", "PAUSED") if sm else "PAUSED",
        "spot_levels": getattr(sm, "spot_levels", {}) if sm else {},
        "open_positions": [
            {
                "symbol": p.symbol,
                "underlying": getattr(p, "underlying", ""),
                "quantity": p.quantity,
                "entry_price": p.entry_price,
                "current_ltp": p.current_ltp,
                "stop_loss": p.stop_loss,
                "target_1": p.target_1,
                "unrealized_pnl": round((p.current_ltp - p.entry_price) * p.quantity, 2),
                "is_paper": bool(getattr(p, "is_paper", True)),
            }
            for p in (sm.positions.values() if sm else []) if getattr(p, "is_open", False)
        ],
        "paper_trades_today": len(getattr(sm, "paper_completed_trades", []) or []) if sm else 0,
        "paper_net_pnl": float(getattr(sm, "paper_net_pnl", 0.0) or 0.0) if sm else 0.0,
        "live_trades_today": len(getattr(sm, "completed_trades", []) or []) if sm else 0,
        "live_net_pnl": float(getattr(sm, "net_pnl", 0.0) or 0.0) if sm else 0.0,
        "rs_vcp_shadow": bridge.get_status() if bridge and hasattr(bridge, "get_status") else None,
    }

    # Stock Options telemetry
    so_info: Dict[str, Any] = {
        "paper_summary": {},
        "live_summary": {},
        "open_paper": [],
        "open_live": [],
        "recent_paper_trades": [],
        "recent_live_trades": [],
        "option_bars_1m_count": 0,
        "scans_today": 0,
        "rsvcp_counts": {},
    }
    if so_storage:
        try:
            so_info["paper_summary"] = so_storage.get_performance_summary(is_paper=True)
            so_info["live_summary"] = so_storage.get_performance_summary(is_paper=False)
            so_info["open_paper"] = so_storage.get_positions(is_paper=True, open_only=True)
            so_info["open_live"] = so_storage.get_positions(is_paper=False, open_only=True)
            so_info["recent_paper_trades"] = so_storage.get_trades(is_paper=True, limit=10)
            so_info["recent_live_trades"] = so_storage.get_trades(is_paper=False, limit=10)
            import sqlite3
            from smartapi_trader.utils.tz import ist_date_str
            today_k = ist_date_str()
            with sqlite3.connect(so_storage.db_path, check_same_thread=False) as conn:
                r = conn.execute("SELECT COUNT(*) FROM option_bars_1m").fetchone()
                so_info["option_bars_1m_count"] = int(r[0] or 0) if r else 0
                r2 = conn.execute("SELECT COUNT(*) FROM intraday_scans WHERE created_at LIKE ?", (f"{today_k}%",)).fetchone()
                so_info["scans_today"] = int(r2[0] or 0) if r2 else 0
                tbl = conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='rs_vcp_oi_decisions'").fetchone()
                if tbl:
                    for row in conn.execute("SELECT mode, decision, COUNT(*) FROM rs_vcp_oi_decisions GROUP BY mode, decision"):
                        so_info["rsvcp_counts"][f"{row[0]}_{row[1]}"] = int(row[2] or 0)
        except Exception as e:
            logger.debug(f"[OVERVIEW] Stock options summary err: {e}")

    # Swing Trading telemetry
    sw_info: Dict[str, Any] = {"initialized": bool(sw_storage and sw_exec)}
    if sw_storage and sw_exec:
        live_ok, live_rsn = sw_exec.is_live_allowed()
        scans = sw_storage.get_scan_runs(limit=1)
        sw_cfg = sw_storage.get_settings()
        sw_info.update({
            "mode": "LIVE" if live_ok else "PAPER",
            "live_allowed": live_ok,
            "live_block_reason": "" if live_ok else live_rsn,
            "schedule_eod_ist": sw_cfg.get("scan_time_eod", "16:15"),
            "open_positions": len(sw_storage.get_open_positions()),
            "signals_count": len(sw_storage.get_signals(limit=20)),
            "last_scan": scans[0] if scans else None,
        })

    return {
        "status": "success",
        "timestamp": datetime.now().isoformat(),
        "index_options": idx_info,
        "stock_options": so_info,
        "swing_trading": sw_info,
    }


@app.post("/api/telegram/send_eod")
async def send_telegram_eod():
    """Immediately compiles and delivers the End of Day (EOD) Performance Report to Telegram."""
    if not ctx.notifier or not ctx.state_manager:
        raise HTTPException(status_code=503, detail="State manager or notifier not initialized")
    
    stock_storage = getattr(ctx.orchestrator, "stock_storage", None) if ctx.orchestrator else None
    success, detail = ctx.notifier.notify_eod_summary(ctx.state_manager, stock_storage=stock_storage)
    if success:
        return {"status": "success", "message": "End of Day (EOD) performance report dispatched to Telegram."}
    else:
        raise HTTPException(status_code=500, detail=f"Failed to dispatch EOD report: {detail}")

@app.websocket("/ws/telemetry")
async def websocket_telemetry_endpoint(websocket: WebSocket):
    """High-frequency WebSocket channel streaming live telemetry and tick updates to UI."""
    token = websocket.query_params.get("token") or websocket.cookies.get(AUTH_TOKEN_COOKIE)
    if not token or token not in valid_sessions or time.time() > valid_sessions[token]:
        await websocket.close(code=4401)
        return

    await ws_manager.connect(websocket)
    try:
        # Send initial full snapshot on connection
        if ctx.state_manager:
            await websocket.send_json({
                "type": "INITIAL_STATE",
                "data": ctx.state_manager.get_snapshot()
            })
        
        # Keepalive loop
        while True:
            data = await websocket.receive_text()
            if data == "ping":
                await websocket.send_text("pong")
    except WebSocketDisconnect:
        ws_manager.disconnect(websocket)
    except Exception:
        ws_manager.disconnect(websocket)

@app.get("/api/institutional/status")
async def get_institutional_status():
    if ctx.institutional_runner is None:
        from smartapi_trader.intelligence.paper_runner import InstitutionalPaperRunner
        ctx.institutional_runner = InstitutionalPaperRunner()
    return ctx.institutional_runner.get_status()

@app.get("/api/institutional/signals")
async def get_institutional_signals(limit: int = 20):
    if ctx.institutional_runner is None:
        from smartapi_trader.intelligence.paper_runner import InstitutionalPaperRunner
        ctx.institutional_runner = InstitutionalPaperRunner()
    return {"signals": ctx.institutional_runner.get_recent_signals(limit=limit)}

@app.post("/api/institutional/eod-sync")
async def trigger_institutional_eod_sync():
    if ctx.institutional_runner is None:
        from smartapi_trader.intelligence.paper_runner import InstitutionalPaperRunner
        ctx.institutional_runner = InstitutionalPaperRunner()
    return await ctx.institutional_runner.run_eod_sync()

# SPA Client-Side Routing Fallback
@app.get("/{full_path:path}")
async def serve_spa_fallback(full_path: str, request: Request):
    """Fallback route serving React SPA for client-side routing, or static assets from dist."""
    target_file = os.path.join(REACT_DIST, full_path)
    if os.path.isfile(target_file):
        return FileResponse(target_file)
    
    react_index = os.path.join(REACT_DIST, "index.html")
    if os.path.exists(react_index):
        return FileResponse(react_index)
    snapshot = ctx.state_manager.get_snapshot() if ctx.state_manager else {}
    return templates.TemplateResponse(request=request, name="index.html", context={"snapshot": snapshot})
    snapshot = ctx.state_manager.get_snapshot() if ctx.state_manager else {}
    return templates.TemplateResponse(request=request, name="index.html", context={"snapshot": snapshot})
