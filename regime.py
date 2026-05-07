"""
Phase 2: Market regime detection.
Classifies the current market state so strategies can self-adapt.
Regimes: trending_up, trending_down, choppy, mean_reverting,
         volatility_expansion, panic, short_squeeze
"""
import logging
from collections import deque
from dataclasses import dataclass
from enum import Enum
from typing import Dict, List, Optional

from feature_processor import FeatureSnapshot

log = logging.getLogger(__name__)


class Regime(str, Enum):
    TRENDING_UP = "trending_up"
    TRENDING_DOWN = "trending_down"
    CHOPPY = "choppy"
    MEAN_REVERTING = "mean_reverting"
    VOLATILITY_EXPANSION = "volatility_expansion"
    PANIC = "panic"
    SHORT_SQUEEZE = "short_squeeze"
    UNKNOWN = "unknown"


@dataclass
class RegimeSnapshot:
    regime: Regime
    confidence: float       # 0–1
    description: str
    recommended_strategy: str
    raw: dict
    transition: Optional[str] = None


class RegimeDetector:
    def __init__(self):
        self._price_window: Dict[int, deque] = {}
        self._vol_window: Dict[int, deque] = {}
        self._delta_window: Dict[int, deque] = {}
        self._oi_window: Dict[int, deque] = {}
        self._atr_window: Dict[int, deque] = {}
        self._prev_regime: Dict[int, Regime] = {}
        self._window = 50

class RegimeDetector:
    def __init__(self):
        self._price_window: Dict[int, deque] = {}
        self._vol_window: Dict[int, deque] = {}
        self._delta_window: Dict[int, deque] = {}
        self._oi_window: Dict[int, deque] = {}
        self._atr_window: Dict[int, deque] = {}
        self._prev_regime: Dict[int, Regime] = {}
        self._window = 50
        # Regime persistence tracking
        self._regime_transitions: Dict[int, deque] = {}
        self._persistence_probs: Dict[int, Dict[Regime, float]] = {}

    def _init(self, token: int):
        if token not in self._price_window:
            self._price_window[token] = deque(maxlen=self._window)
            self._vol_window[token] = deque(maxlen=self._window)
            self._delta_window[token] = deque(maxlen=self._window)
            self._oi_window[token] = deque(maxlen=self._window)
            self._atr_window[token] = deque(maxlen=self._window)
            self._prev_regime[token] = Regime.UNKNOWN
            self._regime_transitions[token] = deque(maxlen=200)
            self._persistence_probs[token] = {regime: 0.5 for regime in Regime}

    def _update_persistence_probs(self, token: int):
        """Update regime persistence probabilities based on historical transitions."""
        transitions = self._regime_transitions[token]
        if len(transitions) < 10:
            return
            
        # Count transitions for each regime
        regime_counts = {}
        persistence_counts = {}
        
        prev_regime = None
        for regime in transitions:
            if prev_regime is not None:
                if prev_regime not in regime_counts:
                    regime_counts[prev_regime] = 0
                    persistence_counts[prev_regime] = 0
                regime_counts[prev_regime] += 1
                if regime == prev_regime:
                    persistence_counts[prev_regime] += 1
            prev_regime = regime
            
        # Calculate persistence probabilities
        for regime in Regime:
            if regime in regime_counts and regime_counts[regime] > 0:
                self._persistence_probs[token][regime] = persistence_counts.get(regime, 0) / regime_counts[regime]
            else:
                self._persistence_probs[token][regime] = 0.5

    def get_regime_persistence(self, token: int, regime: Regime, intervals: int = 5) -> float:
        """Get probability that regime persists for next N intervals."""
        if token not in self._persistence_probs:
            return 0.5
            
        base_prob = self._persistence_probs[token].get(regime, 0.5)
        # Adjust for number of intervals (decay with time)
        decay_factor = 0.9 ** intervals
        return base_prob * decay_factor

    def _detect_transition(self, token: int, candidate_regime: Regime, trend_strength: float,
                           slope_pct: float, vol_ratio: float) -> Optional[str]:
        prev = self._prev_regime.get(token)
        if prev is None or prev == candidate_regime:
            return None

        if prev in (Regime.TRENDING_UP, Regime.TRENDING_DOWN) and candidate_regime in (Regime.CHOPPY, Regime.MEAN_REVERTING):
            return "trend_to_chop"
        if prev in (Regime.TRENDING_UP, Regime.TRENDING_DOWN) and candidate_regime == Regime.VOLATILITY_EXPANSION:
            return "trend_to_volatility"
        if prev == Regime.CHOPPY and candidate_regime in (Regime.TRENDING_UP, Regime.TRENDING_DOWN):
            return "chop_to_trend"
        if prev == Regime.CHOPPY and candidate_regime == Regime.PANIC:
            return "chop_to_panic"
        if prev == Regime.UNKNOWN and candidate_regime in (Regime.TRENDING_UP, Regime.TRENDING_DOWN):
            return "emerging_trend"
        return None

    def update(self, snap: FeatureSnapshot):
        token = snap.instrument
        self._init(token)
        self._price_window[token].append(snap.ltp)
        self._vol_window[token].append(snap.volume)
        self._delta_window[token].append(snap.delta)
        self._oi_window[token].append(snap.oi)

        # True range proxy from tick data
        prices = list(self._price_window[token])
        if len(prices) >= 2:
            tr = abs(prices[-1] - prices[-2])
            self._atr_window[token].append(tr)

    def detect(self, token: int) -> RegimeSnapshot:
        if len(self._price_window.get(token, [])) < 20:
            return RegimeSnapshot(
                regime=Regime.UNKNOWN, confidence=0,
                description="Insufficient data for regime detection.",
                recommended_strategy="wait", raw={}
            )

        prices = list(self._price_window[token])
        vols = list(self._vol_window[token])
        deltas = list(self._delta_window[token])
        ois = list(self._oi_window[token])
        atrs = list(self._atr_window[token])

        # ── Basic stats ──────────────────────────────────────────────────
        avg_vol = sum(vols) / len(vols)
        recent_vol = sum(vols[-5:]) / 5
        vol_ratio = recent_vol / max(avg_vol, 1)

        avg_atr = sum(atrs) / len(atrs) if atrs else 0
        recent_atr = sum(atrs[-5:]) / max(len(atrs[-5:]), 1) if atrs else 0
        atr_expansion = recent_atr / max(avg_atr, 0.01)

        # Linear regression slope as trend proxy
        n = len(prices)
        x_mean = (n - 1) / 2
        numerator = sum((i - x_mean) * (p - sum(prices) / n) for i, p in enumerate(prices))
        denominator = sum((i - x_mean) ** 2 for i in range(n))
        slope = numerator / max(denominator, 1)
        slope_pct = slope / max(prices[-1], 1) * 100

        # Trend strength: how much price moved vs ATR
        total_move = prices[-1] - prices[0]
        max_possible = avg_atr * n
        trend_strength = abs(total_move) / max(max_possible, 1)

        # Delta skew
        net_delta = sum(deltas[-10:])

        # OI trend
        oi_chg = (ois[-1] - ois[0]) / max(ois[0], 1) * 100 if ois else 0

        raw = {
            "slope_pct": slope_pct, "trend_strength": trend_strength,
            "vol_ratio": vol_ratio, "atr_expansion": atr_expansion,
            "net_delta": net_delta, "oi_chg_pct": oi_chg
        }

        def make_snapshot(regime: Regime, confidence: float, description: str, recommended_strategy: str):
            transition = self._detect_transition(token, regime, trend_strength, slope_pct, vol_ratio)
            raw_with_transition = dict(raw)
            if transition:
                raw_with_transition["transition"] = transition
            self._prev_regime[token] = regime
            return RegimeSnapshot(
                regime=regime,
                confidence=confidence,
                description=description,
                recommended_strategy=recommended_strategy,
                raw=raw_with_transition,
                transition=transition,
            )

        # ── Panic detection (highest priority) ───────────────────────────
        if atr_expansion > 3.0 and vol_ratio > 3.0 and slope_pct < -0.05:
            return make_snapshot(
                Regime.PANIC, 0.85,
                f"Panic selling — ATR {atr_expansion:.1f}x normal, "
                f"volume {vol_ratio:.1f}x, sharp downward slope.",
                "avoid_longs_buy_puts_on_bounce"
            )

        # ── Short squeeze ────────────────────────────────────────────────
        if slope_pct > 0.05 and oi_chg < -10 and net_delta > 0:
            return make_snapshot(
                Regime.SHORT_SQUEEZE, 0.75,
                f"Short squeeze — price rising {slope_pct:.3f}%/tick while OI "
                f"dropping {oi_chg:.1f}%. Shorts covering aggressively.",
                "momentum_long_trail_tight"
            )

        # ── Volatility expansion ─────────────────────────────────────────
        if atr_expansion > 2.0:
            return make_snapshot(
                Regime.VOLATILITY_EXPANSION, 0.75,
                f"Volatility expansion — ATR {atr_expansion:.1f}x normal. "
                f"Range expanding, breakout likely imminent.",
                "momentum_or_straddle"
            )

        # ── Trending ─────────────────────────────────────────────────────
        if trend_strength > 0.4 and atr_expansion < 2.0:
            if slope_pct > 0.02:
                return make_snapshot(
                    Regime.TRENDING_UP, min(trend_strength, 1.0),
                    f"Trending up — slope {slope_pct:.3f}%/tick, "
                    f"strength {trend_strength:.2f}. Follow trend, buy dips.",
                    "trend_follow_long"
                )
            elif slope_pct < -0.02:
                return make_snapshot(
                    Regime.TRENDING_DOWN, min(trend_strength, 1.0),
                    f"Trending down — slope {slope_pct:.3f}%/tick. "
                    f"Follow trend, sell rallies.",
                    "trend_follow_short"
                )

        # ── Choppy vs mean-reverting ─────────────────────────────────────
        if trend_strength < 0.15:
            # Mean-reversion: price oscillating, low vol
            if vol_ratio < 0.8 and avg_atr > 0:
                return make_snapshot(
                    Regime.MEAN_REVERTING, 0.65,
                    f"Mean-reverting — low volume, oscillating price. "
                    f"Fade extremes, sell CE/PE.",
                    "mean_reversion_short_straddle"
                )
            return make_snapshot(
                Regime.CHOPPY, 0.6,
                f"Choppy market — no clear trend, elevated noise. "
                f"Reduce size, avoid breakout entries.",
                "reduce_size_wait"
            )

        return make_snapshot(
            Regime.UNKNOWN, 0.3,
            "Mixed signals — no dominant regime.",
            "wait"
        )

    def _detect_regime(self, token: int) -> RegimeSnapshot:
        snapshot = self._detect_regime(token)
        
        # Update regime transitions for persistence tracking
        self._regime_transitions[token].append(snapshot.regime)
        self._update_persistence_probs(token)
        
        # Check for transition
        prev = self._prev_regime.get(token)
        if prev != snapshot.regime:
            snapshot.transition = self._detect_transition(token, snapshot.regime, 0, 0, 0)  # Simplified
            self._prev_regime[token] = snapshot.regime
            
        return snapshot
