"""
slippage_model.py — Predict slippage before entry.

Model factors:
- spread
- liquidity
- volatility
- queue depth
- order size impact

Outputs predicted slippage% and slippage bands used by execution layer.
"""
import logging
from dataclasses import dataclass
from typing import Dict

log = logging.getLogger(__name__)


@dataclass
class SlippagePrediction:
    predicted_pct: float
    lower_bound_pct: float
    upper_bound_pct: float


class SlippageModel:
    """Simple heuristic slippage predictor for scalping.

    This is purposely deterministic and interpretable.
    """

    def __init__(self):
        # tunable multipliers
        self.spread_weight = 0.5
        self.liquidity_weight = 0.3
        self.volatility_weight = 0.2
        self.size_impact_factor = 0.0001

    def predict(self, features: Dict[str, float], order_size: int) -> SlippagePrediction:
        """Predict slippage percentage based on features."""
        spread = features.get("spread_pct", 0.0)
        bid_depth = features.get("bid_depth", 0.0)
        ask_depth = features.get("ask_depth", 0.0)
        iv = features.get("iv", 0.0)

        liquidity = max((bid_depth + ask_depth) / 2.0, 1.0)

        base = (
            spread * self.spread_weight
            + (1.0 / liquidity) * 100 * self.liquidity_weight
            + (iv / 100.0) * self.volatility_weight
        )

        size_impact = order_size * self.size_impact_factor

        predicted = base + size_impact

        # bounds
        lower = max(predicted * 0.7, 0.0)
        upper = predicted * 1.5

        pred = SlippagePrediction(predicted_pct=predicted, lower_bound_pct=lower, upper_bound_pct=upper)
        log.debug(f"Slippage predicted: {pred}")
        return pred
