"""
Dedicated SQLite persistence layer for Swing Trading (data/swing_trading.db).
Isolated from intraday options tables so swing state, risk limits, and alerts stay clean.
"""

import json
import os
import sqlite3
from typing import Any, Dict, List, Optional
from smartapi_trader.utils.tz import now_ist
from smartapi_trader.utils.logger import logger


DEFAULT_SWING_SETTINGS: Dict[str, Any] = {
    "live_enabled": False,
    "capital": 200000.0,
    "risk_per_trade_pct": 1.0,
    "max_open_positions": 5,
    "max_position_pct": 25.0,
    "max_sector_positions": 2,
    "max_portfolio_heat_pct": 5.0,
    "min_rr": 2.0,
    "min_composite_score": 55.0,
    "max_signals_per_scan": 5,
    "scan_time_eod": "16:15",
    "scan_time_morning": "09:20",
    "enable_morning_check": False,
    "enable_ai": True,
    "send_telegram_alerts": True,
    "brokerage_per_order": 0.0,
    "dp_charge_sell": 15.93,
}


class SwingStorage:
    def __init__(self, db_path: str = "data/swing_trading.db"):
        self.db_path = db_path
        os.makedirs(os.path.dirname(os.path.abspath(self.db_path)), exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode = WAL;")
        conn.execute("PRAGMA synchronous = NORMAL;")
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS swing_settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS swing_signals (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    signal_key TEXT UNIQUE,
                    scan_id TEXT,
                    signal_date TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    company_name TEXT,
                    sector TEXT,
                    setup_type TEXT,
                    market_regime TEXT,
                    buy_price REAL,
                    buy_zone_low REAL,
                    buy_zone_high REAL,
                    stop_loss REAL,
                    target_1 REAL,
                    target_2 REAL,
                    risk_per_share REAL,
                    stop_loss_pct REAL,
                    rr_ratio REAL,
                    qty INTEGER,
                    position_value REAL,
                    risk_amount REAL,
                    delivery_cost_est REAL,
                    technical_score REAL,
                    fundamental_score REAL,
                    composite_score REAL,
                    fundamental_status TEXT,
                    earnings_risk TEXT,
                    financials_json TEXT,
                    results_json TEXT,
                    technicals_json TEXT,
                    ai_json TEXT,
                    risk_warnings_json TEXT,
                    mode TEXT DEFAULT 'PAPER',
                    status TEXT DEFAULT 'ALERTED',
                    telegram_sent INTEGER DEFAULT 0,
                    created_at TEXT NOT NULL
                );
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS swing_scan_runs (
                    scan_id TEXT PRIMARY KEY,
                    trigger_type TEXT,
                    market_regime TEXT,
                    nifty_summary TEXT,
                    evaluated_count INTEGER DEFAULT 0,
                    passed_technical INTEGER DEFAULT 0,
                    signals_count INTEGER DEFAULT 0,
                    alerts_sent INTEGER DEFAULT 0,
                    live_orders_placed INTEGER DEFAULT 0,
                    duration_ms REAL DEFAULT 0.0,
                    notes TEXT,
                    created_at TEXT NOT NULL
                );
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS swing_positions (
                    symbol TEXT PRIMARY KEY,
                    sector TEXT,
                    qty INTEGER NOT NULL,
                    entry_price REAL NOT NULL,
                    current_ltp REAL DEFAULT 0.0,
                    stop_loss REAL NOT NULL,
                    target_1 REAL NOT NULL,
                    target_2 REAL DEFAULT 0.0,
                    risk_amount REAL DEFAULT 0.0,
                    unrealized_pnl REAL DEFAULT 0.0,
                    realized_pnl REAL DEFAULT 0.0,
                    setup_type TEXT,
                    mode TEXT DEFAULT 'LIVE',
                    status TEXT DEFAULT 'OPEN',
                    order_id TEXT,
                    opened_at TEXT NOT NULL,
                    closed_at TEXT,
                    updated_at TEXT NOT NULL
                );
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS swing_orders (
                    order_id TEXT PRIMARY KEY,
                    ordertag TEXT UNIQUE,
                    signal_key TEXT,
                    symbol TEXT NOT NULL,
                    transaction_type TEXT NOT NULL,
                    product_type TEXT DEFAULT 'CNC',
                    order_type TEXT DEFAULT 'LIMIT',
                    qty INTEGER NOT NULL,
                    price REAL NOT NULL,
                    status TEXT NOT NULL,
                    rejection_reason TEXT,
                    mode TEXT DEFAULT 'LIVE',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
            """)

    def get_settings(self) -> Dict[str, Any]:
        cfg = dict(DEFAULT_SWING_SETTINGS)
        try:
            with self._connect() as conn:
                rows = conn.execute("SELECT key, value FROM swing_settings").fetchall()
                for r in rows:
                    try:
                        cfg[r["key"]] = json.loads(r["value"])
                    except Exception:
                        cfg[r["key"]] = r["value"]
        except Exception as e:
            logger.debug(f"[SWING_STORAGE] Error loading settings: {e}")
        return cfg

    def update_settings(self, updates: Dict[str, Any]) -> Dict[str, Any]:
        now_s = now_ist().isoformat()
        with self._connect() as conn:
            for k, v in updates.items():
                if k in DEFAULT_SWING_SETTINGS:
                    conn.execute(
                        "INSERT OR REPLACE INTO swing_settings (key, value, updated_at) VALUES (?, ?, ?)",
                        (k, json.dumps(v), now_s),
                    )
        return self.get_settings()

    def save_scan_run(self, run: Dict[str, Any]) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO swing_scan_runs
                (scan_id, trigger_type, market_regime, nifty_summary, evaluated_count,
                 passed_technical, signals_count, alerts_sent, live_orders_placed,
                 duration_ms, notes, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run["scan_id"],
                    run.get("trigger_type", "SCHEDULED_EOD"),
                    run.get("market_regime", "UNKNOWN"),
                    run.get("nifty_summary", ""),
                    int(run.get("evaluated_count", 0)),
                    int(run.get("passed_technical", 0)),
                    int(run.get("signals_count", 0)),
                    int(run.get("alerts_sent", 0)),
                    int(run.get("live_orders_placed", 0)),
                    float(run.get("duration_ms", 0.0)),
                    run.get("notes", ""),
                    run.get("created_at") or now_ist().isoformat(),
                ),
            )

    def get_scan_runs(self, limit: int = 20) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM swing_scan_runs ORDER BY created_at DESC LIMIT ?",
                (max(1, min(100, int(limit))),),
            ).fetchall()
            return [dict(r) for r in rows]

    def has_signal_key(self, signal_key: str) -> bool:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM swing_signals WHERE signal_key = ? LIMIT 1",
                (signal_key,),
            ).fetchone()
            return row is not None

    def save_signal(self, sig: Dict[str, Any]) -> bool:
        """Inserts or updates a swing signal; returns True if newly inserted."""
        existed = self.has_signal_key(sig["signal_key"])
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO swing_signals
                (signal_key, scan_id, signal_date, symbol, company_name, sector,
                 setup_type, market_regime, buy_price, buy_zone_low, buy_zone_high,
                 stop_loss, target_1, target_2, risk_per_share, stop_loss_pct, rr_ratio,
                 qty, position_value, risk_amount, delivery_cost_est,
                 technical_score, fundamental_score, composite_score,
                 fundamental_status, earnings_risk,
                 financials_json, results_json, technicals_json, ai_json, risk_warnings_json,
                 mode, status, telegram_sent, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    sig["signal_key"],
                    sig.get("scan_id", ""),
                    sig["signal_date"],
                    sig["symbol"],
                    sig.get("company_name", sig["symbol"]),
                    sig.get("sector", "Equities"),
                    sig.get("setup_type", ""),
                    sig.get("market_regime", ""),
                    float(sig.get("buy_price", 0.0)),
                    float(sig.get("buy_zone_low", 0.0)),
                    float(sig.get("buy_zone_high", 0.0)),
                    float(sig.get("stop_loss", 0.0)),
                    float(sig.get("target_1", 0.0)),
                    float(sig.get("target_2", 0.0)),
                    float(sig.get("risk_per_share", 0.0)),
                    float(sig.get("stop_loss_pct", 0.0)),
                    float(sig.get("rr_ratio", 0.0)),
                    int(sig.get("qty", 0)),
                    float(sig.get("position_value", 0.0)),
                    float(sig.get("risk_amount", 0.0)),
                    float(sig.get("delivery_cost_est", 0.0)),
                    float(sig.get("technical_score", 0.0)),
                    float(sig.get("fundamental_score", 0.0)),
                    float(sig.get("composite_score", 0.0)),
                    sig.get("fundamental_status", "UNAVAILABLE"),
                    sig.get("earnings_risk", "UNKNOWN"),
                    json.dumps(sig.get("financials") or {}),
                    json.dumps(sig.get("results") or {}),
                    json.dumps(sig.get("technicals") or {}),
                    json.dumps(sig.get("ai") or {}),
                    json.dumps(sig.get("risk_warnings") or []),
                    sig.get("mode", "PAPER"),
                    sig.get("status", "ALERTED"),
                    1 if sig.get("telegram_sent") else 0,
                    sig.get("created_at") or now_ist().isoformat(),
                ),
            )
        return not existed

    def mark_signal_alerted(self, signal_key: str, status: Optional[str] = None) -> None:
        with self._connect() as conn:
            if status:
                conn.execute(
                    "UPDATE swing_signals SET telegram_sent = 1, status = ? WHERE signal_key = ?",
                    (status, signal_key),
                )
            else:
                conn.execute(
                    "UPDATE swing_signals SET telegram_sent = 1 WHERE signal_key = ?",
                    (signal_key,),
                )

    def get_signals(self, limit: int = 40, date_str: Optional[str] = None) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            if date_str:
                rows = conn.execute(
                    "SELECT * FROM swing_signals WHERE signal_date = ? ORDER BY composite_score DESC, id DESC LIMIT ?",
                    (date_str, max(1, min(200, int(limit)))),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM swing_signals ORDER BY id DESC LIMIT ?",
                    (max(1, min(200, int(limit))),),
                ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            for jf, dest in (
                ("financials_json", "financials"),
                ("results_json", "results"),
                ("technicals_json", "technicals"),
                ("ai_json", "ai"),
                ("risk_warnings_json", "risk_warnings"),
            ):
                try:
                    d[dest] = json.loads(d.pop(jf, "{}" if dest != "risk_warnings" else "[]") or ("{}" if dest != "risk_warnings" else "[]"))
                except Exception:
                    d[dest] = {} if dest != "risk_warnings" else []
            d["telegram_sent"] = bool(d.get("telegram_sent"))
            out.append(d)
        return out

    def get_open_positions(self) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM swing_positions WHERE status = 'OPEN' ORDER BY opened_at DESC"
            ).fetchall()
            return [dict(r) for r in rows]

    def upsert_position(self, pos: Dict[str, Any]) -> None:
        now_s = now_ist().isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO swing_positions
                (symbol, sector, qty, entry_price, current_ltp, stop_loss, target_1, target_2,
                 risk_amount, unrealized_pnl, realized_pnl, setup_type, mode, status, order_id,
                 opened_at, closed_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    pos["symbol"], pos.get("sector", "Equities"), int(pos["qty"]),
                    float(pos["entry_price"]), float(pos.get("current_ltp", pos["entry_price"])),
                    float(pos["stop_loss"]), float(pos["target_1"]), float(pos.get("target_2", 0.0)),
                    float(pos.get("risk_amount", 0.0)), float(pos.get("unrealized_pnl", 0.0)),
                    float(pos.get("realized_pnl", 0.0)), pos.get("setup_type", ""),
                    pos.get("mode", "LIVE"), pos.get("status", "OPEN"), pos.get("order_id", ""),
                    pos.get("opened_at") or now_s, pos.get("closed_at"), now_s,
                ),
            )

    def save_order(self, order: Dict[str, Any]) -> None:
        now_s = now_ist().isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO swing_orders
                (order_id, ordertag, signal_key, symbol, transaction_type, product_type,
                 order_type, qty, price, status, rejection_reason, mode, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    order["order_id"], order.get("ordertag"), order.get("signal_key", ""),
                    order["symbol"], order["transaction_type"], order.get("product_type", "CNC"),
                    order.get("order_type", "LIMIT"), int(order["qty"]), float(order["price"]),
                    order["status"], order.get("rejection_reason", ""), order.get("mode", "LIVE"),
                    order.get("created_at") or now_s, now_s,
                ),
            )

    def get_orders(self, limit: int = 50) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM swing_orders ORDER BY created_at DESC LIMIT ?",
                (max(1, min(200, int(limit))),),
            ).fetchall()
            return [dict(r) for r in rows]
