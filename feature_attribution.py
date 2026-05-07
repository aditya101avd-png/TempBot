"""
feature_attribution.py — dedicated attribution layer.
Stores per-trade feature contributions and applies simple redundancy reduction.
"""
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Dict, Optional


@dataclass
class FeatureAttribution:
    contributions: Dict[str, float] = field(default_factory=lambda: defaultdict(float))
    groups: Dict[str, int] = field(default_factory=lambda: defaultdict(int))

    def add(self, feature: str, value: float, group: Optional[str] = None) -> None:
        if group:
            self.groups[group] += 1
            dampener = 1.0 / max(self.groups[group] ** 0.5, 1.0)
            self.contributions[feature] += value * dampener
        else:
            self.contributions[feature] += value

    def penalty(self, feature: str, value: float) -> None:
        self.contributions[feature] += value

    def get(self) -> Dict[str, float]:
        return dict(self.contributions)

    def total(self) -> float:
        return sum(self.contributions.values())

    def merge(self, other: "FeatureAttribution") -> None:
        for feature, value in other.contributions.items():
            self.contributions[feature] += value
        for group, count in other.groups.items():
            self.groups[group] += count
