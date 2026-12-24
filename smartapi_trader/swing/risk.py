"""
Separate Risk Management, Fixed-Fractional Position Sizing & Statutory Cost Calculator
for NSE Equity Delivery (CNC) Swing Trading.

Delivery statutory rates (verified 2026):
- STT: 0.1% on buy + 0.1% on sell
- Stamp Duty: 0.015% on buy only
- NSE Exchange Transaction Charge: 0.00307% on buy + sell turnover
- SEBI Turnover Fee: 0.0001% (₹10/crore) on buy + sell turnover
- NSE IPFT: 0.0000001% (₹0.01/crore) on buy + sell turnover
- GST: 18% on (brokerage + exchange txn + SEBI fee)
- DP Charges (sell-side): ₹15.93 default (incl. 18% GST) per scrip sold
"""

import math
from typing import Any, Dict, List, Optional, Tuple


def calculate_delivery_charges(
    buy_price: float,
    sell_price: float,
    qty: int,
    brokerage_per_order: float = 0.0,
    dp_charge_sell: float = 15.93,
) -> Dict[str, float]:
    """Calculates exact round-trip NSE CNC equity delivery statutory charges."""
    if buy_price <= 0 or sell_price <= 0 or qty <= 0:
        return {"total": 0.0, "stt": 0.0, "stamp_duty": 0.0, "exchange_txn": 0.0, "sebi": 0.0, "gst": 0.0, "dp": 0.0, "brokerage": 0.0}

    buy_val = buy_price * qty
    sell_val = sell_price * qty
    turnover = buy_val + sell_val

    brokerage = brokerage_per_order * 2.0
    stt = round((buy_val * 0.001) + (sell_val * 0.001), 2)
    stamp_duty = round(buy_val * 0.00015, 2)
    exch_txn = round(turnover * 0.0000307, 2)
    sebi = round(turnover * 0.000001, 2)
    gst = round((brokerage + exch_txn + sebi) * 0.18, 2)
    dp = round(dp_charge_sell, 2)
    total = round(brokerage + stt + stamp_duty + exch_txn + sebi + gst + dp, 2)

    return {
        "total": total,
        "brokerage": round(brokerage, 2),
        "stt": stt,
        "stamp_duty": stamp_duty,
        "exchange_txn": exch_txn,
        "sebi": sebi,
        "gst": gst,
        "dp": dp,
        "cost_pct": round((total / max(1.0, buy_val)) * 100.0, 3),
    }


class SwingRiskManager:
    """
    Deterministic swing trading risk engine. Completely independent of options RiskManager.
    Enforces fixed-fractional sizing, max position %, sector cap, portfolio heat cap,
    R:R floor, earnings-gap caution halving, and RISK_OFF regime blocking.
    """

    def __init__(self, settings: Optional[Dict[str, Any]] = None):
        self.cfg = dict(settings or {})

    def update_settings(self, settings: Dict[str, Any]) -> None:
        self.cfg = dict(settings or {})

    def size_and_validate(
        self,
        symbol: str,
        sector: str,
        buy_price: float,
        stop_loss: float,
        target_1: float,
        market_regime: str,
        earnings_risk: str = "LOW",
        open_positions: Optional[List[Dict[str, Any]]] = None,
        for_live_execution: bool = False,
    ) -> Tuple[bool, Dict[str, Any], List[str]]:
        capital = float(self.cfg.get("capital", 200000.0) or 0.0)
        risk_pct = float(self.cfg.get("risk_per_trade_pct", 1.0) or 1.0)
        max_open = int(self.cfg.get("max_open_positions", 5) or 5)
        max_pos_pct = float(self.cfg.get("max_position_pct", 25.0) or 25.0)
        max_sector = int(self.cfg.get("max_sector_positions", 2) or 2)
        max_heat_pct = float(self.cfg.get("max_portfolio_heat_pct", 5.0) or 5.0)
        min_rr = float(self.cfg.get("min_rr", 2.0) or 2.0)
        brok = float(self.cfg.get("brokerage_per_order", 0.0) or 0.0)
        dp = float(self.cfg.get("dp_charge_sell", 15.93) or 15.93)

        reasons: List[str] = []
        warnings: List[str] = []
        open_pos = open_positions or []

        if capital <= 0 or buy_price <= 0 or stop_loss <= 0 or stop_loss >= buy_price:
            return False, {"qty": 0, "risk_amount": 0.0, "position_value": 0.0, "rr_ratio": 0.0}, [
                "Invalid swing price/stop-loss geometry (require stop_loss < buy_price)"
            ]

        risk_per_share = round(buy_price - stop_loss, 2)
        sl_pct = round((risk_per_share / buy_price) * 100.0, 2)
        reward_per_share = max(0.0, target_1 - buy_price)
        rr_ratio = round(reward_per_share / risk_per_share, 2) if risk_per_share > 0 else 0.0

        if rr_ratio < min_rr:
            reasons.append(f"R:R {rr_ratio:.2f} below minimum {min_rr:.2f}")
        if sl_pct > 10.0:
            reasons.append(f"Stop-loss {sl_pct:.2f}% exceeds 10.0% swing cap")

        # Earnings gap & regime risk sizing adjustment (monotonic reduction only)
        size_mult = 1.0
        if str(earnings_risk).upper() == "HIGH":
            msg = "Earnings within 5 days — high overnight gap risk"
            if for_live_execution:
                reasons.append(msg)
            else:
                warnings.append(msg + " (alert size halved)")
                size_mult *= 0.5
        elif str(earnings_risk).upper() == "CAUTION":
            warnings.append("Upcoming results within 12 days (size halved)")
            size_mult *= 0.5

        reg = str(market_regime or "").upper()
        if reg == "RISK_OFF":
            msg = "NIFTY below 200-DMA (RISK_OFF regime)"
            if for_live_execution:
                reasons.append(msg)
            else:
                warnings.append(msg + " — defensive alert only (size halved)")
                size_mult *= 0.5
        elif reg == "CAUTIOUS":
            warnings.append("NIFTY between 50-DMA & 200-DMA (CAUTIOUS — size 0.75x)")
            size_mult *= 0.75

        max_risk_budget = capital * (risk_pct / 100.0) * size_mult
        max_pos_budget = capital * (max_pos_pct / 100.0) * size_mult
        qty_risk = math.floor(max_risk_budget / risk_per_share)
        qty_cap = math.floor(max_pos_budget / buy_price)
        qty = max(0, min(qty_risk, qty_cap))

        if qty < 1:
            reasons.append(f"Position size < 1 share (risk budget ₹{max_risk_budget:,.0f}, risk/sh ₹{risk_per_share:.2f})")

        # Portfolio constraints
        if any(str(p.get("symbol", "")).upper() == symbol.upper() for p in open_pos):
            reasons.append(f"Already holding open swing position in {symbol}")
        if len(open_pos) >= max_open:
            reasons.append(f"Max open swing positions reached ({len(open_pos)}/{max_open})")
        sec_cnt = sum(1 for p in open_pos if str(p.get("sector", "")).lower() == str(sector).lower())
        if sec_cnt >= max_sector:
            reasons.append(f"Sector cap reached for {sector} ({sec_cnt}/{max_sector})")

        existing_heat = sum(float(p.get("risk_amount") or 0.0) for p in open_pos)
        new_risk = round(qty * risk_per_share, 2)
        total_heat_pct = ((existing_heat + new_risk) / capital) * 100.0 if capital > 0 else 0.0
        if total_heat_pct > max_heat_pct:
            reasons.append(f"Portfolio heat {total_heat_pct:.2f}% exceeds limit {max_heat_pct:.2f}%")

        pos_val = round(qty * buy_price, 2)
        charges = calculate_delivery_charges(buy_price, target_1 if target_1 > 0 else buy_price, qty, brokerage_per_order=brok, dp_charge_sell=dp)

        sizing = {
            "qty": qty,
            "risk_per_share": risk_per_share,
            "stop_loss_pct": sl_pct,
            "rr_ratio": rr_ratio,
            "position_value": pos_val,
            "risk_amount": new_risk,
            "risk_pct_of_capital": round((new_risk / capital) * 100.0, 2) if capital > 0 else 0.0,
            "portfolio_heat_pct": round(total_heat_pct, 2),
            "size_multiplier": round(size_mult, 2),
            "delivery_cost_est": charges["total"],
            "delivery_cost_pct": charges.get("cost_pct", 0.0),
            "warnings": warnings,
        }
        return len(reasons) == 0, sizing, reasons
