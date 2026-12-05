"""
NSE EOD Institutional Disclosures Collector ([CONFIRMED_EXCHANGE]).
Downloads and parses official NSE Participant-Wise F&O Open Interest CSVs
and Equity Delivery % Bhavcopy CSVs into institutional_intel.db.
"""

import csv
import io
import aiohttp
from datetime import datetime
from typing import Dict, Any, List, Optional
from smartapi_trader.intelligence.intel_storage import InstitutionalIntelStorage
from smartapi_trader.utils.logger import logger


NSE_HEADERS = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Accept": "text/csv,application/json,text/plain,*/*",
    "Referer": "https://www.nseindia.com/"
}


class NSEEODCollector:
    """Fetches official NSE EOD Participant OI and Delivery % files."""

    PARTICIPANT_OI_URL = "https://archives.nseindia.com/content/nsccl/fao_participant_oi_{ddmmyyyy}.csv"
    SEC_BHAVDATA_URL = "https://archives.nseindia.com/products/content/sec_bhavdata_full_{ddmmyyyy}.csv"

    def __init__(self, storage: Optional[InstitutionalIntelStorage] = None):
        self.storage = storage or InstitutionalIntelStorage()

    @staticmethod
    def parse_participant_oi_csv(csv_text: str, trade_date_iso: str, source_url: str = "") -> List[Dict[str, Any]]:
        """Parses NSE fao_participant_oi CSV text into structured rows."""
        rows: List[Dict[str, Any]] = []
        lines = [ln for ln in csv_text.splitlines() if ln.strip()]
        if len(lines) < 2:
            return rows

        # NSE CSVs often have a title line before the header
        start_idx = 0
        for idx, ln in enumerate(lines):
            if "Client Type" in ln:
                start_idx = idx
                break

        reader = csv.DictReader(io.StringIO("\n".join(lines[start_idx:])))
        now_iso = datetime.now().isoformat()
        for raw in reader:
            cleaned = {k.strip(): (v.strip() if isinstance(v, str) else v) for k, v in raw.items() if k}
            p_type = cleaned.get("Client Type", "").upper()
            if p_type not in {"FII", "DII", "PRO", "CLIENT"}:
                continue

            def _int(key: str) -> int:
                try:
                    return int(float(cleaned.get(key, 0) or 0))
                except Exception:
                    return 0

            rows.append({
                "trade_date": trade_date_iso,
                "participant_type": p_type,
                "fut_idx_long": _int("Future Index Long"),
                "fut_idx_short": _int("Future Index Short"),
                "fut_stk_long": _int("Future Stock Long"),
                "fut_stk_short": _int("Future Stock Short"),
                "opt_idx_call_long": _int("Option Index Call Long"),
                "opt_idx_call_short": _int("Option Index Call Short"),
                "opt_idx_put_long": _int("Option Index Put Long"),
                "opt_idx_put_short": _int("Option Index Put Short"),
                "net_idx_fut_delta": _int("Future Index Long") - _int("Future Index Short"),
                "source_url": source_url,
                "ingested_at": now_iso,
            })
        return rows

    @staticmethod
    def parse_sec_bhavdata_csv(csv_text: str, trade_date_iso: str, target_symbols: Optional[set] = None) -> List[Dict[str, Any]]:
        """Parses NSE sec_bhavdata_full CSV for EQ series Delivery % and Turnover."""
        rows: List[Dict[str, Any]] = []
        reader = csv.DictReader(io.StringIO(csv_text))
        for raw in reader:
            cleaned = {k.strip(): (v.strip() if isinstance(v, str) else v) for k, v in raw.items() if k}
            if cleaned.get("SERIES", "") != "EQ":
                continue
            sym = cleaned.get("SYMBOL", "").upper()
            if not sym or (target_symbols and sym not in target_symbols):
                continue
            try:
                deliv_pct = float(cleaned.get("DELIV_PER", 0.0) or 0.0)
                deliv_qty = int(float(cleaned.get("DELIV_QTY", 0) or 0))
                turnover_lacs = float(cleaned.get("TURNOVER_LACS", 0.0) or 0.0)
                turnover_cr = round(turnover_lacs / 100.0, 2)
            except Exception:
                continue

            rows.append({
                "trade_date": trade_date_iso,
                "symbol": sym,
                "delivery_pct": deliv_pct,
                "delivery_qty": deliv_qty,
                "turnover_cr": turnover_cr,
                "is_confirmed_accum": 1 if (deliv_pct >= 50.0 and turnover_cr >= 100.0) else 0,
            })
        return rows

    async def fetch_and_store_eod(self, trade_date: datetime, target_symbols: Optional[set] = None) -> Dict[str, int]:
        """Fetches NSE EOD Participant OI and Delivery % for a given trading date."""
        ddmmyyyy = trade_date.strftime("%d%m%Y")
        date_iso = trade_date.strftime("%Y-%m-%d")
        oi_url = self.PARTICIPANT_OI_URL.format(ddmmyyyy=ddmmyyyy)
        bhav_url = self.SEC_BHAVDATA_URL.format(ddmmyyyy=ddmmyyyy)
        counts = {"participant_oi_rows": 0, "equity_delivery_rows": 0}

        timeout = aiohttp.ClientTimeout(total=20)
        async with aiohttp.ClientSession(headers=NSE_HEADERS, timeout=timeout) as session:
            try:
                async with session.get(oi_url) as resp:
                    if resp.status == 200:
                        text = await resp.text()
                        oi_rows = self.parse_participant_oi_csv(text, date_iso, oi_url)
                        self.storage.save_participant_oi(oi_rows)
                        counts["participant_oi_rows"] = len(oi_rows)
            except Exception as e:
                logger.warning(f"[NSE_EOD] Participant OI fetch failed for {date_iso}: {e}")

            try:
                async with session.get(bhav_url) as resp:
                    if resp.status == 200:
                        text = await resp.text()
                        eq_rows = self.parse_sec_bhavdata_csv(text, date_iso, target_symbols)
                        self.storage.save_eod_equity(eq_rows)
                        counts["equity_delivery_rows"] = len(eq_rows)
            except Exception as e:
                logger.warning(f"[NSE_EOD] Bhavdata fetch failed for {date_iso}: {e}")

        logger.info(f"[NSE_EOD] {date_iso} ingested: {counts}")
        return counts

