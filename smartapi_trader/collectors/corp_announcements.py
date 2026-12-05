"""
Corporate Filings & Event Risk Poller (BSE XML / NSE RSS).
Fixes the 'No automated news feed connected' blind spot by tracking
earnings, board meetings, insider filings, and order wins.
"""

import hashlib
import aiohttp
import xml.etree.ElementTree as ET
from typing import Dict, Any, List, Optional
from smartapi_trader.intelligence.intel_storage import InstitutionalIntelStorage
from smartapi_trader.utils.logger import logger


HIGH_RISK_KEYWORDS = ("FINANCIAL RESULTS", "BOARD MEETING", "OUTCOME", "SEBI", "INSIDER", "LITIGATION", "MERGER", "DEMERGER")
MEDIUM_RISK_KEYWORDS = ("ORDER", "CONTRACT", "ACQUISITION", "DIVIDEND", "ALLOTMENT")


class CorporateAnnouncementsPoller:
    """Polls official BSE & NSE XML announcement feeds and classifies event risk."""

    BSE_ANNOUNCEMENTS_XML = "https://www.bseindia.com/data/xml/announcements.aspx"
    NSE_ANNOUNCEMENTS_RSS = "https://nsearchives.nseindia.com/content/RSS/Online_announcements.xml"

    def __init__(self, storage: Optional[InstitutionalIntelStorage] = None):
        self.storage = storage or InstitutionalIntelStorage()

    @staticmethod
    def classify_headline(headline: str) -> tuple[str, str]:
        h = headline.upper()
        if any(k in h for k in HIGH_RISK_KEYWORDS):
            cat = "RESULTS" if "RESULT" in h else ("BOARD_MEETING" if "BOARD" in h else "INSIDER")
            return cat, "HIGH"
        if any(k in h for k in MEDIUM_RISK_KEYWORDS):
            return "ORDER_WIN", "MEDIUM"
        return "OTHER", "LOW"

    @classmethod
    def parse_rss_xml(cls, xml_text: str, known_symbols: Optional[set] = None) -> List[Dict[str, Any]]:
        filings: List[Dict[str, Any]] = []
        try:
            root = ET.fromstring(xml_text)
        except Exception:
            return filings

        for item in root.findall(".//item"):
            title = (item.findtext("title") or "").strip()
            link = (item.findtext("link") or "").strip()
            pub_date = (item.findtext("pubDate") or "").strip()
            if not title:
                continue

            # Extract symbol prefix if formatted like "RELIANCE - Announcement..."
            sym = title.split("-")[0].split(":")[0].strip().upper()
            if known_symbols and sym not in known_symbols:
                # Fallback: scan tokens in title
                matched = next((w.strip(",.:()") for w in title.upper().split() if w.strip(",.:()") in known_symbols), "")
                if not matched:
                    continue
                sym = matched

            cat, sev = cls.classify_headline(title)
            fid = hashlib.sha256(f"{sym}|{pub_date}|{title}".encode("utf-8")).hexdigest()[:24]
            filings.append({
                "filing_id": fid,
                "symbol": sym,
                "published_at": pub_date,
                "category": cat,
                "headline": title[:300],
                "event_risk_severity": sev,
                "raw_link": link
            })
        return filings

    async def poll_once(self, known_symbols: Optional[set] = None) -> int:
        headers = {"User-Agent": "Mozilla/5.0"}
        total_saved = 0
        timeout = aiohttp.ClientTimeout(total=15)
        async with aiohttp.ClientSession(headers=headers, timeout=timeout) as session:
            for url in (self.BSE_ANNOUNCEMENTS_XML, self.NSE_ANNOUNCEMENTS_RSS):
                try:
                    async with session.get(url) as resp:
                        if resp.status == 200:
                            xml_text = await resp.text()
                            filings = self.parse_rss_xml(xml_text, known_symbols)
                            if filings:
                                self.storage.save_corporate_filings(filings)
                                total_saved += len(filings)
                except Exception as e:
                    logger.debug(f"[CORP_FILINGS] Poll failed for {url}: {e}")
        return total_saved

