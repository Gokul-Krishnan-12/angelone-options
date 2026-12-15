"""
AI Filter Layer (runs strictly AFTER InstitutionalFootprintScorer).
- Input: Top 15 stocks as structured JSON (score components, levels, OI, news + links)
- 4 checks: News check, Contradiction check, Bear-case check, Final pass (PASS/WATCH/REJECT)
- Rules:
  * Can reject or re-rank ONLY. Cannot add stocks, change levels, size positions, or place orders.
  * Strict JSON. Invalid output, missing data, or timeout = no trade.
  * At most 5 PASS (0 is valid).
  * Saves prompt_version, model, input, and output for every decision.
"""

import json
import uuid
from datetime import datetime
from typing import Dict, Any, List, Literal, Optional
from pydantic import BaseModel, Field


PROMPT_VERSION = "ai_filter_v1.0"


class AIFilterItem(BaseModel):
    symbol: str
    decision: Literal["PASS", "WATCH", "REJECT"]
    rank: int = Field(ge=1, le=15)
    news_check: str
    contradiction_check: str
    bear_case_summary: str
    reasons_citing_fields: List[str]


class AIFilterResponse(BaseModel):
    items: List[AIFilterItem] = Field(default_factory=list)


class AIFilterLayer:
    """Enforces strict post-IFS AI filtering, max-5 PASS cap, and audit logging."""

    def __init__(self, storage: Any = None, model_name: str = "gemini-2.5-flash"):
        self.storage = storage
        self.model_name = model_name

    def apply_filter_output(
        self,
        top_15_candidates: List[Dict[str, Any]],
        raw_ai_output: Optional[Dict[str, Any]],
        bear_case_notes: Optional[Dict[str, str]] = None,
    ) -> Dict[str, Any]:
        """
        Validates AI filter output against strict rules:
        - Invalid/None output -> 0 PASS (fail-safe no trade)
        - Rejects any symbol not in top_15_candidates
        - Caps PASS at 5
        - Logs prompt_version, model, input, and output
        """
        allowed_symbols = {str(c.get("symbol", "")).upper() for c in top_15_candidates[:15] if c.get("symbol")}
        decision_id = f"AIF_{uuid.uuid4().hex[:12]}"

        if not top_15_candidates or not raw_ai_output:
            result = {"decision_id": decision_id, "passed": [], "watched": [], "rejected": list(allowed_symbols), "error": "MISSING_OR_TIMEOUT"}
            self._log_decision(decision_id, top_15_candidates[:15], result)
            return result

        try:
            parsed = AIFilterResponse.model_validate(raw_ai_output)
        except Exception as e:
            result = {"decision_id": decision_id, "passed": [], "watched": [], "rejected": list(allowed_symbols), "error": f"INVALID_JSON: {e}"}
            self._log_decision(decision_id, top_15_candidates[:15], result)
            return result

        passed: List[Dict[str, Any]] = []
        watched: List[Dict[str, Any]] = []
        rejected: List[Dict[str, Any]] = []
        seen = set()

        for item in sorted(parsed.items, key=lambda x: x.rank):
            sym = item.symbol.upper().strip()
            if sym not in allowed_symbols or sym in seen:
                continue  # AI cannot add stocks or duplicate
            seen.add(sym)
            entry = item.model_dump()
            if bear_case_notes and sym in bear_case_notes:
                entry["bear_case_summary"] = bear_case_notes[sym]

            if item.decision == "PASS" and len(passed) < 5:
                passed.append(entry)
            elif item.decision == "WATCH":
                watched.append(entry)
            else:
                entry["decision"] = "REJECT"
                rejected.append(entry)

        result = {
            "decision_id": decision_id,
            "prompt_version": PROMPT_VERSION,
            "model": self.model_name,
            "passed": passed,
            "watched": watched,
            "rejected": rejected,
        }
        self._log_decision(decision_id, top_15_candidates[:15], result)
        return result

    def _log_decision(self, decision_id: str, input_data: List[Dict[str, Any]], output_data: Dict[str, Any]):
        if self.storage and hasattr(self.storage, "save_ai_filter_decision"):
            self.storage.save_ai_filter_decision(
                decision_id=decision_id,
                timestamp_ist=datetime.now().isoformat(),
                prompt_version=PROMPT_VERSION,
                model=self.model_name,
                input_json=json.dumps(input_data),
                output_json=json.dumps(output_data),
            )
