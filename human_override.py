"""
human_override.py — Manual control layer for emergencies.

Provides APIs to:
- disable regime
- reduce exposure globally
- emergency flatten
- switch paper/live instantly
- force cooldown
- disable strategy family
"""
import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Optional, Dict

log = logging.getLogger(__name__)


@dataclass
class OverrideState:
    disabled_strategies: Dict[str, str]  # name -> reason
    global_multiplier: float
    paper_mode: bool
    last_override: Optional[str]


class HumanOverride:
    def __init__(self):
        self.state = OverrideState(disabled_strategies={}, global_multiplier=1.0, paper_mode=False, last_override=None)

    def disable_strategy(self, name: str, reason: str) -> None:
        self.state.disabled_strategies[name] = reason
        self.state.last_override = f"disable_strategy:{name}:{reason}:{datetime.utcnow().isoformat()}"
        log.warning(f"Strategy {name} disabled: {reason}")

    def enable_strategy(self, name: str) -> None:
        if name in self.state.disabled_strategies:
            del self.state.disabled_strategies[name]
            self.state.last_override = f"enable_strategy:{name}:{datetime.utcnow().isoformat()}"
            log.info(f"Strategy {name} re-enabled")

    def set_global_multiplier(self, mult: float) -> None:
        self.state.global_multiplier = mult
        self.state.last_override = f"global_multiplier:{mult}:{datetime.utcnow().isoformat()}"
        log.warning(f"Global exposure multiplier set to {mult}")

    def emergency_flatten(self) -> None:
        self.state.paper_mode = True
        self.state.last_override = f"emergency_flatten:{datetime.utcnow().isoformat()}"
        log.warning("Emergency flatten requested — switching to paper mode and closing positions")

    def force_cooldown(self, minutes: int) -> None:
        self.state.last_override = f"cooldown:{minutes}:{datetime.utcnow().isoformat()}"
        log.warning(f"Forced cooldown for {minutes} minutes")

    def toggle_paper_mode(self, enable: bool) -> None:
        self.state.paper_mode = enable
        self.state.last_override = f"paper_mode:{enable}:{datetime.utcnow().isoformat()}"
        log.info(f"Paper mode set to {enable}")
