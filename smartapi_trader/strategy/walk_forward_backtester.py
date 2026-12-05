"""
Chronological, Zero-Look-Ahead Walk-Forward Backtester.
Evaluates equity strategies with Budget 2026 statutory charges and slippage
across rolling In-Sample / Out-of-Sample folds.
"""

import math
from typing import Dict, Any, List, Callable, Optional
from smartapi_trader.utils.charges import calculate_equity_charges


class WalkForwardBacktester:
    """Chronological bar-by-bar simulator with realistic Indian statutory costs."""

    def __init__(
        self,
        initial_capital: float = 100000.0,
        risk_per_trade: float = 0.01,
        slippage_pct: float = 0.0004,
        is_intraday: bool = True
    ):
        self.initial_capital = initial_capital
        self.risk_per_trade = risk_per_trade
        self.slippage_pct = slippage_pct
        self.is_intraday = is_intraday

    def run_fold(
        self,
        bars: List[Dict[str, Any]],
        signal_fn: Callable[[List[Dict[str, Any]]], Optional[Dict[str, Any]]]
    ) -> Dict[str, Any]:
        """Runs a strictly chronological simulation over `bars`."""
        capital = self.initial_capital
        peak = capital
        max_dd_pct = 0.0
        trades: List[Dict[str, Any]] = []
        active_pos: Optional[Dict[str, Any]] = None

        for i in range(15, len(bars)):
            bar = bars[i]
            hi = float(bar["high"])
            lo = float(bar["low"])
            cl = float(bar["close"])

            if active_pos is not None:
                exit_p = None
                reason = ""
                if active_pos["direction"] == "LONG":
                    if lo <= active_pos["stop_loss"]:
                        exit_p = active_pos["stop_loss"] * (1.0 - self.slippage_pct)
                        reason = "STOP_LOSS"
                    elif hi >= active_pos["target_1"]:
                        exit_p = active_pos["target_1"] * (1.0 - self.slippage_pct)
                        reason = "TARGET_1"
                else:
                    if hi >= active_pos["stop_loss"]:
                        exit_p = active_pos["stop_loss"] * (1.0 + self.slippage_pct)
                        reason = "STOP_LOSS"
                    elif lo <= active_pos["target_1"]:
                        exit_p = active_pos["target_1"] * (1.0 + self.slippage_pct)
                        reason = "TARGET_1"

                if exit_p is not None or (i == len(bars) - 1):
                    if exit_p is None:
                        exit_p = cl
                        reason = "EOD_CLOSE"
                    qty = active_pos["qty"]
                    ep = active_pos["entry_price"]
                    raw_pnl = (exit_p - ep) * qty if active_pos["direction"] == "LONG" else (ep - exit_p) * qty
                    charges = calculate_equity_charges(ep, exit_p, qty, is_intraday=self.is_intraday)
                    net_pnl = round(raw_pnl - charges["total_charges"], 2)
                    capital = round(capital + net_pnl, 2)
                    peak = max(peak, capital)
                    dd = ((peak - capital) / peak) * 100.0 if peak > 0 else 0.0
                    max_dd_pct = max(max_dd_pct, dd)
                    trades.append({
                        "direction": active_pos["direction"],
                        "entry_price": round(ep, 2),
                        "exit_price": round(exit_p, 2),
                        "qty": qty,
                        "gross_pnl": round(raw_pnl, 2),
                        "charges": charges["total_charges"],
                        "net_pnl": net_pnl,
                        "reason": reason
                    })
                    active_pos = None
                continue

            sig = signal_fn(bars[: i + 1])
            if sig is not None:
                ep = float(sig["entry_price"]) * (1.0 + self.slippage_pct if sig["direction"] == "LONG" else 1.0 - self.slippage_pct)
                sl = float(sig["stop_loss"])
                risk_ps = abs(ep - sl)
                if risk_ps > 0:
                    qty = max(1, int((capital * self.risk_per_trade) / risk_ps))
                    active_pos = {
                        "direction": sig["direction"],
                        "entry_price": ep,
                        "stop_loss": sl,
                        "target_1": float(sig["target_1"]),
                        "qty": qty
                    }

        wins = [t["net_pnl"] for t in trades if t["net_pnl"] > 0]
        losses = [abs(t["net_pnl"]) for t in trades if t["net_pnl"] <= 0]
        gross_win = sum(wins)
        gross_loss = sum(losses)
        pf = round(gross_win / gross_loss, 2) if gross_loss > 0 else (99.0 if gross_win > 0 else 0.0)
        wr = round((len(wins) / len(trades)) * 100.0, 1) if trades else 0.0
        rets = [t["net_pnl"] / self.initial_capital for t in trades]
        mean_r = sum(rets) / len(rets) if rets else 0.0
        std_r = math.sqrt(sum((r - mean_r) ** 2 for r in rets) / len(rets)) if len(rets) > 1 else 0.0
        sharpe = round((mean_r / std_r) * math.sqrt(252), 2) if std_r > 0 else 0.0

        return {
            "total_trades": len(trades),
            "win_rate_pct": wr,
            "net_pnl": round(capital - self.initial_capital, 2),
            "final_capital": capital,
            "profit_factor": pf,
            "max_drawdown_pct": round(max_dd_pct, 2),
            "sharpe_ratio": sharpe,
            "trades": trades
        }

