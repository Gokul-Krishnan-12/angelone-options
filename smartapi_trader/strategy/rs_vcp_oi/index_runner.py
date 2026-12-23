"""
Causal RS-VCP-OI Strategy Adapter for NSE/BSE Index Options (NIFTY, BANKNIFTY, SENSEX).
Reuses the exact same causal RS-VCP-OI primitives as stock options, adapted for:
- Cash-settled indices (NO E-4 physical-settlement blackout; applies SEBI 0-DTE guard < 13:00 IST)
- Index Futures (FUTIDX) volume for ToD RVOL (spot index ticks carry no exchange volume)
- 45m max hold / 30m stall stop / -25% hard SL / +1.0R ATR trail / 15:10 IST EOD exit
- Shadow/logged decisions stored in `rs_vcp_oi_decisions` with mode='INDEX_PAPER' / 'INDEX_LIVE'
"""

from datetime import datetime, time as dt_time
from typing import Any, Dict, List, Optional, Tuple

from smartapi_trader.strategy.rs_vcp_oi.quant_features import (
    compute_atr,
    compute_bbw_compression,
    compute_tod_rvol,
    detect_causal_zones_and_fvg,
    classify_market_regime,
)
from smartapi_trader.strategy.rs_vcp_oi.option_selector import OptionCandidate, select_option_contract
from smartapi_trader.strategy.rs_vcp_oi.shadow_runner import RSVCPShadowRunner
from smartapi_trader.utils.tz import now_ist, IST
from smartapi_trader.utils.logger import logger


def evaluate_index_rs_vcp_oi(
    index_symbol: str,
    completed_ohlc: List[Tuple[float, float, float, float]],
    vwap: float,
    orb_high: float,
    orb_low: float,
    ema9: float,
    ema21: float,
    option_candidates: List[OptionCandidate],
    futures_volume: float = 0.0,
    historical_fut_slot_vols: Optional[List[float]] = None,
    min_rvol: float = 1.25,
    india_vix: Optional[float] = None,
    whipsaw_crosses: int = 0,
    is_event_day: bool = False,
    now_dt: Optional[datetime] = None,
    require_futures_volume: bool = True,
    mode: str = "INDEX_PAPER",
    shadow_db_path: str = "data/stock_options.db",
    enforce_shadow_log: bool = True,
) -> Tuple[Optional[Dict[str, Any]], List[str]]:
    """
    Evaluates causal RS-VCP-OI setup for NIFTY / BANKNIFTY / SENSEX.
    Never uses raw ORB; requires TRENDING regime + (VCP_ORB or fresh zone/FVG PULLBACK)
    + SEBI 0-DTE morning guard + friction-adjusted option selection (spread <= 1.0%, 3x friction).
    """
    cur_ist = now_dt or now_ist()
    t = cur_ist.time()
    in_morning = dt_time(9, 30) <= t <= dt_time(10, 30)
    in_afternoon = dt_time(13, 30) <= t <= dt_time(15, 0)
    if not (in_morning or in_afternoon):
        return None, [f"Outside RS-VCP-OI windows ({t.strftime('%H:%M')} IST)"]

    if len(completed_ohlc) < 6 or vwap <= 0:
        return None, ["Insufficient completed bars or invalid VWAP"]

    spot = completed_ohlc[-1][3]
    ema_slope_pct = ((ema9 - ema21) / ema21) * 100.0 if ema21 > 0 else 0.0
    reg = classify_market_regime(spot, vwap, ema_slope_pct, india_vix, whipsaw_crosses, is_event_day)
    if not reg["allow_entries"]:
        return None, [f"Regime gate blocked: {reg['regime']}"]

    if require_futures_volume:
        rvol = compute_tod_rvol(futures_volume, historical_fut_slot_vols or [])
        if rvol < min_rvol:
            return None, [f"FUTIDX ToD RVOL {rvol:.2f} < {min_rvol:.2f}"]
    else:
        rvol = 0.0

    direction = "CE" if reg["direction"] == "BULLISH" else "PE"
    atr = compute_atr(completed_ohlc[-20:], period=14)
    if atr <= 0:
        return None, ["Invalid ATR"]

    bbw = compute_bbw_compression([b[3] for b in completed_ohlc[-60:]])
    zones = detect_causal_zones_and_fvg(completed_ohlc[-40:], atr)
    last_o, last_h, last_l, last_c = completed_ohlc[-1]

    setup_type = None
    invalidation = 0.0
    if direction == "CE":
        if last_c > orb_high and last_c > vwap and bbw.get("valid") and bbw.get("bbw_percentile", 1.0) <= 0.30:
            setup_type = "INDEX_VCP_ORB"
            invalidation = max(vwap, orb_high - 0.35 * atr)
        elif last_c > vwap and (zones["fresh_demand"] or zones["bullish_fvg"]):
            z = zones["fresh_demand"] or zones["bullish_fvg"]
            zl, zh = z.get("low", z.get("bottom", vwap)), z.get("high", z.get("top", vwap))
            if zl <= last_l <= zh + 0.3 * atr and last_c > last_o:
                setup_type = "INDEX_PULLBACK"
                invalidation = min(vwap, zl)
    else:
        if last_c < orb_low and last_c < vwap and bbw.get("valid") and bbw.get("bbw_percentile", 1.0) <= 0.30:
            setup_type = "INDEX_VCP_ORB"
            invalidation = min(vwap, orb_low + 0.35 * atr)
        elif last_c < vwap and (zones["fresh_supply"] or zones["bearish_fvg"]):
            z = zones["fresh_supply"] or zones["bearish_fvg"]
            zl, zh = z.get("low", z.get("bottom", vwap)), z.get("high", z.get("top", vwap))
            if zl - 0.3 * atr <= last_h <= zh and last_c < last_o:
                setup_type = "INDEX_PULLBACK"
                invalidation = max(vwap, zh)

    if setup_type is None:
        return None, ["No causal VCP_ORB or fresh pullback setup"]

    # Cash-settled indices: filter SEBI 0-DTE morning guard (block DTE==0 before 13:00 IST)
    eligible_opts = [
        c for c in option_candidates
        if not (c.dte_days == 0 and t < dt_time(13, 0))
    ]
    if not eligible_opts:
        return None, ["SEBI 0-DTE morning guard: no eligible non-0DTE contract before 13:00 IST"]

    # Use min_dte_days=0 (indices are cash-settled; no E-4 physical settlement margin)
    selected, rej = select_option_contract(
        candidates=eligible_opts,
        spot=spot,
        option_type=direction,
        expected_underlying_move=atr * 1.5,
        max_hold_mins=45.0,
        min_dte_days=0,
        max_spread_pct=1.0,
        trade_date=cur_ist.strftime("%Y-%m-%d"),
    )
    if selected is None:
        return None, rej or ["No index option passed liquidity/friction gate"]

    entry_p = float(selected["ask"])
    sl_p = round(max(0.05, entry_p * 0.75), 2)
    tp_p = round(entry_p * 1.50, 2)

    if enforce_shadow_log:
        runner = RSVCPShadowRunner(db_path=shadow_db_path)
        runner.evaluate_and_log(
            mode=mode,
            candidate={"symbol": index_symbol.upper()},
            params={
                "symbol": selected["tradingsymbol"],
                "underlying": index_symbol.upper(),
                "option_type": direction,
                "lot_size": selected["lot_size"],
                "entry_price": entry_p,
                "target_1": tp_p,
                "expiry": selected["expiry"],
            },
            bid_price=selected["bid"],
            ask_price=selected["ask"],
            enforce=False,
            min_dte_days=0,
            now_dt=cur_ist,
        )

    return {
        "underlying": index_symbol.upper(),
        "direction": direction,
        "setup_type": setup_type,
        "regime": reg["regime"],
        "futures_rvol": rvol,
        "option": selected,
        "entry_price": entry_p,
        "stop_loss": sl_p,
        "target_1": tp_p,
        "underlying_invalidation": round(invalidation, 2),
        "max_hold_mins": 45.0,
        "time_stop_mins": 30.0,
    }, []


def _ema_series(values: List[float], period: int) -> float:
    """Computes causal EMA over a sequence of floats."""
    if not values:
        return 0.0
    k = 2.0 / (period + 1.0)
    ema = values[0]
    for v in values[1:]:
        ema = (v * k) + (ema * (1.0 - k))
    return ema


class IndexRSVCPShadowBridge:
    """
    Event-bus listener that evaluates causal RS-VCP-OI on closed 3m index spot bars
    paired with companion FUTIDX real volume. Runs strictly in shadow PAPER mode
    (never places real orders or enables legacy ILSME live execution).
    """

    def __init__(
        self,
        symbols_config: Optional[Dict[str, Any]] = None,
        instrument_loader: Optional[Any] = None,
        auth_manager: Optional[Any] = None,
        shadow_db_path: str = "data/stock_options.db",
        mode: str = "INDEX_PAPER",
    ):
        indices_cfg = (symbols_config or {}).get("indices", {})
        self.spot_token_to_index: Dict[str, str] = {}
        for idx_name, info in indices_cfg.items():
            tok = str(info.get("spot_token", "") or "").strip()
            if tok and info.get("is_active", True):
                self.spot_token_to_index[tok] = idx_name.upper()
        self.fut_token_to_index: Dict[str, str] = {}
        self.instrument_loader = instrument_loader
        self.auth_manager = auth_manager
        self.shadow_db_path = shadow_db_path
        self.mode = mode.upper()

        self._session_date: Dict[str, str] = {}
        self._spot_bars: Dict[str, List[Tuple[float, float, float, float]]] = {}
        self._orb_high: Dict[str, float] = {}
        self._orb_low: Dict[str, float] = {}
        self._vwap_sides: Dict[str, List[int]] = {}
        self._fut_slot_vols_today: Dict[str, Dict[str, float]] = {}
        self._fut_slot_vols_hist: Dict[str, Dict[str, List[float]]] = {}
        self._last_signal_slot: Dict[str, str] = {}
        self.last_status: Dict[str, str] = {}
        self.eval_count: int = 0
        self.signal_count: int = 0

    def register_future_token(self, index_symbol: str, fut_token: str) -> None:
        tok = str(fut_token or "").strip()
        sym = str(index_symbol or "").upper().strip()
        if sym and tok:
            self.fut_token_to_index[tok] = sym

    def _rollover_if_needed(self, idx: str, date_key: str) -> None:
        prev_date = self._session_date.get(idx)
        if prev_date == date_key:
            return
        if prev_date is not None:
            today_slots = self._fut_slot_vols_today.get(idx, {})
            hist = self._fut_slot_vols_hist.setdefault(idx, {})
            for slot, vol in today_slots.items():
                if vol > 0:
                    arr = hist.setdefault(slot, [])
                    arr.append(float(vol))
                    if len(arr) > 20:
                        arr.pop(0)
        self._session_date[idx] = date_key
        self._spot_bars[idx] = []
        self._orb_high[idx] = 0.0
        self._orb_low[idx] = float("inf")
        self._vwap_sides[idx] = []
        self._fut_slot_vols_today[idx] = {}
        self._last_signal_slot[idx] = ""

    def _parse_bar_dt(self, event: Any) -> datetime:
        raw = getattr(event, "bar_start_time", "") or ""
        if raw:
            try:
                dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
                return dt.astimezone(IST) if dt.tzinfo else dt.replace(tzinfo=IST)
            except Exception:
                pass
        return now_ist()

    async def on_bar(self, event: Any) -> Optional[Dict[str, Any]]:
        if not getattr(event, "is_closed", False):
            return None
        if getattr(event, "timeframe", "") != "3m":
            return None

        tok = str(getattr(event, "token", "") or "").strip()
        bar_dt = self._parse_bar_dt(event)
        if bar_dt.time() < dt_time(9, 15):
            return None
        date_key = bar_dt.strftime("%Y-%m-%d")
        slot_key = bar_dt.strftime("%H:%M")

        if tok in self.fut_token_to_index:
            idx = self.fut_token_to_index[tok]
            self._rollover_if_needed(idx, date_key)
            vol = float(getattr(event, "volume", 0) or 0.0)
            if vol > 0:
                self._fut_slot_vols_today[idx][slot_key] = vol
            return None

        idx = self.spot_token_to_index.get(tok)
        if not idx:
            return None

        self._rollover_if_needed(idx, date_key)
        o = float(getattr(event, "open", 0.0) or 0.0)
        h = float(getattr(event, "high", 0.0) or 0.0)
        l = float(getattr(event, "low", 0.0) or 0.0)
        c = float(getattr(event, "close", 0.0) or 0.0)
        vwap = float(getattr(event, "vwap", 0.0) or 0.0)
        if min(o, h, l, c) <= 0:
            return None

        bars = self._spot_bars.setdefault(idx, [])
        bars.append((o, h, l, c))
        if len(bars) > 80:
            bars.pop(0)

        if dt_time(9, 15) <= bar_dt.time() < dt_time(9, 30):
            self._orb_high[idx] = max(self._orb_high.get(idx, 0.0), h)
            self._orb_low[idx] = min(self._orb_low.get(idx, float("inf")), l)
            self.last_status[idx] = "BUILDING_ORB"
            return None

        if vwap > 0:
            side = 1 if c >= vwap else -1
            sides = self._vwap_sides.setdefault(idx, [])
            sides.append(side)
            if len(sides) > 12:
                sides.pop(0)

        # Evaluate at most once per bar slot during valid windows
        if self._last_signal_slot.get(idx) == slot_key:
            return None
        self._last_signal_slot[idx] = slot_key

        orb_h = self._orb_high.get(idx, 0.0)
        orb_l = self._orb_low.get(idx, float("inf"))
        if orb_h <= 0 or orb_l == float("inf") or len(bars) < 6:
            self.last_status[idx] = "WARMUP"
            return None

        closes = [b[3] for b in bars]
        ema9 = _ema_series(closes[-25:], 9)
        ema21 = _ema_series(closes[-40:], 21)
        sides = self._vwap_sides.get(idx, [])
        whipsaw = sum(1 for i in range(1, len(sides)) if sides[i] != sides[i - 1])
        fut_vol = self._fut_slot_vols_today.get(idx, {}).get(slot_key, 0.0)
        hist_vols = self._fut_slot_vols_hist.get(idx, {}).get(slot_key, [])

        # Skip outside RS-VCP-OI windows before making any option-chain lookup
        t = bar_dt.time()
        if not ((dt_time(9, 30) <= t <= dt_time(10, 30)) or (dt_time(13, 30) <= t <= dt_time(15, 0))):
            self.last_status[idx] = "OUTSIDE_WINDOW"
            return None

        # Without real FUTIDX volume baseline yet, fail closed cleanly (no synthetic volume)
        if fut_vol <= 0 or not hist_vols:
            self.last_status[idx] = "AWAITING_FUTIDX_VOL_BASELINE"
            return None

        self.eval_count += 1
        # Shadow mode requires genuine live option quotes; skip gracefully if unavailable
        option_candidates = self._fetch_option_candidates(idx, c, bar_dt)
        if not option_candidates:
            self.last_status[idx] = "NO_LIVE_OPT_QUOTES"
            return None

        sig, reasons = evaluate_index_rs_vcp_oi(
            index_symbol=idx,
            completed_ohlc=bars,
            vwap=vwap,
            orb_high=orb_h,
            orb_low=orb_l,
            ema9=ema9,
            ema21=ema21,
            option_candidates=option_candidates,
            futures_volume=fut_vol,
            historical_fut_slot_vols=hist_vols,
            whipsaw_crosses=whipsaw,
            now_dt=bar_dt,
            require_futures_volume=True,
            mode=self.mode,
            shadow_db_path=self.shadow_db_path,
            enforce_shadow_log=True,
        )
        if sig:
            self.signal_count += 1
            self.last_status[idx] = f"SIGNAL:{sig['setup_type']}:{sig['direction']}"
            logger.info(
                f"[INDEX_RS_VCP_OI] [{self.mode}] {idx} {sig['setup_type']} {sig['direction']} -> "
                f"{sig['option']['tradingsymbol']} @ ask ₹{sig['entry_price']:.2f} "
                f"(FUT RVOL={sig['futures_rvol']:.2f}x, hold=45m/30m)"
            )
        else:
            self.last_status[idx] = reasons[0][:60] if reasons else "NO_SETUP"
        return sig

    def _fetch_option_candidates(self, idx: str, spot: float, bar_dt: datetime) -> List[OptionCandidate]:
        """Resolves ATM & 1-ITM CE/PE candidates only when genuine bid/ask quotes exist."""
        if not self.instrument_loader or not self.auth_manager or getattr(self.auth_manager, "is_simulated", True):
            return []
        try:
            getter = getattr(self.auth_manager, "get_option_chain_candidates", None)
            if callable(getter):
                return list(getter(idx, spot, bar_dt) or [])
        except Exception as e:
            logger.debug(f"[INDEX_RS_VCP_OI] Option candidate fetch skipped for {idx}: {e}")
        return []

    def get_status(self) -> Dict[str, Any]:
        return {
            "mode": self.mode,
            "tracked_indices": sorted(set(self.spot_token_to_index.values())),
            "futures_mapped": dict(self.fut_token_to_index),
            "eval_count": self.eval_count,
            "signal_count": self.signal_count,
            "status_by_index": dict(self.last_status),
        }
