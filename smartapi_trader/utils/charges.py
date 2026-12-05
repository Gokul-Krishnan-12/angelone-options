from typing import Dict, Any

def calculate_option_charges(
    entry_price: float,
    exit_price: float,
    quantity: int,
    exchange: str = "NSE",
    num_orders: int = 2
) -> Dict[str, float]:
    """
    Computes Angel One brokerage and statutory taxes for Indian Index/Stock Options (F&O)
    under Finance Act 2026 (effective April 1, 2026):
    1. Brokerage: ₹20 per executed order (default 2 orders = ₹40.00; 3 orders partial = ₹60; 4-leg spread = ₹80)
    2. STT (Securities Transaction Tax): 0.15% on Sell premium turnover
    3. Exchange Txn Charge: ~0.03553% on total premium turnover (NSE) or ~0.035% (BSE)
    4. SEBI Turnover Fee: ₹10 per crore (0.0001% on total turnover)
    5. Stamp Duty: 0.003% on Buy turnover
    6. GST: 18% on (Brokerage + Exchange Txn + SEBI)
    """
    qty = abs(quantity)
    buy_val = round(entry_price * qty, 2)
    sell_val = round(exit_price * qty, 2)
    total_turnover = round(buy_val + sell_val, 2)

    # 1. Flat Angel One Brokerage: ₹20/order
    orders = num_orders if exit_price > 0 else 1
    brokerage = round(20.0 * orders, 2)

    # 2. STT: 0.15% on sell side (Finance Act 2026)
    stt = round(sell_val * 0.0015, 2) if exit_price > 0 else 0.0

    # 3. Exchange transaction charges
    exch_rate = 0.0003553 if "NSE" in exchange.upper() or "NFO" in exchange.upper() else 0.00035
    exch_charges = round(total_turnover * exch_rate, 2)

    # 4. SEBI charges: 0.0001%
    sebi_charges = round(total_turnover * 0.000001, 2)

    # 5. Stamp duty: 0.003% on buy side
    stamp_duty = round(buy_val * 0.00003, 2)

    # 6. GST: 18% on (Brokerage + Exchange Txn + SEBI)
    gst = round((brokerage + exch_charges + sebi_charges) * 0.18, 2)

    total_charges = round(brokerage + stt + exch_charges + sebi_charges + stamp_duty + gst, 2)
    gross_pnl = round((exit_price - entry_price) * qty, 2) if exit_price > 0 else 0.0
    net_pnl = round(gross_pnl - total_charges, 2)

    return {
        "brokerage": brokerage,
        "stt": stt,
        "exchange_charges": exch_charges,
        "sebi_charges": sebi_charges,
        "stamp_duty": stamp_duty,
        "gst": gst,
        "total_charges": total_charges,
        "gross_pnl": gross_pnl,
        "net_pnl": net_pnl
    }


def calculate_equity_charges(
    entry_price: float,
    exit_price: float,
    quantity: int,
    is_intraday: bool = True
) -> Dict[str, float]:
    """
    Computes Angel One brokerage and statutory taxes for NSE Cash Equity (MIS intraday or CNC delivery).
    """
    qty = abs(quantity)
    buy_val = round(entry_price * qty, 2)
    sell_val = round(exit_price * qty, 2)
    total_turnover = round(buy_val + sell_val, 2)

    if is_intraday:
        b_buy = min(20.0, round(buy_val * 0.0003, 2))
        b_sell = min(20.0, round(sell_val * 0.0003, 2)) if exit_price > 0 else 0.0
        brokerage = round(b_buy + b_sell, 2)
        stt = round(sell_val * 0.00025, 2) if exit_price > 0 else 0.0
        stamp_duty = round(buy_val * 0.00003, 2)
    else:
        brokerage = 0.0
        stt = round((buy_val + sell_val) * 0.001, 2) if exit_price > 0 else round(buy_val * 0.001, 2)
        stamp_duty = round(buy_val * 0.00015, 2)

    exch_charges = round(total_turnover * 0.0000297, 2)
    sebi_charges = round(total_turnover * 0.000001, 2)
    gst = round((brokerage + exch_charges + sebi_charges) * 0.18, 2)
    total_charges = round(brokerage + stt + exch_charges + sebi_charges + stamp_duty + gst, 2)
    gross_pnl = round((exit_price - entry_price) * qty, 2) if exit_price > 0 else 0.0
    net_pnl = round(gross_pnl - total_charges, 2)

    return {
        "brokerage": brokerage,
        "stt": stt,
        "exchange_charges": exch_charges,
        "sebi_charges": sebi_charges,
        "stamp_duty": stamp_duty,
        "gst": gst,
        "total_charges": total_charges,
        "gross_pnl": gross_pnl,
        "net_pnl": net_pnl
    }


def calculate_futures_charges(
    entry_price: float,
    exit_price: float,
    quantity: int,
    num_orders: int = 2
) -> Dict[str, float]:
    """
    Computes Angel One brokerage and statutory taxes for NSE Equity/Index Futures (Finance Act 2026: 0.05% sell STT).
    """
    qty = abs(quantity)
    buy_val = round(entry_price * qty, 2)
    sell_val = round(exit_price * qty, 2)
    total_turnover = round(buy_val + sell_val, 2)

    orders = num_orders if exit_price > 0 else 1
    brokerage = round(20.0 * orders, 2)
    stt = round(sell_val * 0.0005, 2) if exit_price > 0 else 0.0
    exch_charges = round(total_turnover * 0.0000183, 2)
    sebi_charges = round(total_turnover * 0.000001, 2)
    stamp_duty = round(buy_val * 0.00002, 2)
    gst = round((brokerage + exch_charges + sebi_charges) * 0.18, 2)
    total_charges = round(brokerage + stt + exch_charges + sebi_charges + stamp_duty + gst, 2)
    gross_pnl = round((exit_price - entry_price) * qty, 2) if exit_price > 0 else 0.0
    net_pnl = round(gross_pnl - total_charges, 2)

    return {
        "brokerage": brokerage,
        "stt": stt,
        "exchange_charges": exch_charges,
        "sebi_charges": sebi_charges,
        "stamp_duty": stamp_duty,
        "gst": gst,
        "total_charges": total_charges,
        "gross_pnl": gross_pnl,
        "net_pnl": net_pnl
    }
