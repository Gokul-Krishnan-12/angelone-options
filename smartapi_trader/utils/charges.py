from datetime import date, datetime
from typing import Dict, Any, Optional, Union


def _normalize_date(trade_date: Optional[Union[str, date, datetime]]) -> date:
    """Normalizes trade_date to a date object; defaults to today's date when omitted."""
    if trade_date is None:
        return date(2026, 4, 1)  # Default to current Finance Act 2026 regime when unspecified
    if isinstance(trade_date, datetime):
        return trade_date.date()
    if isinstance(trade_date, date):
        return trade_date
    s = str(trade_date).strip()[:10]
    try:
        return datetime.strptime(s, "%Y-%m-%d").date()
    except ValueError:
        return date(2026, 4, 1)


def get_fno_tax_schedule(trade_date: Optional[Union[str, date, datetime]] = None) -> Dict[str, float]:
    """
    Returns date-effective Indian NSE/BSE F&O statutory rates:
    - Pre Oct 1, 2024: Option STT 0.0625% sell, Exercise 0.125%, Futures STT 0.0125% sell, NSE Opt txn ~0.0495%
    - Oct 1, 2024 – Mar 31, 2026: Option STT 0.10% sell, Exercise 0.125%, Futures STT 0.02% sell, NSE Opt txn 0.03503% (True-to-Label)
    - Apr 1, 2026+ (Finance Act 2026 / NSE/FATAX/73524): Option STT 0.15% sell, Exercise 0.15%, Futures STT 0.05% sell, NSE Opt txn 0.03503%
    """
    d = _normalize_date(trade_date)
    if d < date(2024, 10, 1):
        return {
            "opt_stt_sell": 0.000625,
            "opt_stt_exercise": 0.00125,
            "fut_stt_sell": 0.000125,
            "nse_opt_txn": 0.000495,
            "bse_opt_txn": 0.00035,
            "nse_fut_txn": 0.0000188,
            "sebi_fee": 0.000001,
            "opt_stamp_buy": 0.00003,
            "fut_stamp_buy": 0.00002,
            "gst_rate": 0.18,
        }
    if d < date(2026, 4, 1):
        return {
            "opt_stt_sell": 0.001,
            "opt_stt_exercise": 0.00125,
            "fut_stt_sell": 0.0002,
            "nse_opt_txn": 0.0003503,
            "bse_opt_txn": 0.000325,
            "nse_fut_txn": 0.0000173,
            "sebi_fee": 0.000001,
            "opt_stamp_buy": 0.00003,
            "fut_stamp_buy": 0.00002,
            "gst_rate": 0.18,
        }
    return {
        "opt_stt_sell": 0.0015,
        "opt_stt_exercise": 0.0015,
        "fut_stt_sell": 0.0005,
        "nse_opt_txn": 0.0003503,
        "bse_opt_txn": 0.000325,
        "nse_fut_txn": 0.0000173,
        "sebi_fee": 0.000001,
        "opt_stamp_buy": 0.00003,
        "fut_stamp_buy": 0.00002,
        "gst_rate": 0.18,
    }


def calculate_option_charges(
    entry_price: float,
    exit_price: float,
    quantity: int,
    exchange: str = "NSE",
    num_orders: int = 2,
    trade_date: Optional[Union[str, date, datetime]] = None,
    is_exercised: bool = False,
) -> Dict[str, float]:
    """
    Computes date-aware Angel One brokerage and statutory taxes for Indian Index/Stock Options (F&O).
    Defaults to Finance Act 2026 (effective April 1, 2026) when trade_date is omitted.
    """
    sched = get_fno_tax_schedule(trade_date)
    qty = abs(quantity)
    buy_val = round(entry_price * qty, 2)
    sell_val = round(exit_price * qty, 2)
    total_turnover = round(buy_val + sell_val, 2)

    orders = num_orders if exit_price > 0 else 1
    brokerage = round(20.0 * orders, 2)

    stt_rate = sched["opt_stt_exercise"] if is_exercised else sched["opt_stt_sell"]
    stt = round(sell_val * stt_rate, 2) if exit_price > 0 else 0.0

    exch_rate = sched["nse_opt_txn"] if ("NSE" in exchange.upper() or "NFO" in exchange.upper()) else sched["bse_opt_txn"]
    exch_charges = round(total_turnover * exch_rate, 2)

    sebi_charges = round(total_turnover * sched["sebi_fee"], 2)
    stamp_duty = round(buy_val * sched["opt_stamp_buy"], 2)
    gst = round((brokerage + exch_charges + sebi_charges) * sched["gst_rate"], 2)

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


def calculate_round_trip_option_breakeven_pts(
    entry_price: float,
    quantity: int,
    spread_pts: float = 0.0,
    slippage_pts_round_trip: float = 0.0,
    exchange: str = "NFO",
    trade_date: Optional[Union[str, date, datetime]] = None,
) -> float:
    """Returns minimum premium move (points/unit) needed to break even after taxes, brokerage, spread, and slippage."""
    qty = abs(int(quantity))
    if qty <= 0 or entry_price <= 0:
        return 0.0
    c = calculate_option_charges(entry_price, entry_price, qty, exchange=exchange, trade_date=trade_date)
    statutory_per_unit = c["total_charges"] / qty
    return round(statutory_per_unit + max(0.0, spread_pts) + max(0.0, slippage_pts_round_trip), 4)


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
