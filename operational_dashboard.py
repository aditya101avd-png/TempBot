"""
operational_dashboard.py — Backend for operational dashboard.

Exposes internal health and status for frontend to render.

Endpoints are intentionally minimal; frontend consumes via websocket or REST.
"""
import logging
from typing import Dict, Any

log = logging.getLogger(__name__)


class OperationalDashboardBackend:
    def __init__(self, components: Dict[str, Any]):
        """Components: dict of running engine instances to query."""
        self.components = components

    def get_system_overview(self) -> Dict[str, Any]:
        """Aggregate key health metrics."""
        overview = {}

        # Example: strategy health
        if "strategy_health" in self.components:
            overview["strategy_health"] = self.components["strategy_health"].get_health_report()

        if "circuit_breaker" in self.components:
            overview["breaker_status"] = self.components["circuit_breaker"].get_status_report()

        if "latency_metrics" in self.components:
            overview["latency"] = self.components["latency_metrics"].compute().__dict__

        if "execution_resilience" in self.components:
            overview["execution"] = self.components["execution_resilience"].get_health_report()

        if "portfolio_exposure" in self.components:
            overview["exposure"] = self.components["portfolio_exposure"].get_exposure_report(1000000)

        log.debug("Operational overview requested")
        return overview

    def get_detailed_component(self, name: str) -> Dict[str, Any]:
        """Get full dump of a component for debugging."""
        comp = self.components.get(name)
        if not comp:
            return {"error": "component_not_found"}

        # Naive dump via __dict__ for simplicity
        return {"component": name, "state": comp.__dict__}
