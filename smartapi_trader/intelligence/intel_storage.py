"""
SQLite Persistence for the Institutional Intelligence Engine (data/institutional_intel.db).
Separates [CONFIRMED_EXCHANGE] disclosures from [INFERRED_MICROSTRUCTURE] signals
and tracks forward outcome attribution (+15m, +60m, EOD, +3D).
"""

import os
import json
import sqlite3
from typing import Dict, Any, List, Optional
from smartapi_trader.utils.logger import logger


class InstitutionalIntelStorage:
    """Dedicated SQLite store for institutional footprint events, EOD exchange data, and outcomes."""

    def __init__(self, db_path: str = "data/institutional_intel.db"):
        self.db_path = db_path
        os.makedirs(os.path.dirname(os.path.abspath(self.db_path)), exist_ok=True)
        self._init_db()

    def _get_connection(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, check_same_thread=False, timeout=15.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode = WAL;")
        conn.execute("PRAGMA synchronous = NORMAL;")
        return conn

    def _init_db(self):
        with self._get_connection() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS eod_participant_oi (
                    trade_date TEXT NOT NULL,
                    participant_type TEXT NOT NULL,
                    fut_idx_long INTEGER DEFAULT 0,
                    fut_idx_short INTEGER DEFAULT 0,
                    fut_stk_long INTEGER DEFAULT 0,
                    fut_stk_short INTEGER DEFAULT 0,
                    opt_idx_call_long INTEGER DEFAULT 0,
                    opt_idx_call_short INTEGER DEFAULT 0,
                    opt_idx_put_long INTEGER DEFAULT 0,
                    opt_idx_put_short INTEGER DEFAULT 0,
                    net_idx_fut_delta INTEGER DEFAULT 0,
                    source_url TEXT DEFAULT '',
                    ingested_at TEXT DEFAULT '',
                    PRIMARY KEY (trade_date, participant_type)
                );
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS eod_institutional_equity (
                    trade_date TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    delivery_pct REAL DEFAULT 0.0,
                    delivery_qty INTEGER DEFAULT 0,
                    turnover_cr REAL DEFAULT 0.0,
                    bulk_block_net_qty INTEGER DEFAULT 0,
                    bulk_block_avg_price REAL DEFAULT 0.0,
                    notable_clients_json TEXT DEFAULT '[]',
                    is_confirmed_accum INTEGER DEFAULT 0,
                    PRIMARY KEY (trade_date, symbol)
                );
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS corporate_filings (
                    filing_id TEXT PRIMARY KEY,
                    symbol TEXT NOT NULL,
                    published_at TEXT NOT NULL,
                    category TEXT DEFAULT 'OTHER',
                    headline TEXT NOT NULL,
                    event_risk_severity TEXT DEFAULT 'LOW',
                    raw_link TEXT DEFAULT ''
                );
            """)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_filings_sym_time ON corporate_filings(symbol, published_at);")
            conn.execute("""
                CREATE TABLE IF NOT EXISTS footprint_events (
                    event_id TEXT PRIMARY KEY,
                    timestamp_ist TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    asset_class TEXT NOT NULL,
                    regime TEXT NOT NULL,
                    direction TEXT NOT NULL,
                    ifs_score REAL NOT NULL,
                    vpin_pct REAL DEFAULT 0.0,
                    cvd_zscore REAL DEFAULT 0.0,
                    fut_oi_delta_z REAL DEFAULT 0.0,
                    l2_absorb_ratio REAL DEFAULT 0.0,
                    data_integrity_ok INTEGER NOT NULL,
                    evidence_tags_json TEXT NOT NULL,
                    ai_decision TEXT DEFAULT 'NOT_CALLED',
                    ai_confidence REAL DEFAULT 0.0,
                    was_traded INTEGER DEFAULT 0,
                    rejection_reason TEXT DEFAULT ''
                );
            """)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_fp_sym_ts ON footprint_events(symbol, timestamp_ist);")
            conn.execute("""
                CREATE TABLE IF NOT EXISTS signal_outcomes (
                    event_id TEXT PRIMARY KEY REFERENCES footprint_events(event_id),
                    ref_spot_price REAL NOT NULL,
                    ret_15m_pct REAL,
                    ret_60m_pct REAL,
                    ret_eod_pct REAL,
                    ret_3d_pct REAL,
                    mfe_60m_pct REAL,
                    mae_60m_pct REAL,
                    realized_net_r REAL,
                    outcome_status TEXT DEFAULT 'PENDING'
                );
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS ai_filter_decisions (
                    decision_id TEXT PRIMARY KEY,
                    timestamp_ist TEXT NOT NULL,
                    prompt_version TEXT NOT NULL,
                    model TEXT NOT NULL,
                    input_json TEXT NOT NULL,
                    output_json TEXT NOT NULL
                );
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS ab_paper_trades (
                    trade_id TEXT PRIMARY KEY,
                    portfolio_type TEXT NOT NULL, -- 'RULES_ONLY' or 'RULES_PLUS_AI'
                    symbol TEXT NOT NULL,
                    net_pnl REAL NOT NULL,
                    net_r REAL NOT NULL,
                    was_rejected_by_ai INTEGER DEFAULT 0,
                    created_at TEXT NOT NULL
                );
            """)

    def save_participant_oi(self, rows: List[Dict[str, Any]]):
        if not rows:
            return
        with self._get_connection() as conn:
            for r in rows:
                conn.execute("""
                    INSERT OR REPLACE INTO eod_participant_oi (
                        trade_date, participant_type, fut_idx_long, fut_idx_short,
                        fut_stk_long, fut_stk_short, opt_idx_call_long, opt_idx_call_short,
                        opt_idx_put_long, opt_idx_put_short, net_idx_fut_delta, source_url, ingested_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, (
                    r["trade_date"], r["participant_type"],
                    int(r.get("fut_idx_long", 0)), int(r.get("fut_idx_short", 0)),
                    int(r.get("fut_stk_long", 0)), int(r.get("fut_stk_short", 0)),
                    int(r.get("opt_idx_call_long", 0)), int(r.get("opt_idx_call_short", 0)),
                    int(r.get("opt_idx_put_long", 0)), int(r.get("opt_idx_put_short", 0)),
                    int(r.get("net_idx_fut_delta", 0)), r.get("source_url", ""), r.get("ingested_at", "")
                ))

    def save_eod_equity(self, rows: List[Dict[str, Any]]):
        if not rows:
            return
        with self._get_connection() as conn:
            for r in rows:
                conn.execute("""
                    INSERT OR REPLACE INTO eod_institutional_equity (
                        trade_date, symbol, delivery_pct, delivery_qty, turnover_cr,
                        bulk_block_net_qty, bulk_block_avg_price, notable_clients_json, is_confirmed_accum
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, (
                    r["trade_date"], r["symbol"].upper(),
                    float(r.get("delivery_pct", 0.0)), int(r.get("delivery_qty", 0)),
                    float(r.get("turnover_cr", 0.0)), int(r.get("bulk_block_net_qty", 0)),
                    float(r.get("bulk_block_avg_price", 0.0)),
                    json.dumps(r.get("notable_clients", [])),
                    1 if r.get("is_confirmed_accum") else 0
                ))

    def save_corporate_filings(self, filings: List[Dict[str, Any]]):
        if not filings:
            return
        with self._get_connection() as conn:
            for f in filings:
                conn.execute("""
                    INSERT OR IGNORE INTO corporate_filings (
                        filing_id, symbol, published_at, category, headline, event_risk_severity, raw_link
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """, (
                    f["filing_id"], f["symbol"].upper(), f["published_at"],
                    f.get("category", "OTHER"), f["headline"],
                    f.get("event_risk_severity", "LOW"), f.get("raw_link", "")
                ))

    def get_recent_filings(self, symbol: str, limit: int = 10) -> List[Dict[str, Any]]:
        with self._get_connection() as conn:
            cur = conn.cursor()
            cur.execute("""
                SELECT * FROM corporate_filings
                WHERE symbol = ?
                ORDER BY published_at DESC LIMIT ?
            """, (symbol.upper(), int(limit)))
            return [dict(r) for r in cur.fetchall()]

    def save_footprint_event(self, ev: Dict[str, Any], ref_spot_price: float = 0.0):
        with self._get_connection() as conn:
            conn.execute("""
                INSERT OR REPLACE INTO footprint_events (
                    event_id, timestamp_ist, symbol, asset_class, regime, direction,
                    ifs_score, vpin_pct, cvd_zscore, fut_oi_delta_z, l2_absorb_ratio,
                    data_integrity_ok, evidence_tags_json, ai_decision, ai_confidence,
                    was_traded, rejection_reason
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                ev["event_id"], ev["timestamp_ist"], ev["symbol"].upper(),
                ev.get("asset_class", "STOCK_EQ"), ev.get("regime", "UNKNOWN"),
                ev.get("direction", "BULLISH"), float(ev.get("ifs_score", 0.0)),
                float(ev.get("vpin_pct", 0.0)), float(ev.get("cvd_zscore", 0.0)),
                float(ev.get("fut_oi_delta_z", 0.0)), float(ev.get("l2_absorb_ratio", 0.0)),
                1 if ev.get("data_integrity_ok", True) else 0,
                json.dumps(ev.get("evidence_tags", [])),
                ev.get("ai_decision", "NOT_CALLED"), float(ev.get("ai_confidence", 0.0)),
                1 if ev.get("was_traded") else 0, ev.get("rejection_reason", "")
            ))
            if ref_spot_price > 0:
                conn.execute("""
                    INSERT OR IGNORE INTO signal_outcomes (event_id, ref_spot_price, outcome_status)
                    VALUES (?, ?, 'PENDING')
                """, (ev["event_id"], float(ref_spot_price)))

    def update_signal_outcome(self, event_id: str, updates: Dict[str, Any]):
        if not updates:
            return
        allowed = {"ret_15m_pct", "ret_60m_pct", "ret_eod_pct", "ret_3d_pct", "mfe_60m_pct", "mae_60m_pct", "realized_net_r", "outcome_status"}
        fields = [f"{k} = ?" for k in updates.keys() if k in allowed]
        if not fields:
            return
        vals = [updates[k] for k in updates.keys() if k in allowed] + [event_id]
        with self._get_connection() as conn:
            conn.execute(f"UPDATE signal_outcomes SET {', '.join(fields)} WHERE event_id = ?", vals)

    def get_tag_performance_stats(self, min_samples: int = 5) -> Dict[str, Dict[str, Any]]:
        """Computes empirical hit-rate and average 60m return per EvidenceTag."""
        stats: Dict[str, List[float]] = {}
        with self._get_connection() as conn:
            cur = conn.cursor()
            cur.execute("""
                SELECT f.direction, f.evidence_tags_json, o.ret_60m_pct
                FROM footprint_events f
                JOIN signal_outcomes o ON f.event_id = o.event_id
                WHERE o.ret_60m_pct IS NOT NULL
            """)
            for row in cur.fetchall():
                try:
                    tags = json.loads(row["evidence_tags_json"] or "[]")
                    ret = float(row["ret_60m_pct"])
                    dir_mult = 1.0 if row["direction"] == "BULLISH" else -1.0
                    signed_ret = ret * dir_mult
                    for t in tags:
                        stats.setdefault(t, []).append(signed_ret)
                except Exception:
                    continue

        summary: Dict[str, Dict[str, Any]] = {}
        for tag, rets in stats.items():
            if len(rets) >= min_samples:
                wins = sum(1 for r in rets if r > 0)
                summary[tag] = {
                    "samples": len(rets),
                    "hit_rate_pct": round((wins / len(rets)) * 100.0, 1),
                    "avg_signed_ret_60m_pct": round(sum(rets) / len(rets), 3)
                }
        return summary

    def save_ai_filter_decision(self, decision_id: str, timestamp_ist: str, prompt_version: str, model: str, input_json: str, output_json: str):
        with self._get_connection() as conn:
            conn.execute("""
                INSERT OR REPLACE INTO ai_filter_decisions (decision_id, timestamp_ist, prompt_version, model, input_json, output_json)
                VALUES (?, ?, ?, ?, ?, ?)
            """, (decision_id, timestamp_ist, prompt_version, model, input_json, output_json))

    def record_ab_paper_trade(self, trade_id: str, portfolio_type: str, symbol: str, net_pnl: float, net_r: float, was_rejected_by_ai: bool = False, created_at: str = ""):
        with self._get_connection() as conn:
            conn.execute("""
                INSERT OR REPLACE INTO ab_paper_trades (trade_id, portfolio_type, symbol, net_pnl, net_r, was_rejected_by_ai, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
            """, (trade_id, portfolio_type, symbol.upper(), float(net_pnl), float(net_r), 1 if was_rejected_by_ai else 0, created_at))

    def get_ai_ab_comparison(self) -> Dict[str, Any]:
        """Compares RULES_ONLY vs RULES_PLUS_AI expectancy after costs."""
        res: Dict[str, Any] = {}
        with self._get_connection() as conn:
            cur = conn.cursor()
            for ptype in ("RULES_ONLY", "RULES_PLUS_AI"):
                cur.execute("SELECT COUNT(*), COALESCE(SUM(net_pnl), 0), COALESCE(AVG(net_r), 0) FROM ab_paper_trades WHERE portfolio_type = ?", (ptype,))
                cnt, tot_pnl, avg_r = cur.fetchone()
                res[ptype] = {"trades": int(cnt), "net_pnl": round(float(tot_pnl), 2), "avg_net_r": round(float(avg_r), 3)}
        return res

