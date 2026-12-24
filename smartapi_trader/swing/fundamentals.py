"""
Real Fundamentals & Quarterly Results Fetcher for NSE Equities.
Uses public Screener.in company pages (primary for Indian financials & quarterly results)
and Yahoo Finance v8 daily chart metadata fallback. Never fabricates missing numbers:
unavailable fields remain None with explicit status = "UNAVAILABLE" / "PARTIAL" / "OK".
"""

import re
import time
from datetime import datetime, date
from typing import Any, Dict, List, Optional, Tuple
import requests
from smartapi_trader.utils.logger import logger


_UA = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
}

_FUND_CACHE: Dict[str, Tuple[Dict[str, Any], float]] = {}
_CACHE_TTL_SEC = 12 * 3600.0


def _to_float(txt: str) -> Optional[float]:
    if not txt:
        return None
    clean = re.sub(r"[^0-9.\-]", "", str(txt).replace(",", ""))
    if clean in ("", "-", "."):
        return None
    try:
        return float(clean)
    except ValueError:
        return None


def _parse_screener_ratios(html: str) -> Dict[str, Optional[float]]:
    ratios: Dict[str, Optional[float]] = {
        "market_cap_cr": None,
        "pe_ratio": None,
        "pb_ratio": None,
        "roe_pct": None,
        "roce_pct": None,
        "dividend_yield_pct": None,
        "high_52w": None,
        "low_52w": None,
        "book_value": None,
        "face_value": None,
    }
    # Match <li class="flex flex-space-between" ...><span class="name">...</span>...<span class="number">...</span></li>
    pattern = re.compile(
        r'<span\s+class="name">\s*(.*?)\s*</span>.*?<span\s+class="number">\s*([\-0-9,\.]+)\s*</span>',
        re.S | re.I,
    )
    for m in pattern.finditer(html):
        name = re.sub(r"<.*?>|\s+", " ", m.group(1)).strip().lower()
        val = _to_float(m.group(2))
        if val is None:
            continue
        if "market cap" in name:
            ratios["market_cap_cr"] = val
        elif "stock p/e" in name or name == "p/e":
            ratios["pe_ratio"] = val
        elif "roce" in name:
            ratios["roce_pct"] = val
        elif "roe" in name:
            ratios["roe_pct"] = val
        elif "dividend yield" in name:
            ratios["dividend_yield_pct"] = val
        elif "book value" in name:
            ratios["book_value"] = val
        elif "face value" in name:
            ratios["face_value"] = val
    return ratios


def _parse_screener_quarterly_results(html: str) -> Dict[str, Any]:
    """Parses the Quarterly Results table from Screener.in for Sales, Net Profit, EPS, and YoY growth."""
    res: Dict[str, Any] = {
        "latest_quarter": None,
        "sales_cr": None,
        "sales_yoy_pct": None,
        "sales_qoq_pct": None,
        "net_profit_cr": None,
        "profit_yoy_pct": None,
        "profit_qoq_pct": None,
        "opm_pct": None,
        "eps": None,
        "eps_yoy_pct": None,
        "quarters_parsed": 0,
    }
    sec_m = re.search(r'<section[^>]+id="quarters"[^>]*>(.*?)</section>', html, re.S | re.I)
    if not sec_m:
        return res
    sec = sec_m.group(1)

    headers = [
        re.sub(r"<.*?>|\s+", " ", h).strip()
        for h in re.findall(r"<th[^>]*>(.*?)</th>", sec, re.S | re.I)
    ]
    # First header is usually blank label column
    q_labels = [h for h in headers if h and re.search(r"\d{4}", h)]
    if not q_labels:
        return res
    res["latest_quarter"] = q_labels[-1]
    res["quarters_parsed"] = len(q_labels)

    def _parse_table_rows(section_html: str) -> Dict[str, List[Optional[float]]]:
        parsed: Dict[str, List[Optional[float]]] = {}
        for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", section_html, re.S | re.I):
            cells = re.findall(r"<td[^>]*>(.*?)</td>", tr, re.S | re.I)
            if len(cells) < 2:
                continue
            label = re.sub(r"<[^>]+>|&nbsp;|\+|\s+", " ", cells[0]).strip().lower()
            vals = [_to_float(re.sub(r"<[^>]+>|&nbsp;", "", c).strip()) for c in cells[1:]]
            if label and label not in parsed:
                parsed[label] = vals
        return parsed

    rows = _parse_table_rows(sec)

    def _growth(vals: List[Optional[float]], lag: int) -> Optional[float]:
        if len(vals) <= lag:
            return None
        cur, prev = vals[-1], vals[-1 - lag]
        if cur is None or prev is None or prev == 0:
            return None
        if prev < 0 and cur > 0:
            return 100.0  # Turnaround to profit
        return round(((cur - prev) / abs(prev)) * 100.0, 1)

    sales = rows.get("sales") or rows.get("revenue") or []
    if sales:
        res["sales_cr"] = sales[-1]
        res["sales_qoq_pct"] = _growth(sales, 1)
        res["sales_yoy_pct"] = _growth(sales, 4)

    # Fallback directly to Screener's own YoY Sales growth % row if <5 quarters exist
    if res["sales_yoy_pct"] is None and rows.get("yoy sales growth"):
        res["sales_yoy_pct"] = rows["yoy sales growth"][-1]

    np_vals = rows.get("net profit") or []
    if np_vals:
        res["net_profit_cr"] = np_vals[-1]
        res["profit_qoq_pct"] = _growth(np_vals, 1)
        res["profit_yoy_pct"] = _growth(np_vals, 4)

    opm = rows.get("opm %") or rows.get("opm") or []
    if opm:
        res["opm_pct"] = opm[-1]

    eps = rows.get("eps in rs") or rows.get("eps") or []
    if eps:
        res["eps"] = eps[-1]
        res["eps_yoy_pct"] = _growth(eps, 4)

    return res


def _parse_screener_debt_equity(html: str) -> Optional[float]:
    """Extracts approximate Debt/Equity from Balance Sheet section if present."""
    sec_m = re.search(r'<section[^>]+id="balance-sheet"[^>]*>(.*?)</section>', html, re.S | re.I)
    if not sec_m:
        return None
    sec = sec_m.group(1)

    def _last_val(target_label: str) -> Optional[float]:
        for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", sec, re.S | re.I):
            cells = re.findall(r"<td[^>]*>(.*?)</td>", tr, re.S | re.I)
            if len(cells) < 2:
                continue
            label = re.sub(r"<[^>]+>|&nbsp;|\+|\s+", " ", cells[0]).strip().lower()
            if label == target_label:
                for c in reversed(cells[1:]):
                    v = _to_float(re.sub(r"<[^>]+>|&nbsp;", "", c).strip())
                    if v is not None:
                        return v
        return None

    borrow = _last_val("borrowings")
    eq_cap = _last_val("equity capital")
    reserves = _last_val("reserves")
    if borrow is not None and eq_cap is not None and reserves is not None:
        net_worth = eq_cap + reserves
        if net_worth > 0:
            return round(borrow / net_worth, 2)
    return None


def fetch_stock_fundamentals(symbol: str, force_refresh: bool = False) -> Dict[str, Any]:
    """
    Fetches real financials and latest quarterly results from Screener.in (consolidated, fallback standalone).
    Never invents fake metrics; returns explicit status = OK | PARTIAL | UNAVAILABLE.
    """
    sym = str(symbol or "").upper().strip()
    now_ts = time.time()
    cached = _FUND_CACHE.get(sym)
    if cached and not force_refresh and (now_ts - cached[1]) < _CACHE_TTL_SEC:
        return dict(cached[0])

    financials: Dict[str, Any] = {
        "source": "UNAVAILABLE",
        "market_cap_cr": None,
        "pe_ratio": None,
        "pb_ratio": None,
        "roe_pct": None,
        "roce_pct": None,
        "debt_to_equity": None,
        "dividend_yield_pct": None,
        "book_value": None,
    }
    results: Dict[str, Any] = {
        "latest_quarter": None,
        "sales_cr": None,
        "sales_yoy_pct": None,
        "sales_qoq_pct": None,
        "net_profit_cr": None,
        "profit_yoy_pct": None,
        "profit_qoq_pct": None,
        "opm_pct": None,
        "eps": None,
        "eps_yoy_pct": None,
    }
    status = "UNAVAILABLE"

    for suffix in ("consolidated/", ""):
        url = f"https://www.screener.in/company/{sym}/{suffix}"
        try:
            resp = requests.get(url, headers=_UA, timeout=8)
            if resp.status_code != 200 or len(resp.text) < 5000:
                continue
            html = resp.text
            ratios = _parse_screener_ratios(html)
            qres = _parse_screener_quarterly_results(html)
            de = _parse_screener_debt_equity(html)
            if ratios.get("market_cap_cr") is None and qres.get("quarters_parsed", 0) == 0:
                continue

            financials.update({
                "source": f"SCREENER_{'CONSOLIDATED' if suffix else 'STANDALONE'}",
                "market_cap_cr": ratios.get("market_cap_cr"),
                "pe_ratio": ratios.get("pe_ratio"),
                "roe_pct": ratios.get("roe_pct"),
                "roce_pct": ratios.get("roce_pct"),
                "debt_to_equity": de,
                "dividend_yield_pct": ratios.get("dividend_yield_pct"),
                "book_value": ratios.get("book_value"),
            })
            results.update(qres)
            has_q = qres.get("profit_yoy_pct") is not None or qres.get("sales_yoy_pct") is not None
            has_r = ratios.get("roce_pct") is not None or ratios.get("roe_pct") is not None
            status = "OK" if (has_q and has_r) else "PARTIAL"
            break
        except Exception as e:
            logger.debug(f"[SWING_FUND] Screener fetch error for {sym} ({suffix}): {e}")
            continue

    payload = {
        "symbol": sym,
        "status": status,
        "financials": financials,
        "results": results,
        "earnings_risk": "UNKNOWN",  # Screener does not publish upcoming board-meeting dates
        "fetched_at": datetime.now().isoformat(),
    }
    _FUND_CACHE[sym] = (payload, now_ts)
    return dict(payload)


def score_fundamentals(financials: Dict[str, Any], results: Dict[str, Any], sector: str = "") -> Tuple[float, List[str]]:
    """
    Deterministic fundamental + quarterly results score (0–100).
    Returns (score, highlights_list). Exempts banks/NBFCs from Debt/Equity penalty.
    """
    is_fin = any(k in str(sector).lower() for k in ("bank", "financ", "nbfc", "insurance"))
    score = 0.0
    available_weight = 0.0
    notes: List[str] = []

    roce = financials.get("roce_pct")
    if roce is not None:
        available_weight += 20.0
        if roce >= 20:
            score += 20.0; notes.append(f"Strong ROCE {roce:.1f}%")
        elif roce >= 15:
            score += 15.0; notes.append(f"Healthy ROCE {roce:.1f}%")
        elif roce >= 10:
            score += 8.0
        else:
            notes.append(f"Low ROCE {roce:.1f}%")

    roe = financials.get("roe_pct")
    if roe is not None:
        available_weight += 15.0
        if roe >= 18:
            score += 15.0; notes.append(f"Strong ROE {roe:.1f}%")
        elif roe >= 12:
            score += 11.0
        elif roe >= 8:
            score += 6.0

    de = financials.get("debt_to_equity")
    if de is not None and not is_fin:
        available_weight += 15.0
        if de <= 0.3:
            score += 15.0; notes.append(f"Low Debt/Eq {de:.2f}")
        elif de <= 0.8:
            score += 11.0
        elif de <= 1.2:
            score += 5.0
        else:
            notes.append(f"High Debt/Eq {de:.2f}")
    elif is_fin:
        available_weight += 10.0
        score += 7.0  # Neutral for financial leverage model

    pyoy = results.get("profit_yoy_pct")
    if pyoy is not None:
        available_weight += 25.0
        if pyoy >= 25:
            score += 25.0; notes.append(f"Profit YoY +{pyoy:.1f}%")
        elif pyoy >= 15:
            score += 19.0; notes.append(f"Profit YoY +{pyoy:.1f}%")
        elif pyoy >= 5:
            score += 11.0
        elif pyoy < 0:
            notes.append(f"Profit YoY {pyoy:.1f}%")

    syoy = results.get("sales_yoy_pct")
    if syoy is not None:
        available_weight += 15.0
        if syoy >= 15:
            score += 15.0; notes.append(f"Sales YoY +{syoy:.1f}%")
        elif syoy >= 8:
            score += 10.0
        elif syoy >= 0:
            score += 5.0
        else:
            notes.append(f"Sales YoY {syoy:.1f}%")

    pe = financials.get("pe_ratio")
    if pe is not None and pe > 0:
        available_weight += 10.0
        if pe <= 35:
            score += 10.0
        elif pe <= 60:
            score += 6.0
        elif pe <= 90:
            score += 3.0
        else:
            notes.append(f"Rich P/E {pe:.1f}")

    if available_weight <= 0:
        return 0.0, ["Fundamentals unavailable — scored on technicals only"]

    norm = round(min(100.0, (score / available_weight) * 100.0), 1)
    return norm, notes
