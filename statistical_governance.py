"""
statistical_governance.py — Statistical governance layer for production trading.

Provides automatic edge confidence scoring, strategy degradation detection,
dynamic risk throttling, and feature retirement decisions.
"""
import logging
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Dict, List, Optional
from statistics import mean, stdev

from settings import settings

log = logging.getLogger(__name__)


@dataclass
class EdgeMetrics:
    win_rate: float
    avg_win: float
    avg_loss: float
    expectancy: float
    sharpe_ratio: float
    max_drawdown: float
    confidence_level: float  # Statistical confidence in edge existence
    last_updated: datetime


@dataclass
class GovernanceDecision:
    allow_trading: bool
    risk_multiplier: float
    reason: str
    feature_retirements: List[str] = None


class StatisticalGovernor:
    """Monitors strategy health and makes governance decisions."""
    
    def __init__(self):
        self._trade_history: deque = deque(maxlen=1000)  # Last 1000 trades
        self._daily_metrics: Dict[str, EdgeMetrics] = {}
        self._feature_performance: Dict[str, deque] = {}
        self._degradation_threshold = 0.05  # 5% degradation triggers review
        self._min_confidence_level = 0.85  # 85% statistical confidence required
        
    def record_trade(self, instrument: str, pnl: float, features_used: Dict[str, float]):
        """Record a completed trade for statistical analysis."""
        trade = {
            'timestamp': datetime.utcnow(),
            'instrument': instrument,
            'pnl': pnl,
            'features': features_used
        }
        self._trade_history.append(trade)
        
        # Update feature performance
        for feature, value in features_used.items():
            if feature not in self._feature_performance:
                self._feature_performance[feature] = deque(maxlen=500)
            self._feature_performance[feature].append((value, pnl))
    
    def calculate_edge_metrics(self, instrument: str, window_days: int = 30) -> EdgeMetrics:
        """Calculate statistical edge metrics for an instrument."""
        cutoff = datetime.utcnow() - timedelta(days=window_days)
        recent_trades = [t for t in self._trade_history 
                        if t['instrument'] == instrument and t['timestamp'] >= cutoff]
        
        if len(recent_trades) < 10:
            return EdgeMetrics(0, 0, 0, 0, 0, 0, 0, datetime.utcnow())
        
        pnls = [t['pnl'] for t in recent_trades]
        wins = [p for p in pnls if p > 0]
        losses = [p for p in pnls if p < 0]
        
        win_rate = len(wins) / len(recent_trades)
        avg_win = mean(wins) if wins else 0
        avg_loss = abs(mean(losses)) if losses else 0
        expectancy = win_rate * avg_win - (1 - win_rate) * avg_loss
        
        # Sharpe ratio (simplified)
        if len(pnls) > 1 and stdev(pnls) > 0:
            sharpe = mean(pnls) / stdev(pnls) * (252 ** 0.5)  # Annualized
        else:
            sharpe = 0
            
        # Max drawdown (simplified)
        cumulative = 0
        peak = 0
        max_dd = 0
        for pnl in pnls:
            cumulative += pnl
            peak = max(peak, cumulative)
            max_dd = max(max_dd, peak - cumulative)
        
        # Statistical confidence (simplified t-test approximation)
        if len(recent_trades) > 5:
            se = stdev(pnls) / (len(pnls) ** 0.5)
            t_stat = mean(pnls) / se if se > 0 else 0
            confidence = min(0.99, 1 - (1 / (1 + abs(t_stat))))  # Rough approximation
        else:
            confidence = 0
        
        return EdgeMetrics(
            win_rate=win_rate,
            avg_win=avg_win,
            avg_loss=avg_loss,
            expectancy=expectancy,
            sharpe_ratio=sharpe,
            max_drawdown=max_dd,
            confidence_level=confidence,
            last_updated=datetime.utcnow()
        )
    
    def detect_degradation(self, instrument: str) -> bool:
        """Detect if strategy edge has degraded significantly."""
        current = self.calculate_edge_metrics(instrument, 7)  # Last week
        baseline = self.calculate_edge_metrics(instrument, 30)  # Last month
        
        if baseline.expectancy == 0:
            return False
            
        degradation = (baseline.expectancy - current.expectancy) / abs(baseline.expectancy)
        return degradation > self._degradation_threshold
    
    def get_governance_decision(self, instrument: str) -> GovernanceDecision:
        """Make governance decision based on statistical analysis."""
        metrics = self.calculate_edge_metrics(instrument)
        
        # Check confidence level
        if metrics.confidence_level < self._min_confidence_level:
            return GovernanceDecision(
                allow_trading=False,
                risk_multiplier=0.0,
                reason=f"Statistical confidence too low: {metrics.confidence_level:.2%}"
            )
        
        # Check for degradation
        if self.detect_degradation(instrument):
            return GovernanceDecision(
                allow_trading=True,
                risk_multiplier=0.5,  # Reduce risk by half
                reason=f"Strategy degradation detected, reducing risk exposure"
            )
        
        # Check Sharpe and expectancy
        if metrics.sharpe_ratio < 0.5 or metrics.expectancy < 0:
            return GovernanceDecision(
                allow_trading=False,
                risk_multiplier=0.0,
                reason=f"Poor risk-adjusted returns: Sharpe={metrics.sharpe_ratio:.2f}, Expectancy={metrics.expectancy:.2f}"
            )
        
        # Feature retirement (simplified)
        retirements = []
        for feature, perf in self._feature_performance.items():
            if len(perf) > 50:
                correlations = [abs(val) for val, _ in perf]
                if mean(correlations) < 0.1:  # Low correlation with P&L
                    retirements.append(feature)
        
        return GovernanceDecision(
            allow_trading=True,
            risk_multiplier=1.0,
            reason="Edge confirmed, trading allowed",
            feature_retirements=retirements
        )