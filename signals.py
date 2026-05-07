"""
Phase 2: Signal scoring engine.
Aggregates orderflow + options + regime signals into ranked trade setups.
"""
import logging
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from feature_attribution import FeatureAttribution
from feature_processor import FeatureSnapshot
from orderflow import OrderflowSignal
from options_flow import OptionsSignal
from regime import RegimeSnapshot, Regime

log = logging.getLogger(__name__)


@dataclass
class TradeSetup:
    instrument: int
    ts: str
    direction: str          # long|short|neutral
    score: float            # 0–100
    confidence: float       # 0–1
    entry_zone: tuple       # (low, high)
    stop_loss: float
    target: float
    rr_ratio: float
    regime: Regime
    orderflow_signals: List[OrderflowSignal] = field(default_factory=list)
    options_signals: List[OptionsSignal] = field(default_factory=list)
    raw_notes: List[str] = field(default_factory=list)
    feature_attribution: Dict[str, float] = field(default_factory=dict)
    validated: bool = False         # set True after Gemini validates
    rejection_reason: str = ""      # set if Gemini rejects


class SignalEngine:
    """
    Combines all Phase 2 signals into scored TradeSetup objects.
    """

    def score(
        self,
        instrument: int,
        ts: str,
        ltp: float,
        regime: RegimeSnapshot,
        of_signals: List[OrderflowSignal],
        opt_signals: List[OptionsSignal],
        snap: FeatureSnapshot,
    ) -> Optional[TradeSetup]:

        attr = FeatureAttribution()
        bull_score = 0.0
        bear_score = 0.0
        notes = []

        for sig in of_signals:
            if sig.signal_type in ("aggressive_buy", "absorption") and "buy" in sig.description.lower():
                value = sig.strength * 20
                bull_score += value
                attr.add("orderflow", value, group="orderflow")
                notes.append(f"OF: {sig.signal_type} ({sig.strength:.2f})")
            elif sig.signal_type == "aggressive_sell":
                value = sig.strength * 20
                bear_score += value
                attr.add("orderflow", value, group="orderflow")
                notes.append(f"OF: {sig.signal_type} ({sig.strength:.2f})")
            elif sig.signal_type == "liquidity_grab":
                value = sig.strength * 15
                if "bullish" in sig.description:
                    bear_score += value
                else:
                    bull_score += value
                attr.add("orderflow", value, group="orderflow")
                notes.append(f"OF: liquidity_grab ({sig.strength:.2f})")

        for sig in opt_signals:
            if sig.signal_type == "oi_buildup":
                value = sig.strength * 15
                if "bullish" in sig.description.lower():
                    bull_score += value
                else:
                    bear_score += value
                attr.add("oi_buildup", value, group="oi_buildup")
                notes.append("OPT: oi_buildup")
            elif sig.signal_type == "oi_unwind":
                value = sig.strength * 10
                bull_score += value
                attr.add("oi_buildup", value, group="oi_buildup")
                notes.append("OPT: oi_unwind — momentum continuation")
            elif sig.signal_type == "sweep":
                value = sig.strength * 20
                if "CE" in sig.description:
                    bull_score += value
                else:
                    bear_score += value
                attr.add("oi_buildup", value, group="oi_buildup")
                notes.append("OPT: sweep")
            elif sig.signal_type == "pcr_extreme":
                value = sig.strength * 10
                if "extreme put" in sig.description.lower():
                    bull_score += value
                else:
                    bear_score += value
                attr.add("iv_spike", -value * 0.5, group="iv_spike")
                notes.append("OPT: pcr_extreme")

        if regime.regime == Regime.PANIC:
            bear_score *= 1.5
            notes.append("REGIME: panic — bear bias amplified")
        elif regime.regime == Regime.SHORT_SQUEEZE:
            bull_score *= 1.4
            notes.append("REGIME: short squeeze — bull bias amplified")
        elif regime.regime == Regime.CHOPPY:
            bull_score *= 0.5
            bear_score *= 0.5
            notes.append("REGIME: choppy — scores halved")
        elif regime.regime == Regime.TRENDING_UP:
            bull_score *= 1.3
            notes.append("REGIME: trending up")
        elif regime.regime == Regime.TRENDING_DOWN:
            bear_score *= 1.3
            notes.append("REGIME: trending down")

        if regime.transition:
            transition_penalty = -15.0
            bull_score *= 0.8
            bear_score *= 0.8
            attr.add("regime_transition", transition_penalty)
            notes.append(f"REGIME: transition detected — {regime.transition}")

        spread_pct = (snap.spread / max(snap.ltp, 1)) * 100 if snap.ltp > 0 else 0.0
        spread_penalty = -min(spread_pct * 3.0, 12.0)
        attr.add("spread_penalty", spread_penalty)
        if spread_penalty < 0:
            notes.append(f"SPREAD: penalty {spread_pct:.2f}%")

        iv_spike = 0.0
        atr_expansion = regime.raw.get("atr_expansion", 0.0)
        if atr_expansion > 2.0:
            iv_spike -= min((atr_expansion - 2.0) * 4.0, 10.0)
        if snap.iv > 45.0:
            iv_spike -= min((snap.iv - 40.0) * 0.3, 8.0)
        if iv_spike < 0:
            attr.add("iv_spike", iv_spike)
            notes.append(f"IV SPIKE: penalty {iv_spike:.1f}")

        total_score = max(bull_score, bear_score)
        if total_score < 20:
            return None

        direction = "long" if bull_score >= bear_score else "short"
        confidence = min(total_score / 100, 1.0)

        regime_alignment = 0.0
        if regime.regime == Regime.TRENDING_UP:
            regime_alignment = 15.0 if direction == "long" else -10.0
        elif regime.regime == Regime.TRENDING_DOWN:
            regime_alignment = 15.0 if direction == "short" else -10.0
        elif regime.regime == Regime.SHORT_SQUEEZE:
            regime_alignment = 12.0 if direction == "long" else -5.0
        elif regime.regime == Regime.PANIC:
            regime_alignment = -8.0 if direction == "long" else 5.0
        elif regime.regime == Regime.CHOPPY:
            regime_alignment = -10.0
        elif regime.regime == Regime.MEAN_REVERTING:
            regime_alignment = 8.0 if direction == "short" else 4.0
        attr.add("regime_alignment", regime_alignment)

        atr_proxy = ltp * 0.003
        if direction == "long":
            entry_low = ltp * 0.999
            entry_high = ltp * 1.001
            stop_loss = ltp - atr_proxy * 2
            target = ltp + atr_proxy * 3
        else:
            entry_low = ltp * 0.999
            entry_high = ltp * 1.001
            stop_loss = ltp + atr_proxy * 2
            target = ltp - atr_proxy * 3

        sl_dist = abs(ltp - stop_loss)
        tgt_dist = abs(ltp - target)
        rr_ratio = tgt_dist / max(sl_dist, 0.01)

        return TradeSetup(
            instrument=instrument,
            ts=ts,
            direction=direction,
            score=min(total_score, 100),
            confidence=confidence,
            entry_zone=(entry_low, entry_high),
            stop_loss=stop_loss,
            target=target,
            rr_ratio=rr_ratio,
            regime=regime.regime,
            orderflow_signals=of_signals,
            options_signals=opt_signals,
            raw_notes=notes,
            feature_attribution=attr.get(),
        )
