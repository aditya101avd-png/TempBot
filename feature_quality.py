"""
feature_quality.py — Track feature decay, redundancy, and stability.

Works with existing feature_attribution to detect features that stop working.
"""
import logging
from collections import deque
from dataclasses import dataclass
from typing import Dict, Deque, List

log = logging.getLogger(__name__)


@dataclass
class FeatureQuality:
    name: str
    recent_scores: Deque[float]
    degradation_score: float = 0.0


class FeatureQualityEngine:
    def __init__(self, window: int = 200):
        self.window = window
        self.features: Dict[str, FeatureQuality] = {}

    def record_feature(self, feature: str, contribution: float) -> None:
        if feature not in self.features:
            self.features[feature] = FeatureQuality(name=feature, recent_scores=deque(maxlen=self.window))
        self.features[feature].recent_scores.append(contribution)

    def compute_degradation(self) -> Dict[str, float]:
        degradation = {}
        for name, fq in self.features.items():
            vals = list(fq.recent_scores)
            if len(vals) < 20:
                continue
            recent_avg = sum(vals[-10:]) / 10
            older_avg = sum(vals[:10]) / 10
            if older_avg <= 0:
                continue
            deg = max(0.0, 1.0 - (recent_avg / older_avg))
            fq.degradation_score = deg
            degradation[name] = deg
        return degradation

    def get_redundancy_report(self) -> Dict[str, List[str]]:
        """Find groups of features that often move together (very basic).
        """
        # Placeholder: in production would compute correlation matrix
        # For now return empty
        return {}

    def get_stability_scores(self) -> Dict[str, float]:
        return {name: fq.degradation_score for name, fq in self.features.items()}
