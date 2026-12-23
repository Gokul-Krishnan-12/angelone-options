"""
Non-Blocking Secondary AI Conviction Filter (Phase 4).

Hard Safety Guarantees:
1. Strict timeout & non-blocking async wrapper.
2. Strict JSON schema validation.
3. Safe fallback (NEUTRAL / APPROVE at unmodified deterministic size or skip per policy).
4. AI CANNOT increase deterministic position size.
5. AI CANNOT bypass risk checks, kill switches, or create trades independently.
"""

import asyncio
import json
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Dict, List, Literal, Optional
from pydantic import BaseModel, Field, ValidationError

ValidDecision = Literal["APPROVE", "REJECT", "REDUCE_SIZE"]
ValidRegime = Literal["TRENDING", "RANGEBOUND", "HIGH_VOL_CHOP", "EVENT_RISK"]


class AIConvictionPayload(BaseModel):
    decision: ValidDecision
    conviction_score: int = Field(ge=0, le=100)
    regime: ValidRegime
    key_risk_flags: List[str] = Field(default_factory=list)
    reasoning: str = Field(max_length=500)


@dataclass
class AIConvictionResult:
    decision: str
    conviction_score: int
    regime: str
    key_risk_flags: List[str] = field(default_factory=list)
    reasoning: str = ""
    fallback_used: bool = False
    error: Optional[str] = None


def validate_ai_conviction_json(raw_text_or_dict: Any) -> Optional[AIConvictionResult]:
    """Strictly parses and validates expected AI conviction JSON schema; returns None on any violation."""
    try:
        data = json.loads(raw_text_or_dict) if isinstance(raw_text_or_dict, str) else raw_text_or_dict
        if not isinstance(data, dict):
            return None
        parsed = AIConvictionPayload.model_validate(data)
        return AIConvictionResult(
            decision=parsed.decision,
            conviction_score=parsed.conviction_score,
            regime=parsed.regime,
            key_risk_flags=parsed.key_risk_flags,
            reasoning=parsed.reasoning,
            fallback_used=False,
        )
    except (json.JSONDecodeError, ValidationError, TypeError, ValueError):
        return None


def apply_ai_size_modifier(deterministic_lots: int, ai_result: AIConvictionResult) -> int:
    """
    Applies AI sizing modifier with hard monotonic cap:
    AI can ONLY keep deterministic_lots unchanged, halve it (REDUCE_SIZE), or zero it (REJECT).
    AI can NEVER increase deterministic_lots above the deterministic risk-engine output.
    """
    base = max(0, int(deterministic_lots))
    if base == 0:
        return 0
    if ai_result.decision == "REJECT" or ai_result.regime == "EVENT_RISK":
        return 0
    if ai_result.decision == "REDUCE_SIZE":
        return max(1, base // 2) if base >= 2 else 0
    return base


async def evaluate_with_ai_filter(
    features: Dict[str, Any],
    llm_callable: Optional[Callable[[Dict[str, Any]], Awaitable[Any]]],
    timeout_seconds: float = 2.0,
    enabled: bool = True,
) -> AIConvictionResult:
    """
    Non-blocking secondary AI evaluation with strict timeout and fail-safe fallback.
    On timeout, error, or invalid schema, returns fallback_used=True without blocking execution.
    """
    if not enabled or llm_callable is None:
        return AIConvictionResult(
            decision="APPROVE",
            conviction_score=50,
            regime=str(features.get("regime", "RANGEBOUND")) if features.get("regime") in ("TRENDING", "RANGEBOUND", "HIGH_VOL_CHOP", "EVENT_RISK") else "RANGEBOUND",
            key_risk_flags=[],
            reasoning="AI filter disabled; deterministic engine result retained.",
            fallback_used=True,
        )

    try:
        raw = await asyncio.wait_for(llm_callable(features), timeout=max(0.1, timeout_seconds))
        validated = validate_ai_conviction_json(raw)
        if validated is None:
            return AIConvictionResult(
                decision="APPROVE",
                conviction_score=50,
                regime="RANGEBOUND",
                key_risk_flags=["AI_SCHEMA_INVALID"],
                reasoning="AI response failed JSON schema validation; deterministic rule retained.",
                fallback_used=True,
                error="INVALID_SCHEMA",
            )
        return validated
    except asyncio.TimeoutError:
        return AIConvictionResult(
            decision="APPROVE",
            conviction_score=50,
            regime="RANGEBOUND",
            key_risk_flags=["AI_TIMEOUT"],
            reasoning=f"AI filter timed out after {timeout_seconds:.1f}s; deterministic rule retained.",
            fallback_used=True,
            error="TIMEOUT",
        )
    except Exception as e:
        return AIConvictionResult(
            decision="APPROVE",
            conviction_score=50,
            regime="RANGEBOUND",
            key_risk_flags=["AI_ERROR"],
            reasoning="AI filter error; deterministic rule retained.",
            fallback_used=True,
            error=type(e).__name__,
        )
