"""
execution_quality.py — tracks order fill quality, latency, spread impact, and slippage.
"""
from dataclasses import dataclass, field
from typing import List, Dict


@dataclass
class ExecutionQualityMetrics:
    latency_ms: float
    spread_pct: float
    slippage_pct: float


class ExecutionQualityTracker:
    def __init__(self):
        self._samples: List[ExecutionQualityMetrics] = []

    def record_execution(self, latency_ms: float, spread_pct: float, slippage_pct: float) -> None:
        self._samples.append(ExecutionQualityMetrics(latency_ms, spread_pct, slippage_pct))

    def get_summary(self) -> Dict[str, float]:
        if not self._samples:
            return {
                "avg_latency_ms": 0.0,
                "max_latency_ms": 0.0,
                "avg_spread_pct": 0.0,
                "avg_slippage_pct": 0.0,
                "sample_count": 0,
            }

        total_latency = sum(sample.latency_ms for sample in self._samples)
        total_spread = sum(sample.spread_pct for sample in self._samples)
        total_slippage = sum(sample.slippage_pct for sample in self._samples)
        count = len(self._samples)
        return {
            "avg_latency_ms": total_latency / count,
            "max_latency_ms": max(sample.latency_ms for sample in self._samples),
            "avg_spread_pct": total_spread / count,
            "avg_slippage_pct": total_slippage / count,
            "sample_count": count,
        }
