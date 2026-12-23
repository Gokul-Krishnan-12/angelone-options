"""
RS-VCP-OI Pre-Trade Gate & Shadow Logger for Stock Options Paper and Live Engines.
Persists every deterministic decision to SQLite (`rs_vcp_oi_decisions`) so paper and
live performance can be compared head-to-head against the legacy control scanner.
"""

import json
import sqlite3
from datetime import datetime, time as dt_time
from typing import Any, Dict, List, Optional, Tuple
from smartapi_trader.utils.charges import calculate_round_trip_option_breakeven_pts
from smartapi_trader.utils.tz import now_ist
from smartapi_trader.utils.logger import logger


def _parse_dte_days(expiry_str: str, ref_date) -> Optional[int]:
    if not expiry_str:
        return None
    s = str(expiry_str).strip().upper()
    for fmt in ("%d%b%Y", "%d-%b-%Y", "%Y-%m-%d"):
        try:
            exp_dt = datetime.strptime(s, fmt).date()
            return (exp_dt - ref_date).days
        except ValueError:
            continue
    return None


class RSVCPShadowRunner:
    """
    Lightweight, deterministic RS-VCP-OI evaluator and SQLite audit logger.
    - In PAPER mode: logs shadow decision (`APPROVED` / `REJECTED`) without disrupting control group unless `enforce=True`.
    - In LIVE mode: logs AND enforces deterministic E-4, session-window, spread, and friction gates before RiskManager.
    """

    def __init__(self, db_path: str = "data/stock_options.db"):
        self.db_path = db_path
        self._init_table()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode = WAL;")
        return conn

    def _init_table(self) -> None:
        try:
            with self._connect() as conn:
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS rs_vcp_oi_decisions (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        timestamp TEXT NOT NULL,
                        mode TEXT NOT NULL,
                        plan_id TEXT,
                        underlying TEXT NOT NULL,
                        symbol TEXT NOT NULL,
                        option_type TEXT,
                        entry_ask REAL,
                        bid REAL,
                        spread_pct REAL,
                        dte_days INTEGER,
                        breakeven_pts REAL,
                        reward_to_friction REAL,
                        decision TEXT NOT NULL,
                        enforced INTEGER DEFAULT 0,
                        reasons_json TEXT
                    );
                """)
        except Exception as e:
            logger.debug(f"[RS_VCP_OI] Decision table init error: {e}")

    def evaluate_and_log(
        self,
        mode: str,
        candidate: Dict[str, Any],
        params: Dict[str, Any],
        bid_price: float,
        ask_price: float,
        plan_id: str = "",
        enforce: bool = False,
        market_data: Optional[Any] = None,
        min_reward_to_friction: float = 3.0,
        max_spread_pct: float = 1.0,
        min_dte_days: int = 5,
        slippage_pts_rt: float = 0.20,
        enforce_session_window: bool = True,
        now_dt: Optional[datetime] = None,
    ) -> Tuple[bool, List[str], Dict[str, Any]]:
        """
        Evaluates deterministic RS-VCP-OI gates and persists the audit row.
        Returns: (approved: bool, rejection_reasons: List[str], telemetry: Dict)
        """
        cur_ist = now_dt or now_ist()
        reasons: List[str] = []

        sym = str(params.get("symbol") or "")
        underlying = str(params.get("underlying") or candidate.get("symbol") or "").upper()
        opt_type = str(params.get("option_type") or "").upper()
        lot_size = int(params.get("lot_size") or 0)
        entry_p = float(params.get("entry_price") or ask_price or 0.0)
        target_1 = float(params.get("target_1") or 0.0)
        expiry = str(params.get("expiry") or "")

        # 1. Session Window Gate (09:30-10:30 or 13:30-15:00 IST — skips midday theta lull)
        if enforce_session_window:
            t = cur_ist.time()
            in_morning = dt_time(9, 30) <= t <= dt_time(10, 30)
            in_afternoon = dt_time(13, 30) <= t <= dt_time(15, 0)
            if not (in_morning or in_afternoon):
                reasons.append(f"Outside RS-VCP-OI windows (current={t.strftime('%H:%M')} IST; allowed 09:30-10:30 / 13:30-15:00)")

        # 2. E-4 Physical-Settlement Blackout (Single-Stock Options)
        dte_days = _parse_dte_days(expiry, cur_ist.date())
        if dte_days is not None and dte_days < min_dte_days:
            reasons.append(f"E-4 physical settlement guard: DTE {dte_days} < {min_dte_days}")

        # 3. Executable Bid/Ask Spread Gate
        spread = max(0.0, float(ask_price) - float(bid_price)) if (bid_price > 0 and ask_price >= bid_price) else 0.0
        mid = 0.5 * (float(ask_price) + float(bid_price)) if (bid_price > 0 and ask_price > 0) else entry_p
        spread_pct = round((spread / mid) * 100.0, 3) if mid > 0 else 999.0
        if bid_price <= 0 or ask_price <= 0 or ask_price < bid_price:
            reasons.append(f"Invalid bid/ask quote ({bid_price}/{ask_price})")
        elif spread_pct > max_spread_pct:
            reasons.append(f"Spread {spread_pct:.2f}% > max {max_spread_pct:.2f}%")

        # 4. Date-Aware Friction-Adjusted Expectancy Gate (Finance Act 2026 taxes + spread + slippage)
        be_pts = calculate_round_trip_option_breakeven_pts(
            entry_price=entry_p,
            quantity=max(1, lot_size),
            spread_pts=spread,
            slippage_pts_round_trip=slippage_pts_rt,
            exchange="NFO",
            trade_date=cur_ist.date(),
        )
        expected_gain_pts = max(0.0, target_1 - entry_p)
        reward_to_friction = round(expected_gain_pts / be_pts, 2) if be_pts > 0 else 0.0
        if be_pts > 0 and expected_gain_pts < (min_reward_to_friction * be_pts):
            reasons.append(
                f"Friction gate: expected gain ₹{expected_gain_pts:.2f} < {min_reward_to_friction:.1f}x breakeven ₹{be_pts:.2f}"
            )

        # 5. Institutional OI-Wall Conflict (when footprint cache exists)
        if market_data and hasattr(market_data, "_latest_footprints"):
            fp = market_data._latest_footprints.get(underlying, {})
            if isinstance(fp, dict) and fp.get("oi_wall_conflict"):
                reasons.append(f"OI wall conflict against {opt_type} on {underlying}")

        approved = len(reasons) == 0
        decision = "APPROVED" if approved else "REJECTED"
        telemetry = {
            "timestamp": cur_ist.isoformat(),
            "mode": mode.upper(),
            "plan_id": plan_id,
            "underlying": underlying,
            "symbol": sym,
            "option_type": opt_type,
            "entry_ask": round(entry_p, 2),
            "bid": round(float(bid_price), 2),
            "spread_pct": spread_pct,
            "dte_days": dte_days,
            "breakeven_pts": round(be_pts, 3),
            "reward_to_friction": reward_to_friction,
            "decision": decision,
            "enforced": 1 if enforce else 0,
            "reasons": reasons,
        }

        try:
            with self._connect() as conn:
                conn.execute(
                    """
                    INSERT INTO rs_vcp_oi_decisions
                    (timestamp, mode, plan_id, underlying, symbol, option_type, entry_ask, bid,
                     spread_pct, dte_days, breakeven_pts, reward_to_friction, decision, enforced, reasons_json)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        telemetry["timestamp"], telemetry["mode"], telemetry["plan_id"],
                        telemetry["underlying"], telemetry["symbol"], telemetry["option_type"],
                        telemetry["entry_ask"], telemetry["bid"], telemetry["spread_pct"],
                        telemetry["dte_days"], telemetry["breakeven_pts"], telemetry["reward_to_friction"],
                        telemetry["decision"], telemetry["enforced"], json.dumps(reasons),
                    ),
                )
        except Exception as e:
            logger.debug(f"[RS_VCP_OI] Failed to log decision for {sym}: {e}")

        logger.info(
            f"[RS_VCP_OI] [{mode.upper()}{'|ENFORCED' if enforce else '|SHADOW'}] "
            f"{sym} -> {decision} (spread={spread_pct:.2f}%, BE=₹{be_pts:.2f}, R/F={reward_to_friction:.2f}x, DTE={dte_days})"
            + (f" | Reasons: {'; '.join(reasons)}" if reasons else "")
        )
        return approved, reasons, telemetry

    def get_summary(self, limit: int = 50) -> Dict[str, Any]:
        """Returns aggregate counts and recent RS-VCP-OI decisions."""
        try:
            with self._connect() as conn:
                totals = conn.execute("""
                    SELECT mode, decision, COUNT(*) as cnt
                    FROM rs_vcp_oi_decisions
                    GROUP BY mode, decision
                """).fetchall()
                rows = conn.execute("""
                    SELECT * FROM rs_vcp_oi_decisions
                    ORDER BY id DESC LIMIT ?
                """, (min(200, max(1, int(limit))),)).fetchall()
            decisions = []
            for r in rows:
                d = dict(r)
                try:
                    d["reasons"] = json.loads(d.pop("reasons_json", "[]") or "[]")
                except Exception:
                    d["reasons"] = []
                decisions.append(d)
            counts = {}
            for r in totals:
                key = f"{r['mode']}_{r['decision']}"
                counts[key] = int(r["cnt"])
            return {"counts": counts, "total_logged": sum(counts.values()), "recent": decisions}
        except Exception as e:
            return {"counts": {}, "total_logged": 0, "recent": [], "error": str(e)}
