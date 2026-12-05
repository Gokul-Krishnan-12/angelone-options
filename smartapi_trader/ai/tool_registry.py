"""
Read-only Function Calling Tool Registry for the Gemini Intelligence Layer.
Allows Gemini to verify corporate filings and historical EvidenceTag hit rates
without ever accessing execution or risk-override functions.
"""

from typing import Dict, Any, List, Optional
from smartapi_trader.intelligence.intel_storage import InstitutionalIntelStorage


class GeminiToolRegistry:
    """Read-only verification tools exposed to Gemini."""

    def __init__(self, storage: Optional[InstitutionalIntelStorage] = None):
        self.storage = storage or InstitutionalIntelStorage()

    def fetch_recent_corporate_filings(self, symbol: str, limit: int = 5) -> List[Dict[str, Any]]:
        """Returns recent BSE/NSE corporate announcements & event risk severity."""
        return self.storage.get_recent_filings(symbol, limit=limit)

    def query_historical_footprint_hit_rate(self, min_samples: int = 5) -> Dict[str, Dict[str, Any]]:
        """Returns empirical hit-rate and average 60m signed return per EvidenceTag."""
        return self.storage.get_tag_performance_stats(min_samples=min_samples)

