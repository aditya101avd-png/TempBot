"""
latency_metrics.py — Real latency metrics (p50,p95,p99,jitter).

Collects latencies and computes percentiles and jitter.
"""
import time
import statistics
from collections import deque
from dataclasses import dataclass
from typing import Deque, List


@dataclass
class LatencyStats:
    count: int
    p50_ms: float
    p95_ms: float
    p99_ms: float
    mean_ms: float
    std_ms: float
    jitter_ms: float


class LatencyMetrics:
    def __init__(self, window: int = 1000):
        self.window = window
        self.latencies: Deque[float] = deque(maxlen=window)

    def add_latency(self, ms: float) -> None:
        self.latencies.append(ms)

    def compute(self) -> LatencyStats:
        lat = list(self.latencies)
        if not lat:
            return LatencyStats(0, 0, 0, 0, 0, 0, 0)

        lat_sorted = sorted(lat)
        p50 = lat_sorted[int(len(lat_sorted) * 0.5)]
        p95 = lat_sorted[int(len(lat_sorted) * 0.95)]
        p99 = lat_sorted[int(len(lat_sorted) * 0.99)]
        mean = statistics.mean(lat)
        std = statistics.pstdev(lat)

        # jitter as p95 - p50
        jitter = p95 - p50

        return LatencyStats(
            count=len(lat),
            p50_ms=p50,
            p95_ms=p95,
            p99_ms=p99,
            mean_ms=mean,
            std_ms=std,
            jitter_ms=jitter,
        )
