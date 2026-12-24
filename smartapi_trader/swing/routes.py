"""
FastAPI Router for the Swing Trading Subsystem (`/api/swing/*`).
"""

import os
from typing import Any, Dict, Optional
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field


router = APIRouter(prefix="/api/swing", tags=["Swing Trading"])


class SwingContext:
    storage: Optional[Any] = None
    executor: Optional[Any] = None
    scheduler: Optional[Any] = None


swing_ctx = SwingContext()


class SwingSettingsUpdate(BaseModel):
    capital: Optional[float] = Field(default=None, ge=10000)
    risk_per_trade_pct: Optional[float] = Field(default=None, ge=0.25, le=3.0)
    max_open_positions: Optional[int] = Field(default=None, ge=1, le=20)
    max_position_pct: Optional[float] = Field(default=None, ge=5.0, le=50.0)
    max_sector_positions: Optional[int] = Field(default=None, ge=1, le=5)
    max_portfolio_heat_pct: Optional[float] = Field(default=None, ge=1.0, le=15.0)
    min_rr: Optional[float] = Field(default=None, ge=1.5, le=5.0)
    min_composite_score: Optional[float] = Field(default=None, ge=30.0, le=95.0)
    max_signals_per_scan: Optional[int] = Field(default=None, ge=1, le=10)
    scan_time_eod: Optional[str] = None
    scan_time_morning: Optional[str] = None
    enable_morning_check: Optional[bool] = None
    enable_ai: Optional[bool] = None
    send_telegram_alerts: Optional[bool] = None
    brokerage_per_order: Optional[float] = Field(default=None, ge=0.0, le=50.0)
    dp_charge_sell: Optional[float] = Field(default=None, ge=0.0, le=50.0)


class SwingModeRequest(BaseModel):
    live_enabled: bool
    confirm_live: bool = False


def _require_ready():
    if not swing_ctx.storage or not swing_ctx.executor:
        raise HTTPException(status_code=503, detail="Swing trading subsystem not initialized.")


@router.get("/status")
async def get_swing_status():
    _require_ready()
    cfg = swing_ctx.storage.get_settings()
    live_allowed, live_block_reason = swing_ctx.executor.is_live_allowed()
    scans = swing_ctx.storage.get_scan_runs(limit=1)
    open_pos = swing_ctx.storage.get_open_positions()
    signals = swing_ctx.storage.get_signals(limit=10)
    return {
        "status": "success",
        "mode": "LIVE" if live_allowed else "PAPER",
        "live_setting_enabled": bool(cfg.get("live_enabled", False)),
        "live_orders_env_unlocked": os.environ.get("LIVE_ORDERS_ENABLED", "0") == "1",
        "live_allowed": live_allowed,
        "live_block_reason": "" if live_allowed else live_block_reason,
        "is_scanning": bool(getattr(swing_ctx.executor, "is_scanning", False)),
        "scheduler_active": bool(swing_ctx.scheduler and getattr(swing_ctx.scheduler, "_running", False)),
        "schedule_eod_ist": cfg.get("scan_time_eod", "16:15"),
        "enable_morning_check": bool(cfg.get("enable_morning_check", False)),
        "schedule_morning_ist": cfg.get("scan_time_morning", "09:20"),
        "open_positions_count": len(open_pos),
        "total_heat_amount": round(sum(float(p.get("risk_amount") or 0.0) for p in open_pos), 2),
        "recent_signals_count": len(signals),
        "last_scan": scans[0] if scans else None,
        "settings": cfg,
    }


@router.get("/signals")
async def get_swing_signals(limit: int = 40, date: Optional[str] = None):
    _require_ready()
    return {"status": "success", "signals": swing_ctx.storage.get_signals(limit=limit, date_str=date)}


@router.get("/scans")
async def get_swing_scans(limit: int = 20):
    _require_ready()
    return {"status": "success", "scans": swing_ctx.storage.get_scan_runs(limit=limit)}


@router.get("/positions")
async def get_swing_positions():
    _require_ready()
    return {"status": "success", "positions": swing_ctx.storage.get_open_positions()}


@router.get("/orders")
async def get_swing_orders(limit: int = 50):
    _require_ready()
    return {"status": "success", "orders": swing_ctx.storage.get_orders(limit=limit)}


@router.get("/settings")
async def get_swing_settings():
    _require_ready()
    return {"status": "success", "settings": swing_ctx.storage.get_settings()}


@router.post("/settings")
async def update_swing_settings(req: SwingSettingsUpdate):
    _require_ready()
    updates: Dict[str, Any] = {k: v for k, v in req.model_dump().items() if v is not None}
    updated = swing_ctx.storage.update_settings(updates)
    swing_ctx.executor.risk_mgr.update_settings(updated)
    return {"status": "success", "settings": updated}


@router.post("/mode")
async def set_swing_mode(req: SwingModeRequest):
    _require_ready()
    if req.live_enabled:
        if not req.confirm_live:
            raise HTTPException(status_code=400, detail="Explicit confirmation required to enable LIVE CNC swing execution.")
        if os.environ.get("LIVE_ORDERS_ENABLED", "0") != "1":
            raise HTTPException(status_code=403, detail="Server safety lock active: set LIVE_ORDERS_ENABLED=1 to enable real CNC orders.")
        if not swing_ctx.executor.auth_manager or getattr(swing_ctx.executor.auth_manager, "is_simulated", True):
            raise HTTPException(status_code=400, detail="Angel One live SmartAPI session is not active.")
    updated = swing_ctx.storage.update_settings({"live_enabled": bool(req.live_enabled)})
    live_allowed, reason = swing_ctx.executor.is_live_allowed()
    return {
        "status": "success",
        "mode": "LIVE" if live_allowed else "PAPER",
        "live_enabled": bool(updated.get("live_enabled", False)),
        "live_allowed": live_allowed,
        "live_block_reason": "" if live_allowed else reason,
    }


@router.post("/scan")
async def trigger_swing_scan():
    _require_ready()
    if swing_ctx.executor.is_scanning:
        return {"status": "busy", "message": "Swing scan is already running."}
    result = await swing_ctx.executor.run_scan(trigger_type="MANUAL")
    return result
