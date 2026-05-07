"""
strategy_health.py — Strategy health monitoring.

Production systems continuously ask: Is edge degrading?

Track:
- rolling Sharpe
- rolling expectancy
- hit-rate decay
- drawdown acceleration
- feature degradation detection

And automatically:
- reduce risk
- disable strategy
- paper mode fallback
"""
import logging
from dataclasses import dataclass, field
from collections import deque
from datetime import datetime
from typing import Dict, List, Optional, Deque
from enum import Enum

log = logging.getLogger(__name__)


class HealthStatus(str, Enum):
    EXCELLENT = "excellent"  # All metrics green
    GOOD = "good"  # Some warning signs
    DEGRADED = "degraded"  # Edge weakening
    CRITICAL = "critical"  # Edge likely gone
    DISABLED = "disabled"  # Manually disabled


@dataclass
class HealthMetric:
    """Single health metric."""
    name: str
    value: float
    threshold_warning: float
    threshold_critical: float
    status: str  # green|yellow|red


@dataclass
class StrategyHealthSnapshot:
    """Health snapshot at a point in time."""
    timestamp: str
    overall_status: HealthStatus
    rolling_sharpe: float
    rolling_win_rate: float
    rolling_expectancy: float
    hit_rate_trend: float  # -1 to 1, negative = degrading
    max_drawdown_pct: float
    feature_degradation_scores: Dict[str, float]
    metrics: Dict[str, HealthMetric] = field(default_factory=dict)


class StrategyHealthMonitor:
    """Track strategy performance and health."""

    def __init__(self, window_size: int = 100):
        self.window_size = window_size

        # Rolling windows
        self.trades: Deque = deque(maxlen=window_size)
        self.sharpe_history: Deque = deque(maxlen=window_size)
        self.win_rate_history: Deque = deque(maxlen=window_size)
        self.expectancy_history: Deque = deque(maxlen=window_size)

        self.health_snapshots: List[StrategyHealthSnapshot] = []
        self.feature_tracking: Dict[str, Deque] = {}
        self.status = HealthStatus.GOOD

    def record_trade(
        self,
        pnl: float,
        pnl_pct: float,
        signal_features: Dict[str, float],
    ) -> None:
        """Record completed trade."""
        self.trades.append({
            "pnl": pnl,
            "pnl_pct": pnl_pct,
            "is_win": pnl > 0,
            "features": signal_features,
            "timestamp": datetime.utcnow().isoformat(),
        })

        # Track feature contributions over time
        for feature, value in signal_features.items():
            if feature not in self.feature_tracking:
                self.feature_tracking[feature] = deque(maxlen=window_size)
            self.feature_tracking[feature].append(value)

    def compute_rolling_sharpe(self) -> float:
        """Sharpe ratio over last N trades."""
        if len(self.trades) < 2:
            return 0.0

        returns = [t["pnl_pct"] for t in self.trades]
        mean_return = sum(returns) / len(returns)

        variance = sum((r - mean_return) ** 2 for r in returns) / len(returns)
        stddev = variance ** 0.5

        if stddev == 0:
            return 0.0

        # Annualized approx (assuming 250 trading days)
        sharpe = (mean_return / stddev) * (250 ** 0.5) if stddev > 0 else 0
        self.sharpe_history.append(sharpe)
        return sharpe

    def compute_rolling_win_rate(self) -> float:
        """Win rate over last N trades."""
        if not self.trades:
            return 0.0

        wins = sum(1 for t in self.trades if t["is_win"])
        wr = wins / len(self.trades)
        self.win_rate_history.append(wr)
        return wr

    def compute_rolling_expectancy(self) -> float:
        """Expected value over last N trades."""
        if not self.trades:
            return 0.0

        avg_pnl = sum(t["pnl"] for t in self.trades) / len(self.trades)
        self.expectancy_history.append(avg_pnl)
        return avg_pnl

    def compute_hit_rate_trend(self) -> float:
        """
        Trend in hit rate.
        
        Returns: -1 to 1
        - Negative = degrading
        - Positive = improving
        """
        if len(self.win_rate_history) < 2:
            return 0.0

        rates = list(self.win_rate_history)
        recent = sum(rates[-10:]) / min(10, len(rates))
        older = sum(rates[:10]) / min(10, len(rates))

        trend = (recent - older) / max(older, 0.01)
        return max(-1, min(1, trend))  # Clamp to [-1, 1]

    def compute_max_drawdown(self) -> float:
        """Max drawdown percentage."""
        if not self.trades:
            return 0.0

        cumulative = 0.0
        peak = 0.0
        max_dd = 0.0

        for trade in self.trades:
            cumulative += trade["pnl_pct"]
            if cumulative > peak:
                peak = cumulative
            dd = peak - cumulative
            max_dd = max(max_dd, dd)

        return max_dd * 100

    def detect_feature_degradation(self) -> Dict[str, float]:
        """
        Identify which features are contributing less.
        
        Returns degradation scores per feature (0-1, higher = more degraded).
        """
        degradation = {}

        for feature, values in self.feature_tracking.items():
            if len(values) < 20:
                continue

            values_list = list(values)
            recent_avg = sum(values_list[-10:]) / 10
            older_avg = sum(values_list[:10]) / 10

            if older_avg > 0:
                degradation_score = max(0, 1 - (recent_avg / older_avg))
                degradation[feature] = degradation_score

        return degradation

    def assess_health(self) -> StrategyHealthSnapshot:
        """Comprehensive health assessment."""
        sharpe = self.compute_rolling_sharpe()
        win_rate = self.compute_rolling_win_rate()
        expectancy = self.compute_rolling_expectancy()
        hit_rate_trend = self.compute_hit_rate_trend()
        max_dd = self.compute_max_drawdown()
        feature_deg = self.detect_feature_degradation()

        metrics = {
            "sharpe": HealthMetric(
                name="Sharpe",
                value=sharpe,
                threshold_warning=1.0,
                threshold_critical=0.5,
                status=self._get_status(sharpe, 1.0, 0.5),
            ),
            "win_rate": HealthMetric(
                name="Win Rate",
                value=win_rate,
                threshold_warning=0.55,
                threshold_critical=0.50,
                status=self._get_status(win_rate, 0.55, 0.50),
            ),
            "expectancy": HealthMetric(
                name="Expectancy",
                value=expectancy,
                threshold_warning=0.01,  # 1 rupee positive
                threshold_critical=-0.01,
                status=self._get_status(expectancy, 0.01, -0.01),
            ),
            "max_drawdown": HealthMetric(
                name="Max Drawdown",
                value=max_dd,
                threshold_warning=5.0,  # 5%
                threshold_critical=10.0,  # 10%
                status=self._get_status(-max_dd, -5.0, -10.0),
            ),
            "hit_rate_trend": HealthMetric(
                name="Hit Rate Trend",
                value=hit_rate_trend,
                threshold_warning=-0.1,
                threshold_critical=-0.3,
                status=self._get_status(hit_rate_trend, -0.1, -0.3),
            ),
        }

        # Determine overall status
        red_count = sum(1 for m in metrics.values() if m.status == "red")
        yellow_count = sum(1 for m in metrics.values() if m.status == "yellow")

        if red_count >= 2:
            overall_status = HealthStatus.CRITICAL
        elif red_count >= 1:
            overall_status = HealthStatus.DEGRADED
        elif yellow_count >= 2:
            overall_status = HealthStatus.DEGRADED
        elif yellow_count >= 1:
            overall_status = HealthStatus.GOOD
        else:
            overall_status = HealthStatus.EXCELLENT

        snapshot = StrategyHealthSnapshot(
            timestamp=datetime.utcnow().isoformat(),
            overall_status=overall_status,
            rolling_sharpe=sharpe,
            rolling_win_rate=win_rate,
            rolling_expectancy=expectancy,
            hit_rate_trend=hit_rate_trend,
            max_drawdown_pct=max_dd,
            feature_degradation_scores=feature_deg,
            metrics=metrics,
        )

        self.health_snapshots.append(snapshot)
        self.status = overall_status

        log.info(f"Health assessment: {overall_status.value} (Sharpe={sharpe:.2f}, WR={win_rate:.1%})")

        return snapshot

    def should_reduce_risk(self) -> bool:
        """Should we reduce sizing?"""
        return self.status in (HealthStatus.DEGRADED, HealthStatus.CRITICAL)

    def should_disable_strategy(self) -> bool:
        """Should we disable trading entirely?"""
        return self.status == HealthStatus.CRITICAL

    def should_enable_paper_mode(self) -> bool:
        """Should we switch to paper trading?"""
        return self.status == HealthStatus.CRITICAL

    def get_recommended_size_multiplier(self) -> float:
        """Position size adjustment based on health."""
        if self.status == HealthStatus.EXCELLENT:
            return 1.0
        elif self.status == HealthStatus.GOOD:
            return 1.0
        elif self.status == HealthStatus.DEGRADED:
            return 0.5
        elif self.status == HealthStatus.CRITICAL:
            return 0.0  # Stop trading
        else:  # DISABLED
            return 0.0

    @staticmethod
    def _get_status(value: float, threshold_warning: float, threshold_critical: float) -> str:
        """Determine status based on thresholds."""
        if value >= threshold_warning:
            return "green"
        elif value >= threshold_critical:
            return "yellow"
        else:
            return "red"

    def get_health_report(self) -> Dict:
        """Export health status."""
        latest = self.health_snapshots[-1] if self.health_snapshots else None

        return {
            "status": latest.overall_status.value if latest else None,
            "can_trade": not self.should_disable_strategy(),
            "size_multiplier": self.get_recommended_size_multiplier(),
            "metrics": {
                name: {
                    "value": metric.value,
                    "status": metric.status,
                }
                for name, metric in (latest.metrics.items() if latest else {})
            },
        }
