"""
microstructure_model.py — Exchange microstructure modeling for scalping.

Models queue positioning, fill probability estimation, liquidity consumption,
and spread regime classification for better execution.
"""
import logging
from dataclasses import dataclass
from typing import Dict, List, Optional
from collections import deque

from feature_processor import FeatureSnapshot

log = logging.getLogger(__name__)


@dataclass
class MicrostructureAnalysis:
    queue_position: float  # Estimated position in order book queue [0,1]
    fill_probability: float  # Probability of getting filled at current price
    liquidity_score: float  # Available liquidity for consumption
    spread_regime: str  # 'tight', 'normal', 'wide', 'illiquid'
    slippage_estimate: float  # Expected slippage in ticks


class MicrostructureModel:
    """Models exchange microstructure for scalping execution."""
    
    def __init__(self):
        self._spread_history: Dict[int, deque] = {}
        self._volume_profile: Dict[int, deque] = {}
        
    def analyze_microstructure(self, snap: FeatureSnapshot, order_size: int, direction: str) -> MicrostructureAnalysis:
        """Analyze current market microstructure for execution planning."""
        
        # Spread regime classification
        spread_regime = self._classify_spread_regime(snap.spread, snap.ltp, snap.instrument)
        
        # Queue position estimation
        queue_position = self._estimate_queue_position(snap, order_size, direction)
        
        # Fill probability
        fill_prob = self._estimate_fill_probability(snap, order_size, direction, queue_position)
        
        # Liquidity score
        liquidity_score = self._calculate_liquidity_score(snap, order_size)
        
        # Slippage estimate
        slippage = self._estimate_slippage(snap, order_size, direction, spread_regime)
        
        return MicrostructureAnalysis(
            queue_position=queue_position,
            fill_probability=fill_prob,
            liquidity_score=liquidity_score,
            spread_regime=spread_regime,
            slippage_estimate=slippage
        )
    
    def _classify_spread_regime(self, spread: float, ltp: float, instrument: int) -> str:
        """Classify spread regime based on historical context."""
        if instrument not in self._spread_history:
            self._spread_history[instrument] = deque(maxlen=100)
        
        self._spread_history[instrument].append(spread / ltp)
        
        if len(self._spread_history[instrument]) < 10:
            return 'normal'
            
        spreads = list(self._spread_history[instrument])
        avg_spread = sum(spreads) / len(spreads)
        current_pct = spread / ltp
        
        if current_pct < avg_spread * 0.5:
            return 'tight'
        elif current_pct > avg_spread * 2.0:
            return 'wide'
        elif current_pct > avg_spread * 5.0:
            return 'illiquid'
        else:
            return 'normal'
    
    def _estimate_queue_position(self, snap: FeatureSnapshot, order_size: int, direction: str) -> float:
        """Estimate position in order book queue."""
        # Simplified: based on depth imbalance and order size vs available liquidity
        depth_imbalance = snap.depth_imbalance
        
        if direction == 'long':
            # For buys, positive imbalance means more bids, better queue position
            base_position = 0.5 + depth_imbalance * 0.3
        else:
            # For sells, negative imbalance means more asks, better queue position
            base_position = 0.5 - depth_imbalance * 0.3
            
        # Adjust for order size vs available volume
        available_volume = snap.volume if snap.volume > 0 else 1000
        size_ratio = min(order_size / available_volume, 1.0)
        position_penalty = size_ratio * 0.4  # Large orders get worse queue position
        
        return max(0.0, min(1.0, base_position - position_penalty))
    
    def _estimate_fill_probability(self, snap: FeatureSnapshot, order_size: int, direction: str, queue_position: float) -> float:
        """Estimate probability of order fill."""
        base_prob = 0.8  # Base fill probability
        
        # Adjust for queue position
        position_factor = 1.0 - queue_position * 0.5  # Better position = higher prob
        
        # Adjust for spread regime
        spread_regime = self._classify_spread_regime(snap.spread, snap.ltp, snap.instrument)
        regime_factors = {
            'tight': 1.2,
            'normal': 1.0,
            'wide': 0.7,
            'illiquid': 0.3
        }
        regime_factor = regime_factors.get(spread_regime, 1.0)
        
        # Adjust for order size
        size_factor = max(0.1, 1.0 - (order_size / 10000))  # Large orders harder to fill
        
        # Adjust for volatility (IV)
        vol_factor = 1.0
        if hasattr(snap, 'iv') and snap.iv > 0:
            vol_factor = min(1.5, snap.iv / 20.0)  # Higher vol = better fills
            
        probability = base_prob * position_factor * regime_factor * size_factor * vol_factor
        return max(0.0, min(1.0, probability))
    
    def _calculate_liquidity_score(self, snap: FeatureSnapshot, order_size: int) -> float:
        """Calculate available liquidity score."""
        # Based on OI, volume, and depth
        oi_score = min(1.0, snap.oi / 5000.0) if snap.oi > 0 else 0.0
        volume_score = min(1.0, snap.volume / 5000.0) if snap.volume > 0 else 0.0
        
        # Depth score from order book
        depth_score = (1.0 + snap.depth_imbalance) / 2.0  # Convert [-1,1] to [0,1]
        
        # Size-adjusted liquidity
        size_penalty = min(1.0, order_size / 5000.0)
        
        liquidity = (oi_score * 0.4 + volume_score * 0.4 + depth_score * 0.2) / size_penalty
        return max(0.0, min(1.0, liquidity))
    
    def _estimate_slippage(self, snap: FeatureSnapshot, order_size: int, direction: str, spread_regime: str) -> float:
        """Estimate expected slippage in price points."""
        base_slippage = snap.spread * 0.5  # Half spread as base
        
        # Adjust for regime
        regime_multipliers = {
            'tight': 0.5,
            'normal': 1.0,
            'wide': 2.0,
            'illiquid': 5.0
        }
        regime_mult = regime_multipliers.get(spread_regime, 1.0)
        
        # Adjust for order size
        size_mult = 1.0 + (order_size / 10000.0) * 2.0  # Large orders = more slippage
        
        # Adjust for volatility
        vol_mult = 1.0
        if hasattr(snap, 'iv'):
            vol_mult = 1.0 + (snap.iv / 100.0) * 0.5
            
        return base_slippage * regime_mult * size_mult * vol_mult