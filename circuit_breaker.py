"""
circuit_breaker.py — Graduated risk reduction via circuit breakers.

Different from kill switch (binary).

Layered breakers:
┌────────────────────┬──────────────┐
│ Trigger            │ Action       │
├────────────────────┼──────────────┤
│ latency spike      │ reduce size  │
│ slippage spike     │ reject new   │
│ regime instability │ tighten SL   │
│ API degradation    │ paper mode   │
│ abnormal losses    │ freeze exec  │
└────────────────────┴──────────────┘

Not just ON/OFF but graduated responses.
"""
import logging
from enum import Enum
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Dict, Optional, List

log = logging.getLogger(__name__)


class BreakerState(str, Enum):
    HEALTHY = "healthy"  # Normal operation
    DEGRADED = "degraded"  # Reduced capacity
    CRITICAL = "critical"  # Minimal operation
    FROZEN = "frozen"  # No new trades


class BreakerType(str, Enum):
    LATENCY = "latency"
    SLIPPAGE = "slippage"
    REGIME_STABILITY = "regime_stability"
    API_HEALTH = "api_health"
    LOSS_ACCELERATION = "loss_acceleration"


@dataclass
class BreakerThresholds:
    """Trigger points for each breaker."""
    latency_p99_ms: float = 500.0  # ms
    latency_spike_ratio: float = 3.0  # vs baseline
    slippage_pct_threshold: float = 0.15  # 15 bps
    slippage_spike_ratio: float = 2.5
    regime_transition_severity: float = 0.5  # Confidence drop
    api_error_rate: float = 0.05  # 5%
    daily_loss_acceleration: float = 2.0  # 2x rolling average


@dataclass
class CircuitBreaker:
    """Single circuit breaker."""
    breaker_type: BreakerType
    state: BreakerState
    threshold: float
    current_value: float
    triggered_at: Optional[str]
    triggered_count: int
    recovery_attempts: int


class CircuitBreakerManager:
    """Manage all breakers, coordinate responses."""

    def __init__(self, thresholds: Optional[BreakerThresholds] = None):
        self.thresholds = thresholds or BreakerThresholds()
        self.breakers: Dict[BreakerType, CircuitBreaker] = {
            BreakerType.LATENCY: CircuitBreaker(
                breaker_type=BreakerType.LATENCY,
                state=BreakerState.HEALTHY,
                threshold=self.thresholds.latency_p99_ms,
                current_value=0.0,
                triggered_at=None,
                triggered_count=0,
                recovery_attempts=0,
            ),
            BreakerType.SLIPPAGE: CircuitBreaker(
                breaker_type=BreakerType.SLIPPAGE,
                state=BreakerState.HEALTHY,
                threshold=self.thresholds.slippage_pct_threshold,
                current_value=0.0,
                triggered_at=None,
                triggered_count=0,
                recovery_attempts=0,
            ),
            BreakerType.REGIME_STABILITY: CircuitBreaker(
                breaker_type=BreakerType.REGIME_STABILITY,
                state=BreakerState.HEALTHY,
                threshold=self.thresholds.regime_transition_severity,
                current_value=1.0,
                triggered_at=None,
                triggered_count=0,
                recovery_attempts=0,
            ),
            BreakerType.API_HEALTH: CircuitBreaker(
                breaker_type=BreakerType.API_HEALTH,
                state=BreakerState.HEALTHY,
                threshold=self.thresholds.api_error_rate,
                current_value=0.0,
                triggered_at=None,
                triggered_count=0,
                recovery_attempts=0,
            ),
            BreakerType.LOSS_ACCELERATION: CircuitBreaker(
                breaker_type=BreakerType.LOSS_ACCELERATION,
                state=BreakerState.HEALTHY,
                threshold=self.thresholds.daily_loss_acceleration,
                current_value=1.0,
                triggered_at=None,
                triggered_count=0,
                recovery_attempts=0,
            ),
        }

    def report_latency(self, p99_ms: float, baseline_ms: float = 100) -> None:
        """Report latency metric."""
        spike_ratio = p99_ms / max(baseline_ms, 1)
        breaker = self.breakers[BreakerType.LATENCY]
        breaker.current_value = p99_ms

        if spike_ratio > self.thresholds.latency_spike_ratio or \
           p99_ms > self.thresholds.latency_p99_ms:
            self._trigger_breaker(BreakerType.LATENCY, f"Latency {p99_ms:.0f}ms spike")

    def report_slippage(self, slippage_pct: float, baseline_pct: float = 0.05) -> None:
        """Report slippage metric."""
        spike_ratio = slippage_pct / max(baseline_pct, 0.01)
        breaker = self.breakers[BreakerType.SLIPPAGE]
        breaker.current_value = slippage_pct

        if spike_ratio > self.thresholds.slippage_spike_ratio or \
           slippage_pct > self.thresholds.slippage_pct_threshold:
            self._trigger_breaker(BreakerType.SLIPPAGE, f"Slippage {slippage_pct:.3f}% spike")

    def report_regime_transition(self, confidence_drop: float) -> None:
        """Report regime transition/instability."""
        breaker = self.breakers[BreakerType.REGIME_STABILITY]
        breaker.current_value = max(0, 1.0 - confidence_drop)

        if confidence_drop > self.thresholds.regime_transition_severity:
            self._trigger_breaker(
                BreakerType.REGIME_STABILITY,
                f"Regime instability, confidence drop {confidence_drop:.2f}"
            )

    def report_api_error_rate(self, error_rate: float) -> None:
        """Report broker API error rate."""
        breaker = self.breakers[BreakerType.API_HEALTH]
        breaker.current_value = error_rate

        if error_rate > self.thresholds.api_error_rate:
            self._trigger_breaker(BreakerType.API_HEALTH, f"API error rate {error_rate:.1%}")

    def report_loss_acceleration(self, ratio: float) -> None:
        """
        Report loss acceleration ratio.
        
        ratio = current_loss_rate / historical_average
        """
        breaker = self.breakers[BreakerType.LOSS_ACCELERATION]
        breaker.current_value = ratio

        if ratio > self.thresholds.daily_loss_acceleration:
            self._trigger_breaker(
                BreakerType.LOSS_ACCELERATION,
                f"Loss acceleration {ratio:.1f}x baseline"
            )

    def _trigger_breaker(self, breaker_type: BreakerType, reason: str) -> None:
        """Trigger a breaker."""
        breaker = self.breakers[breaker_type]
        old_state = breaker.state

        breaker.triggered_count += 1
        breaker.triggered_at = datetime.utcnow().isoformat()

        # Graduated response
        if breaker.triggered_count == 1:
            breaker.state = BreakerState.DEGRADED
        elif breaker.triggered_count == 2:
            breaker.state = BreakerState.CRITICAL
        elif breaker.triggered_count >= 3:
            breaker.state = BreakerState.FROZEN

        log.warning(
            f"Breaker {breaker_type.value}: "
            f"{old_state.value} → {breaker.state.value} ({reason})"
        )

    def get_current_state(self) -> BreakerState:
        """Return most critical active breaker state."""
        states = [b.state for b in self.breakers.values()]

        if BreakerState.FROZEN in states:
            return BreakerState.FROZEN
        if BreakerState.CRITICAL in states:
            return BreakerState.CRITICAL
        if BreakerState.DEGRADED in states:
            return BreakerState.DEGRADED
        return BreakerState.HEALTHY

    def get_position_size_multiplier(self) -> float:
        """
        Position size adjustment based on breaker state.
        
        Healthy: 1.0x
        Degraded: 0.5x
        Critical: 0.25x
        Frozen: 0.0x
        """
        state = self.get_current_state()

        if state == BreakerState.HEALTHY:
            return 1.0
        elif state == BreakerState.DEGRADED:
            return 0.5
        elif state == BreakerState.CRITICAL:
            return 0.25
        else:  # FROZEN
            return 0.0

    def should_accept_new_trades(self) -> bool:
        """Can we enter new trades?"""
        return self.get_current_state() != BreakerState.FROZEN

    def get_execution_tightness(self) -> Dict[str, float]:
        """Get tightened thresholds based on breaker state."""
        state = self.get_current_state()

        if state == BreakerState.HEALTHY:
            return {"sl_buffer": 1.0, "max_slippage": 1.0, "max_latency": 1.0}
        elif state == BreakerState.DEGRADED:
            return {"sl_buffer": 0.7, "max_slippage": 0.7, "max_latency": 0.5}
        elif state == BreakerState.CRITICAL:
            return {"sl_buffer": 0.5, "max_slippage": 0.3, "max_latency": 0.25}
        else:  # FROZEN
            return {"sl_buffer": 0.0, "max_slippage": 0.0, "max_latency": 0.0}

    def get_status_report(self) -> Dict:
        """Full status of all breakers."""
        return {
            "overall_state": self.get_current_state().value,
            "position_size_multiplier": self.get_position_size_multiplier(),
            "accept_new_trades": self.should_accept_new_trades(),
            "breakers": {
                btype.value: {
                    "state": breaker.state.value,
                    "current_value": breaker.current_value,
                    "threshold": breaker.threshold,
                    "triggered_count": breaker.triggered_count,
                    "triggered_at": breaker.triggered_at,
                }
                for btype, breaker in self.breakers.items()
            },
        }

    def reset_breaker(self, breaker_type: BreakerType) -> None:
        """Attempt recovery of a breaker."""
        breaker = self.breakers[breaker_type]
        breaker.recovery_attempts += 1

        if breaker.recovery_attempts >= 3:
            breaker.state = BreakerState.HEALTHY
            breaker.triggered_count = 0
            log.info(f"Breaker {breaker_type.value} reset after {breaker.recovery_attempts} attempts")
        else:
            log.info(f"Recovery attempt {breaker.recovery_attempts}/3 for {breaker_type.value}")

    def reset_all_breakers(self) -> None:
        """Reset all breakers (use with caution)."""
        for breaker in self.breakers.values():
            breaker.state = BreakerState.HEALTHY
            breaker.triggered_count = 0
            breaker.recovery_attempts = 0
        log.warning("All breakers reset")
