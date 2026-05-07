"""
strike_selector.py — deterministic strike selection engine.

Uses rule-based candidate scoring for entry selection.
Gemini is no longer used to generate strike decisions; it remains in validation roles only.
"""
import logging
from typing import Dict, List, Optional

from option_chain import OptionContract
from feature_processor import FeatureSnapshot

log = logging.getLogger(__name__)


def _score_contract(
    contract: OptionContract,
    option_snap: FeatureSnapshot,
    direction: str,
    regime: str,
) -> float:
    underlying_price = option_snap.ltp if option_snap.ltp > 0 else 1.0
    moneyness = abs(contract.strike - underlying_price) / max(underlying_price, 1)
    iv = getattr(option_snap, "iv", 0.0) / 100.0
    liquidity = min(1.0, getattr(option_snap, "oi", 0) / 2000.0) + min(1.0, getattr(option_snap, "volume", 0) / 1000.0)
    raw_spread_pct = (option_snap.spread / option_snap.ltp * 100.0) if option_snap.ltp > 0 else 0.0
    spread_penalty = min(1.0, raw_spread_pct / 2.0)
    delta_value = option_snap.option_greeks.get("delta", 0.5) if isinstance(option_snap.option_greeks, dict) else 0.5
    if contract.opt_type == "CE":
        delta_score = max(0.0, delta_value)
    else:
        delta_score = max(0.0, abs(delta_value))
    maturity_penalty = min(getattr(contract, "days_to_expiry", 1), 10) / 10.0

    score = 100.0
    score -= moneyness * 175.0
    score -= iv * 35.0
    score -= spread_penalty * 25.0
    score += liquidity * 15.0
    score += delta_score * 20.0
    score -= maturity_penalty * 10.0

    if regime == "volatility_expansion":
        score += 5.0
    elif regime == "mean_reverting" and moneyness < 0.04:
        score += 6.0
    elif regime == "choppy":
        score -= 5.0
    elif regime == "panic":
        score -= 10.0

    return score


class StrikeSelector:
    def __init__(self):
        pass

    def select(
        self,
        direction: str,
        candidates: List[OptionContract],
        snap: FeatureSnapshot,
        option_snaps: Dict[int, FeatureSnapshot],
        regime: str = "",
    ) -> Optional[OptionContract]:
        if not candidates:
            log.warning("No candidate contracts to select from")
            return None

        best_contract = None
        best_score = -1.0
        for contract in candidates:
            option_snap = option_snaps.get(contract.token)
            if not option_snap or option_snap.ltp <= 0 or option_snap.volume < 10:
                continue

            score = _score_contract(contract, option_snap, direction, regime)
            if score > best_score:
                best_score = score
                best_contract = contract

        if best_contract is None and candidates:
            best_contract = candidates[len(candidates) // 2]
            log.warning("No valid option snaps found, defaulting to ATM contract")

        log.info("StrikeSelector selected %s with score %.1f", getattr(best_contract, "tradingsymbol", "unknown"), best_score)
        return best_contract
