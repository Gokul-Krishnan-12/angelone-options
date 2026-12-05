"""
Structured Gemini Intelligence Layer.
Uses strict Pydantic JSON Schema (`GeminiSetupDecision`) anchored in Spot/Futures levels
so Gemini never guesses option premiums or overrides deterministic RiskManager limits.
"""

from typing import List, Literal, Tuple
from pydantic import BaseModel, Field


class InvalidationRule(BaseModel):
    price_level: float
    condition_text: str
    max_hold_minutes: int = Field(default=90, ge=15, le=180)


class GeminiSetupDecision(BaseModel):
    instrument: str
    asset_class: Literal["EQUITY_INTRADAY", "INDEX_OPTION", "EQUITY_SWING"]
    direction: Literal["LONG", "SHORT", "NO_TRADE"]
    decision: Literal["APPROVE", "WATCHLIST", "VETO"]
    entry_zone: Tuple[float, float]
    stop_loss_spot: float
    targets_spot: List[float]
    computed_rr: float = Field(ge=1.5)
    supporting_evidence: List[str]
    confirmed_exchange_facts: List[str]
    inferred_footprint_obs: List[str]
    market_context: str
    event_risk_flag: Literal["CLEAR", "EARNINGS_NEAR", "CORP_ACTION", "MACRO_EVENT"]
    confidence_score: float = Field(ge=0.0, le=1.0)
    invalidation: InvalidationRule


def build_gemini_structured_config(thinking_budget: int = 1024) -> dict:
    """Returns Gemini generationConfig enforcing strict Pydantic JSON Schema."""
    return {
        "responseMimeType": "application/json",
        "responseJsonSchema": GeminiSetupDecision.model_json_schema(),
        "thinkingConfig": {"thinkingBudget": int(thinking_budget)},
        "temperature": 0.15,
    }

