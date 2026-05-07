"""
portfolio_exposure.py — Portfolio-level risk management.

Currently manage individual trade risk.

Need portfolio risk:
- directional exposure (net longs vs shorts)
- correlation exposure
- gamma exposure
- vega exposure
- regime concentration

Example:
5 bullish trades across indices ≠ diversification.
"""
import logging
from dataclasses import dataclass, field
from typing import Dict, List, Optional
from enum import Enum

log = logging.getLogger(__name__)


class ExposureType(str, Enum):
    DIRECTIONAL = "directional"
    CORRELATION = "correlation"
    GAMMA = "gamma"
    VEGA = "vega"
    REGIME = "regime"


@dataclass
class PositionExposure:
    """Exposure characteristics of a position."""
    order_id: str
    instrument: int
    instrument_name: str
    direction: str  # long|short
    quantity: int
    current_price: float
    
    # Greeks
    delta: float
    gamma: float
    vega: float
    
    # Regime
    regime: str
    regime_confidence: float


@dataclass
class PortfolioExposure:
    """Aggregated portfolio exposure."""
    total_positions: int
    net_directional_exposure: float  # % of portfolio
    long_exposure: float
    short_exposure: float
    
    long_count: int
    short_count: int
    
    sector_concentration: Dict[str, float]  # sector -> %
    regime_concentration: Dict[str, int]  # regime -> count
    
    total_delta: float
    total_gamma: float
    total_vega: float
    
    max_correlation_pair: Optional[tuple] = None
    max_correlation_value: float = 0.0


class PortfolioExposureManager:
    """Track and control portfolio-level exposure."""

    def __init__(self, max_directional_exposure_pct: float = 60.0):
        self.max_directional_exposure = max_directional_exposure_pct
        self.positions: Dict[str, PositionExposure] = {}
        self.exposure_history: List[PortfolioExposure] = []

    def add_position(self, position: PositionExposure) -> None:
        """Add position to portfolio tracking."""
        self.positions[position.order_id] = position
        log.debug(f"Added position {position.order_id} ({position.instrument_name})")

    def remove_position(self, order_id: str) -> None:
        """Remove closed position."""
        if order_id in self.positions:
            del self.positions[order_id]

    def compute_portfolio_exposure(self, portfolio_value: float) -> PortfolioExposure:
        """
        Compute aggregated portfolio exposure.
        
        Args:
            portfolio_value: total portfolio size
        
        Returns:
            PortfolioExposure snapshot
        """
        if not self.positions:
            return PortfolioExposure(
                total_positions=0,
                net_directional_exposure=0.0,
                long_exposure=0.0,
                short_exposure=0.0,
                long_count=0,
                short_count=0,
                sector_concentration={},
                regime_concentration={},
                total_delta=0.0,
                total_gamma=0.0,
                total_vega=0.0,
            )

        long_notional = 0.0
        short_notional = 0.0
        long_count = 0
        short_count = 0

        total_delta = 0.0
        total_gamma = 0.0
        total_vega = 0.0

        sector_notional: Dict[str, float] = {}
        regime_counts: Dict[str, int] = {}

        for pos in self.positions.values():
            notional = pos.quantity * pos.current_price

            if pos.direction == "long":
                long_notional += notional
                long_count += 1
            else:
                short_notional += notional
                short_count += 1

            # Greeks aggregation
            total_delta += pos.delta
            total_gamma += pos.gamma
            total_vega += pos.vega

            # Sector tracking
            sector = self._get_sector(pos.instrument_name)
            sector_notional[sector] = sector_notional.get(sector, 0) + notional

            # Regime concentration
            regime = pos.regime
            regime_counts[regime] = regime_counts.get(regime, 0) + 1

        net_notional = long_notional - short_notional
        net_directional_pct = (net_notional / portfolio_value * 100) if portfolio_value else 0

        long_exposure_pct = (long_notional / portfolio_value * 100) if portfolio_value else 0
        short_exposure_pct = (short_notional / portfolio_value * 100) if portfolio_value else 0

        # Sector concentration as %
        sector_concentration = {
            sector: (notional / portfolio_value * 100)
            for sector, notional in sector_notional.items()
        } if portfolio_value else {}

        exposure = PortfolioExposure(
            total_positions=len(self.positions),
            net_directional_exposure=net_directional_pct,
            long_exposure=long_exposure_pct,
            short_exposure=short_exposure_pct,
            long_count=long_count,
            short_count=short_count,
            sector_concentration=sector_concentration,
            regime_concentration=regime_counts,
            total_delta=total_delta,
            total_gamma=total_gamma,
            total_vega=total_vega,
        )

        self.exposure_history.append(exposure)
        return exposure

    def check_directional_limit(self, new_exposure: PortfolioExposure) -> bool:
        """
        Check if adding this position respects directional limit.
        """
        if abs(new_exposure.net_directional_exposure) > self.max_directional_exposure:
            log.warning(
                f"Directional limit exceeded: {new_exposure.net_directional_exposure:.1f}% "
                f"> {self.max_directional_exposure}%"
            )
            return False
        return True

    def get_correlation_concentration(self) -> Dict[str, float]:
        """
        Identify highly correlated positions.
        
        Returns dict of instrument pairs and correlation.
        """
        correlation = {}

        instruments = list(set(p.instrument for p in self.positions.values()))

        for i, inst1 in enumerate(instruments):
            for inst2 in instruments[i+1:]:
                # Placeholder: compute actual correlation from historical prices
                # For now, return dummy value
                pair_key = f"{inst1}_{inst2}"
                correlation[pair_key] = 0.5

        return correlation

    def get_regime_concentration_risk(self) -> Dict[str, float]:
        """
        Identify regime concentration risk.
        
        All trades bullish in trending market = high risk.
        """
        regime_counts = {}
        total_positions = len(self.positions)

        for pos in self.positions.values():
            regime = pos.regime
            regime_counts[regime] = regime_counts.get(regime, 0) + 1

        regime_concentration = {
            regime: (count / total_positions)
            for regime, count in regime_counts.items()
        } if total_positions else {}

        return regime_concentration

    def check_sector_concentration_limit(self, limit_pct: float = 40.0) -> bool:
        """Check if any sector exceeds limit."""
        sector_concentration = {}

        total_notional = sum(
            p.quantity * p.current_price for p in self.positions.values()
        )

        for pos in self.positions.values():
            sector = self._get_sector(pos.instrument_name)
            notional = pos.quantity * pos.current_price
            sector_concentration[sector] = (
                sector_concentration.get(sector, 0) + notional
            )

        for sector, notional in sector_concentration.items():
            pct = (notional / total_notional * 100) if total_notional else 0
            if pct > limit_pct:
                log.warning(f"Sector {sector} concentration {pct:.1f}% exceeds {limit_pct}%")
                return False

        return True

    def get_exposure_report(self, portfolio_value: float) -> Dict:
        """Full exposure report."""
        exposure = self.compute_portfolio_exposure(portfolio_value)

        return {
            "timestamp": self._get_timestamp(),
            "total_positions": exposure.total_positions,
            "net_directional_exposure_pct": exposure.net_directional_exposure,
            "long_exposure_pct": exposure.long_exposure,
            "short_exposure_pct": exposure.short_exposure,
            "position_count": {
                "longs": exposure.long_count,
                "shorts": exposure.short_count,
            },
            "greeks": {
                "delta": exposure.total_delta,
                "gamma": exposure.total_gamma,
                "vega": exposure.total_vega,
            },
            "sector_concentration": exposure.sector_concentration,
            "regime_concentration": exposure.regime_concentration,
            "limits_respected": self.check_directional_limit(exposure) and
                               self.check_sector_concentration_limit(),
        }

    @staticmethod
    def _get_sector(instrument_name: str) -> str:
        """Extract sector from instrument name."""
        # Example: NIFTY -> indices, BANKNIFTY -> indices
        if "NIFTY" in instrument_name.upper():
            return "indices"
        elif "BANK" in instrument_name.upper():
            return "banking"
        else:
            return "other"

    @staticmethod
    def _get_timestamp() -> str:
        """Get current ISO timestamp."""
        from datetime import datetime
        return datetime.utcnow().isoformat() + "Z"
