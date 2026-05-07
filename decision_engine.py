"""
decision_engine.py — deterministic decision and execution validation layer.
This module keeps Gemini in a validation role and prevents AI from generating strike decisions.
"""
import logging
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Dict, List, Optional, Tuple

from option_chain import OptionContract
from feature_processor import FeatureSnapshot
from signals import TradeSetup

log = logging.getLogger(__name__)


@dataclass
class DecisionOutcome:
    approved: bool
    reason: str
    expected_value: float = 0.0
    score: float = 0.0


@dataclass
class TradeHistoryEntry:
    instrument: str
    direction: str
    timestamp: datetime
    contract_symbol: str
    pnl: float
    regime: str


class TradeDecisionEngine:
    def __init__(self):
        self.history: deque[TradeHistoryEntry] = deque(maxlen=200)
        self.regime_stats: Dict[str, Dict[str, float]] = {}
        # Online calibration
        self._adaptive_thresholds: Dict[str, float] = {
            'min_score': 40.0,
            'min_confidence': 0.6,
            'min_rr_ratio': 1.5
        }
        self._calibration_window = deque(maxlen=100)  # Rolling window for calibration
        self._last_calibration = datetime.utcnow()

    def _update_calibration(self):
        """Rolling calibration of thresholds based on recent performance."""
        if datetime.utcnow() - self._last_calibration < timedelta(hours=1):
            return  # Calibrate hourly
            
        if len(self._calibration_window) < 20:
            return  # Need minimum samples
            
        # Analyze recent trades
        recent_trades = list(self._calibration_window)
        profitable_trades = [t for t in recent_trades if t.pnl > 0]
        
        if len(profitable_trades) < 5:
            return  # Not enough profitable trades for calibration
            
        # Adaptive score threshold: 80th percentile of profitable trades
        profitable_scores = sorted([t.score for t in profitable_trades])
        if profitable_scores:
            self._adaptive_thresholds['min_score'] = profitable_scores[int(len(profitable_scores) * 0.8)]
            
        # Adaptive confidence: mean of profitable trades
        profitable_confidences = [t.confidence for t in profitable_trades]
        if profitable_confidences:
            self._adaptive_thresholds['min_confidence'] = sum(profitable_confidences) / len(profitable_confidences) * 0.9  # 90% of mean
            
        # Adaptive RR ratio: 60th percentile
        profitable_rr = sorted([t.rr_ratio for t in profitable_trades])
        if profitable_rr:
            self._adaptive_thresholds['min_rr_ratio'] = profitable_rr[int(len(profitable_rr) * 0.6)]
            
        self._last_calibration = datetime.utcnow()
        log.info(f"Updated adaptive thresholds: {self._adaptive_thresholds}")

    def record_trade_outcome(self, instrument: str, direction: str, contract_symbol: str, pnl: float, regime: str, score: float = 0, confidence: float = 0, rr_ratio: float = 0):
        entry = TradeHistoryEntry(
            instrument=instrument,
            direction=direction,
            timestamp=datetime.utcnow(),
            contract_symbol=contract_symbol,
            pnl=pnl,
            regime=regime
        )
        self.history.append(entry)
        
        # Add to calibration window
        calib_entry = type('CalibEntry', (), {
            'pnl': pnl, 'score': score, 'confidence': confidence, 'rr_ratio': rr_ratio
        })()
        self._calibration_window.append(calib_entry)
        
        self._update_regime_stats(regime, pnl)
        self._update_calibration()

    def get_adaptive_thresholds(self) -> Dict[str, float]:
        """Get current adaptive thresholds."""
        return self._adaptive_thresholds.copy()

    def select_strike(
        self,
        setup: TradeSetup,
        candidates: List[OptionContract],
        option_snaps: Dict[str, FeatureSnapshot],
        regime: str,
    ) -> Optional[OptionContract]:
        best_contract: Optional[OptionContract] = None
        best_score = -999.0
        for candidate in candidates:
            snap = option_snaps.get(candidate.token)
            if snap is None:
                continue

            if snap.ltp <= 0 or snap.volume < 10:
                continue

            moneyness = abs(candidate.strike - snap.ltp) / max(snap.ltp, 1)
            maturity = max(getattr(candidate, "days_to_expiry", 1), 1)
            iv_penalty = snap.iv / 100.0
            liquidity_bonus = min(1.0, snap.oi / 1000.0) + min(1.0, snap.volume / 500.0)
            raw_spread_pct = (snap.spread / snap.ltp * 100.0) if snap.ltp > 0 else 0.0
            spread_penalty = min(1.0, raw_spread_pct / 2.0)
            delta_value = snap.option_greeks.get("delta", 0.5) if isinstance(snap.option_greeks, dict) else 0.5
            if candidate.opt_type == "CE":
                delta_score = max(0.0, delta_value)
            else:
                delta_score = max(0.0, abs(delta_value))

            score = (
                100
                - moneyness * 200
                + liquidity_bonus * 20
                - iv_penalty * 40
                - spread_penalty * 30
                + delta_score * 15
                - min(maturity, 10) * 2
            )

            if regime == "volatility_expansion" and delta_value > 0.3:
                score += 5
            if regime == "mean_reverting" and moneyness < 0.04:
                score += 4

            if score > best_score:
                best_score = score
                best_contract = candidate

        if best_contract is not None:
            log.debug("Deterministic strike selected: %s score=%.1f", best_contract.tradingsymbol, best_score)
        return best_contract

    def cluster_check(
        self,
        setup: TradeSetup,
        current_time: datetime,
        recent_trades: List[TradeHistoryEntry],
    ) -> DecisionOutcome:
        same_pair = [t for t in recent_trades if t.instrument == setup.instrument and t.direction == setup.direction]
        if len(same_pair) >= 2:
            last_two = sorted(same_pair, key=lambda x: x.timestamp, reverse=True)[:2]
            if current_time - last_two[0].timestamp < timedelta(minutes=5):
                return DecisionOutcome(False, "Trade clustering detected: too many same-direction trades in short window.")

        recent_any = [t for t in recent_trades if t.instrument == setup.instrument and current_time - t.timestamp < timedelta(minutes=10)]
        if len(recent_any) >= 3:
            return DecisionOutcome(False, "Market has too many recent entries for this instrument.")

        return DecisionOutcome(True, "Trade clustering rules passed.")

    def estimate_expected_value(
        self,
        setup: TradeSetup,
        contract: OptionContract,
        snap: FeatureSnapshot,
        regime: str,
    ) -> DecisionOutcome:
        entry = snap.ltp
        target = setup.target
        stop = setup.stop_loss
        if entry <= 0 or stop <= 0:
            return DecisionOutcome(False, "Invalid entry or stop-loss for EV calculation.")

        win_prob = min(0.65, max(0.25, 0.35 + setup.score / 200.0 + setup.confidence * 0.1))
        if regime == "choppy":
            win_prob *= 0.85
        if regime == "panic":
            win_prob *= 0.75

        loss_prob = 1.0 - win_prob
        reward = max(0.0, target - entry) if setup.direction == "long" else max(0.0, entry - target)
        risk = max(0.0, entry - stop) if setup.direction == "long" else max(0.0, stop - entry)
        if risk <= 0:
            return DecisionOutcome(False, "Zero or negative risk distance, invalid setup.")

        ev = win_prob * reward - loss_prob * risk
        score = (win_prob * 100.0) - (loss_prob * 100.0) - (snap.iv * 0.15)
        reason = (
            f"EV estimate {ev:.4f} based on win_prob {win_prob:.2f}, reward {reward:.2f}, risk {risk:.2f}."
        )
        return DecisionOutcome(ev >= 0.0, reason, expected_value=ev, score=score)

    def record_trade_outcome(
        self,
        instrument: str,
        direction: str,
        contract_symbol: str,
        pnl: float,
        regime: str,
    ) -> None:
        entry = TradeHistoryEntry(
            instrument=instrument,
            direction=direction,
            timestamp=datetime.utcnow(),
            contract_symbol=contract_symbol,
            pnl=pnl,
            regime=regime,
        )
        self.history.append(entry)
        stats = self.regime_stats.setdefault(regime, {"count": 0, "wins": 0, "losses": 0, "net_pnl": 0.0})
        stats["count"] += 1
        if pnl >= 0:
            stats["wins"] += 1
        else:
            stats["losses"] += 1
        stats["net_pnl"] += pnl

    def get_regime_summary(self) -> Dict[str, Dict[str, float]]:
        return {
            regime: {
                "count": data["count"],
                "win_rate": data["wins"] / max(data["count"], 1),
                "avg_pnl": data["net_pnl"] / max(data["count"], 1),
            }
            for regime, data in self.regime_stats.items()
        }
