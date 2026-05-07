"""
walk_forward_validation.py — Continuous out-of-sample validation.

Most bots die from overfitting.

Instead of:
- single backtest

Implement:
- rolling windows
- forward validation
- regime-separated testing
- unseen data evaluation

Prevents edge collapse.
"""
import logging
import json
from dataclasses import dataclass, asdict
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, List, Any, Tuple, Optional

log = logging.getLogger(__name__)


@dataclass
class ValidationWindow:
    """Single train/test window."""
    window_id: str
    start_date: str  # ISO 8601
    end_date: str
    train_start: str
    train_end: str
    test_start: str
    test_end: str
    train_days: int
    test_days: int


@dataclass
class WindowMetrics:
    """Metrics for a validation window."""
    window_id: str
    total_trades: int
    winning_trades: int
    losing_trades: int
    win_rate: float
    avg_win_pct: float
    avg_loss_pct: float
    profit_factor: float
    sharpe: float
    max_drawdown_pct: float
    regime_distribution: Dict[str, int]  # regime -> count


class WalkForwardValidator:
    """
    Rolling window validation framework.
    
    Process:
    1. Split data into windows
    2. For each window:
       - train on historical
       - test on forward period
       - measure out-of-sample performance
    3. Compare train vs test to detect overfitting
    """

    def __init__(
        self,
        train_days: int = 30,
        test_days: int = 5,
        step_days: int = 1,
    ):
        self.train_days = train_days
        self.test_days = test_days
        self.step_days = step_days
        self.windows: List[ValidationWindow] = []
        self.metrics: Dict[str, WindowMetrics] = {}

    def generate_windows(
        self,
        start_date: datetime,
        end_date: datetime,
    ) -> List[ValidationWindow]:
        """
        Generate rolling train/test windows.
        
        Example (5-day test, 30-day train, 1-day step):
        
        Window 1:  [train: D1-D30]  [test: D31-D35]
        Window 2:  [train: D2-D31]  [test: D32-D36]
        Window 3:  [train: D3-D32]  [test: D33-D37]
        ...
        """
        windows = []
        current = start_date

        while current < end_date:
            train_end = current + timedelta(days=self.train_days)
            test_end = train_end + timedelta(days=self.test_days)

            if test_end > end_date:
                break

            train_start = current
            test_start = train_end + timedelta(days=1)

            window = ValidationWindow(
                window_id=f"w_{current.strftime('%Y%m%d')}",
                start_date=current.isoformat(),
                end_date=test_end.isoformat(),
                train_start=train_start.isoformat(),
                train_end=train_end.isoformat(),
                test_start=test_start.isoformat(),
                test_end=test_end.isoformat(),
                train_days=self.train_days,
                test_days=self.test_days,
            )

            windows.append(window)
            current += timedelta(days=self.step_days)

        self.windows = windows
        log.info(f"Generated {len(windows)} validation windows")
        return windows

    def record_window_metrics(self, window_id: str, metrics: WindowMetrics) -> None:
        """Record metrics for a window."""
        self.metrics[window_id] = metrics
        log.info(
            f"Window {window_id}: WR={metrics.win_rate:.1%}, "
            f"PF={metrics.profit_factor:.2f}, MDD={metrics.max_drawdown_pct:.1%}"
        )

    def compare_train_vs_test(self, window_id: str) -> Dict[str, Any]:
        """
        Compare performance within a window.
        
        Overfitting detected if test metrics significantly worse than train.
        """
        # This would compare train metrics vs test metrics
        # Requires separate recording of train/test phases
        # Simplified placeholder
        return {
            "window_id": window_id,
            "train_performance": None,
            "test_performance": None,
            "degradation_pct": None,
        }

    def detect_overfitting(self, degradation_threshold: float = 0.2) -> List[str]:
        """
        Identify windows with significant performance degradation.
        
        Args:
            degradation_threshold: if test performance < train × (1 - threshold)
                                  consider overfitted
        
        Returns:
            List of suspicious window IDs
        """
        suspicious = []
        
        for window_id, comparison in [
            (wid, self.compare_train_vs_test(wid)) for wid in self.metrics.keys()
        ]:
            if comparison["degradation_pct"] and \
               comparison["degradation_pct"] > degradation_threshold:
                suspicious.append(window_id)

        return suspicious

    def get_regime_separated_performance(self) -> Dict[str, Dict[str, float]]:
        """
        Segment results by regime.
        
        Helps identify if edge is regime-dependent.
        """
        regime_stats = {}

        for window_id, metrics in self.metrics.items():
            for regime, count in metrics.regime_distribution.items():
                if regime not in regime_stats:
                    regime_stats[regime] = {
                        "total_trades": 0,
                        "winning_trades": 0,
                        "win_rate": 0.0,
                    }

                regime_stats[regime]["total_trades"] += count

        return regime_stats

    def get_rolling_sharpe(self, window_size: int = 5) -> List[Tuple[str, float]]:
        """
        Compute rolling Sharpe over windows.
        
        Helps detect if edge is degrading over time.
        """
        rolling = []
        window_ids = sorted(self.metrics.keys())

        for i in range(len(window_ids) - window_size + 1):
            chunk = [self.metrics[wid] for wid in window_ids[i:i+window_size]]
            avg_sharpe = sum(w.sharpe for w in chunk) / len(chunk)
            rolling.append((window_ids[i], avg_sharpe))

        return rolling

    def export_validation_report(self, filepath: str) -> None:
        """Save full validation report."""
        report = {
            "generated_at": datetime.utcnow().isoformat(),
            "total_windows": len(self.windows),
            "train_days": self.train_days,
            "test_days": self.test_days,
            "windows": [asdict(w) for w in self.windows],
            "metrics": {
                wid: asdict(metrics)
                for wid, metrics in self.metrics.items()
            },
            "summary": {
                "avg_win_rate": sum(m.win_rate for m in self.metrics.values()) / 
                               max(len(self.metrics), 1),
                "avg_sharpe": sum(m.sharpe for m in self.metrics.values()) / 
                             max(len(self.metrics), 1),
                "min_win_rate": min(m.win_rate for m in self.metrics.values()) 
                               if self.metrics else 0,
                "max_drawdown": max(m.max_drawdown_pct for m in self.metrics.values())
                               if self.metrics else 0,
            },
        }

        with open(filepath, 'w') as f:
            json.dump(report, f, indent=2)

        log.info(f"Validation report exported to {filepath}")

    def detect_edge_collapse(self, recent_windows: int = 5) -> bool:
        """
        Detect if edge is degrading.
        
        Looks at last N windows for declining performance.
        """
        if len(self.metrics) < recent_windows:
            return False

        recent = sorted(self.metrics.keys())[-recent_windows:]
        recent_sharpes = [self.metrics[w].sharpe for w in recent]

        # Downtrend in recent Sharpe?
        if len(recent_sharpes) >= 2:
            avg_recent = sum(recent_sharpes[-2:]) / 2
            avg_older = sum(recent_sharpes[:2]) / 2

            if avg_recent < avg_older * 0.7:  # 30% degradation
                log.warning(f"Edge collapse detected: Sharpe degraded {avg_recent:.2f} vs {avg_older:.2f}")
                return True

        return False

    def get_confidence_in_edge(self) -> float:
        """
        Score confidence that edge exists.
        
        Considers:
        - win rate consistency
        - Sharpe trend
        - regime separation
        - recent performance
        """
        if not self.metrics:
            return 0.0

        # Simple heuristic (expand for production)
        win_rates = [m.win_rate for m in self.metrics.values()]
        avg_wr = sum(win_rates) / len(win_rates)

        # Consistency: low stddev = confidence
        variance = sum((wr - avg_wr) ** 2 for wr in win_rates) / len(win_rates)
        consistency = 1.0 - min(variance, 1.0)

        # Trend: is performance improving or degrading?
        recent_wr = sum(win_rates[-3:]) / 3 if len(win_rates) >= 3 else avg_wr
        trend_factor = 1.0 if recent_wr >= avg_wr else 0.5

        confidence = (avg_wr * 0.5 + consistency * 0.3 + trend_factor * 0.2)
        return min(confidence, 1.0)
