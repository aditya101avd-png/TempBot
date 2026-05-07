"""
Phase 3: Three Gemini-powered AI modules.

Narrator  — realtime market commentary every N seconds
Validator — validates or rejects a TradeSetup before execution
Adapter   — adapts strategy to regime and explains post-trade
"""
import asyncio
import json
import logging
import time
from dataclasses import dataclass
from typing import Optional

from gemini_client import GeminiClient
from signals import TradeSetup
from regime import RegimeSnapshot
from feature_processor import FeatureSnapshot
from settings import settings

log = logging.getLogger(__name__)

SYSTEM_TRADER = """You are an expert Indian market trader with 20 years experience in NSE F&O.
You understand orderflow, options structure, microstructure, and quant signals.
Be concise. Think like a prop trader, not an advisor.
Speak in present tense. Be direct."""


# ─────────────────────────────────────────────────────────────────────────────
class MarketNarrator:
    """
    Produces a 3–5 sentence realtime market narration every N seconds.
    Throttled to avoid burning Gemini quota on every tick.
    """

    def __init__(self, client: GeminiClient):
        self.client = client
        self._last_narration: float = 0
        self._interval = settings.ai_narration_interval

    async def narrate(
        self,
        snap: FeatureSnapshot,
        regime: RegimeSnapshot,
        of_summary: str,
        opt_summary: str,
    ) -> Optional[str]:
        if time.monotonic() - self._last_narration < self._interval:
            return None

        prompt = f"""
Instrument: {snap.instrument}
LTP: {snap.ltp:.2f} | VWAP: {snap.vwap:.2f} | Volume ratio: {snap.volume}
Depth imbalance: {snap.depth_imbalance:.2f} | Delta: {snap.delta:+.0f}
OI delta: {snap.oi_delta:+,}
Regime: {regime.regime.value} (confidence {regime.confidence:.0%})
Orderflow: {of_summary}
Options: {opt_summary}

In 3–4 sentences: what is happening RIGHT NOW in this market? 
Why is price doing what it's doing? What should a trader watch for next?
Be specific, use the numbers above. No generic statements.
"""
        narration = await self.client.generate(prompt, system=SYSTEM_TRADER, max_tokens=200)
        self._last_narration = time.monotonic()
        return narration


# ─────────────────────────────────────────────────────────────────────────────
@dataclass
class ValidationResult:
    approved: bool
    confidence: float   # 0–1 (AI's confidence in the setup)
    reasoning: str
    adjusted_sl: Optional[float] = None
    adjusted_target: Optional[float] = None
    risk_flags: list = None

    def __post_init__(self):
        if self.risk_flags is None:
            self.risk_flags = []


class SetupValidator:
    """
    Asks Gemini to approve or reject a trade setup.
    Returns a ValidationResult with full reasoning.
    """

    def __init__(self, client: GeminiClient):
        self.client = client

    async def validate(self, setup: TradeSetup, market_context: str = "") -> ValidationResult:
        signals_text = "\n".join(f"  - {n}" for n in setup.raw_notes)
        prompt = f"""
TRADE SETUP TO VALIDATE:
Direction: {setup.direction.upper()}
Instrument: {setup.instrument}
Score: {setup.score:.0f}/100 | Confidence: {setup.confidence:.0%}
Entry zone: {setup.entry_zone[0]:.2f} – {setup.entry_zone[1]:.2f}
Stop loss: {setup.stop_loss:.2f}
Target: {setup.target:.2f}
R:R ratio: {setup.rr_ratio:.2f}
Regime: {setup.regime.value}

Supporting signals:
{signals_text}

Market context: {market_context or 'None provided'}

TASK: As a senior prop trader, should I take this trade?
Respond in JSON:
{{
  "approved": true/false,
  "confidence": 0.0-1.0,
  "reasoning": "2-3 sentence explanation",
  "risk_flags": ["flag1", "flag2"],
  "adjusted_sl": null or float,
  "adjusted_target": null or float
}}

Reject if: R:R < 1.5, regime is choppy with low score, contradicting signals,
or the setup looks like a trap. Approve only high-probability setups.
"""
        result = await self.client.generate_json(
            prompt, system=SYSTEM_TRADER, deep=False
        )

        if not result:
            return ValidationResult(
                approved=False, confidence=0.0,
                reasoning="Gemini validation failed — skipping trade.",
                risk_flags=["validation_api_error"]
            )

        return ValidationResult(
            approved=result.get("approved", False),
            confidence=float(result.get("confidence", 0)),
            reasoning=result.get("reasoning", ""),
            adjusted_sl=result.get("adjusted_sl"),
            adjusted_target=result.get("adjusted_target"),
            risk_flags=result.get("risk_flags", []),
        )


# ─────────────────────────────────────────────────────────────────────────────
class StrategyAdapter:
    """
    Given the current regime, recommends the best strategy.
    Also generates post-trade analysis for the journal.
    """

    def __init__(self, client: GeminiClient):
        self.client = client

    async def recommend(self, regime: RegimeSnapshot) -> str:
        prompt = f"""
Current market regime: {regime.regime.value}
Confidence: {regime.confidence:.0%}
Description: {regime.description}
Base recommendation: {regime.recommended_strategy}

Expand this into a specific trading playbook for the next 15 minutes.
Cover: what to look for, what to avoid, ideal option strategy, position sizing.
3–4 sentences max. Be specific to Indian F&O markets.
"""
        return await self.client.generate(prompt, system=SYSTEM_TRADER, max_tokens=200)

    async def explain_trade(self, setup: TradeSetup, outcome: str, pnl: float) -> str:
        """Post-trade AI explanation for the journal."""
        signals_text = ", ".join(setup.raw_notes[:5])
        prompt = f"""
TRADE POST-MORTEM:
Instrument: {setup.instrument}
Direction: {setup.direction} | Regime: {setup.regime.value}
Score: {setup.score:.0f} | Signals: {signals_text}
Entry: {setup.entry_zone} | SL: {setup.stop_loss} | Target: {setup.target}
Outcome: {outcome} | PnL: {pnl:+.2f}

In 2–3 sentences: why did this trade {outcome}?
What did the signals get right or wrong?
What should I watch for next time in this regime?
"""
        return await self.client.generate(prompt, system=SYSTEM_TRADER, max_tokens=200)
