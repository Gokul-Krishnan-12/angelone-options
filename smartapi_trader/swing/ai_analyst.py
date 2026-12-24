"""
Non-Blocking Gemini AI Swing Analyst.
Reviews deterministic finalists (technicals + Screener financials + quarterly results + regime)
and returns strict JSON {decision, conviction_score, key_risks, catalyst, thesis}.
AI CANNOT invent tickers, bypass SwingRiskManager, or increase position size.
"""

import json
import asyncio
from typing import Any, Dict, List, Optional
import aiohttp
from smartapi_trader.utils.logger import logger


SWING_AI_PROMPT = """You are a senior Indian equity research & swing trading analyst (NSE cash CNC, 5-25 trading day horizon).
Evaluate ONLY the provided structured data (never fabricate numbers or assume unprovided earnings).
Return STRICT JSON ONLY with no markdown fences:
{{
  "decision": "APPROVE" | "WATCH" | "AVOID",
  "conviction_score": 0-100,
  "key_risks": ["concise risk 1", "concise risk 2"],
  "catalyst": "1 short line describing technical/fundamental setup",
  "thesis": "2 concise sentences explaining why this swing setup qualifies or should be avoided."
}}

SETUP DATA:
{setup_json}
"""


class SwingAIAnalyst:
    def __init__(self, ai_service: Optional[Any] = None, timeout_sec: float = 16.0):
        self.ai_service = ai_service
        self.timeout_sec = timeout_sec

    def _get_gemini_key(self) -> str:
        if not self.ai_service:
            return ""
        # Check active provider/key attributes safely without logging values
        for attr in ("gemini_api_key", "api_key"):
            val = getattr(self.ai_service, attr, "")
            if val and isinstance(val, str) and len(val.strip()) > 10 and "YOUR_" not in val:
                return val.strip()
        cfg = getattr(self.ai_service, "config", None) or {}
        k = str(cfg.get("gemini_api_key") or "").strip()
        return k if (len(k) > 10 and "YOUR_" not in k) else ""

    async def review_setup(self, setup: Dict[str, Any]) -> Dict[str, Any]:
        """Returns validated AI thesis dict; fails gracefully with decision='SKIPPED' if unavailable."""
        api_key = self._get_gemini_key()
        if not api_key:
            return {
                "decision": "UNAVAILABLE",
                "conviction_score": None,
                "key_risks": [],
                "catalyst": "AI key not configured",
                "thesis": "Deterministic screening only — Gemini API key unavailable.",
                "model": None,
            }

        summary_payload = {
            "symbol": setup.get("symbol"),
            "company": setup.get("company_name"),
            "sector": setup.get("sector"),
            "market_regime": setup.get("market_regime"),
            "setup_type": setup.get("setup_type"),
            "buy_price": setup.get("buy_price"),
            "stop_loss": setup.get("stop_loss"),
            "target_1": setup.get("target_1"),
            "target_2": setup.get("target_2"),
            "rr_ratio": setup.get("rr_ratio"),
            "technical_score": setup.get("technical_score"),
            "fundamental_score": setup.get("fundamental_score"),
            "fundamental_status": setup.get("fundamental_status"),
            "technicals": setup.get("technicals"),
            "financials": setup.get("financials"),
            "quarterly_results": setup.get("results"),
            "fundamental_notes": setup.get("fundamental_notes"),
        }
        prompt = SWING_AI_PROMPT.format(setup_json=json.dumps(summary_payload, indent=2))
        body = {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"temperature": 0.2, "responseMimeType": "application/json"},
        }

        for model in ("gemini-flash-lite-latest", "gemini-3.5-flash"):
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
            try:
                async with aiohttp.ClientSession() as session:
                    async with session.post(url, json=body, timeout=aiohttp.ClientTimeout(total=self.timeout_sec)) as resp:
                        if resp.status != 200:
                            continue
                        raw = await resp.json()
                        txt = raw["candidates"][0]["content"]["parts"][0]["text"].strip()
                        if txt.startswith("```"):
                            parts = txt.split("```")
                            txt = parts[1] if len(parts) > 1 else txt
                            if txt.startswith("json"):
                                txt = txt[4:].strip()
                        parsed = json.loads(txt)
                        dec = str(parsed.get("decision") or "WATCH").upper().strip()
                        if dec not in ("APPROVE", "WATCH", "AVOID"):
                            dec = "WATCH"
                        conv = parsed.get("conviction_score")
                        try:
                            conv_num = max(0, min(100, int(round(float(conv)))))
                        except Exception:
                            conv_num = 50
                        risks = [str(r)[:120] for r in (parsed.get("key_risks") or [])[:4]]
                        return {
                            "decision": dec,
                            "conviction_score": conv_num,
                            "key_risks": risks,
                            "catalyst": str(parsed.get("catalyst") or "")[:160],
                            "thesis": str(parsed.get("thesis") or "")[:360],
                            "model": model,
                        }
            except (asyncio.TimeoutError, Exception) as e:
                logger.debug(f"[SWING_AI] Model {model} failed for {setup.get('symbol')}: {e}")
                continue

        return {
            "decision": "UNAVAILABLE",
            "conviction_score": None,
            "key_risks": [],
            "catalyst": "AI temporarily unavailable",
            "thesis": "Proceed using deterministic technical & fundamental rules only.",
            "model": None,
        }
