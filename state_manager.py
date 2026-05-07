"""
state_manager.py — State persistence & recovery.

Survives system crashes:
- Open positions
- SL/targets
- Cooldown state
- Risk counters
- Config versions

Fault-tolerant:
- Atomic writes
- Checkpoints
- Recovery validation
"""
import json
import logging
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Dict, Any, Optional, List

log = logging.getLogger(__name__)


@dataclass
class PositionSnapshot:
    """Minimal state to recover a position."""
    order_id: str
    instrument: int
    direction: str  # long|short
    entry_price: float
    entry_quantity: int
    stop_loss: float
    target: float
    entry_time: str  # ISO 8601
    status: str  # PENDING|ENTERING|ACTIVE|PARTIAL_EXIT|CLOSING|CLOSED
    filled_qty: int
    avg_fill_price: float
    setup_hash: str  # signature for validation
    config_version: str
    regime: str


@dataclass
class RiskSnapshot:
    """Risk state to recover counters."""
    daily_loss_pct: float
    weekly_loss_pct: float
    daily_start_time: str
    weekly_start_time: str
    cooldown_until: Optional[str]  # ISO 8601 or None
    total_trades_today: int
    rejected_trades_today: int
    open_exposure_pct: float


@dataclass
class SystemState:
    """Complete recoverable system state."""
    last_checkpoint: str  # ISO 8601
    checkpoint_version: str
    positions: List[PositionSnapshot]
    risk_state: RiskSnapshot
    config_version: str
    feature_weights_version: str
    strategy_enabled: bool
    paper_mode: bool
    last_sequence: int  # Last event bus sequence processed


class StateManager:
    """Fault-tolerant state persistence."""

    def __init__(self, state_dir: str = "./state"):
        self.state_dir = Path(state_dir)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.positions_file = self.state_dir / "positions.json"
        self.risk_file = self.state_dir / "risk.json"
        self.system_file = self.state_dir / "system_state.json"
        self.checkpoint_file = self.state_dir / "latest_checkpoint.json"

    def save_position(self, pos: PositionSnapshot) -> None:
        """Atomically append position to state."""
        try:
            positions = self._load_positions()
            # Replace or append
            positions = [p for p in positions if p["order_id"] != pos.order_id]
            positions.append(asdict(pos))
            self._atomic_write(self.positions_file, positions)
            log.debug(f"Saved position {pos.order_id}")
        except Exception as e:
            log.error(f"Failed to save position: {e}")

    def save_risk_state(self, risk: RiskSnapshot) -> None:
        """Atomically persist risk counters."""
        try:
            self._atomic_write(self.risk_file, asdict(risk))
            log.debug("Saved risk state")
        except Exception as e:
            log.error(f"Failed to save risk state: {e}")

    def save_checkpoint(self, state: SystemState) -> None:
        """Create full atomic checkpoint."""
        try:
            checkpoint_obj = {
                "last_checkpoint": state.last_checkpoint,
                "checkpoint_version": state.checkpoint_version,
                "positions": [asdict(p) for p in state.positions],
                "risk_state": asdict(state.risk_state),
                "config_version": state.config_version,
                "feature_weights_version": state.feature_weights_version,
                "strategy_enabled": state.strategy_enabled,
                "paper_mode": state.paper_mode,
                "last_sequence": state.last_sequence,
            }
            self._atomic_write(self.checkpoint_file, checkpoint_obj)
            log.info(f"Checkpoint created at {state.last_checkpoint}")
        except Exception as e:
            log.error(f"Checkpoint failed: {e}")

    def recover_checkpoint(self) -> Optional[SystemState]:
        """Attempt to recover from last checkpoint."""
        try:
            if not self.checkpoint_file.exists():
                log.info("No checkpoint found, starting fresh")
                return None

            with open(self.checkpoint_file, 'r') as f:
                data = json.load(f)

            positions = [PositionSnapshot(**p) for p in data.get("positions", [])]
            risk_data = data.get("risk_state", {})
            risk = RiskSnapshot(**risk_data) if risk_data else None

            state = SystemState(
                last_checkpoint=data["last_checkpoint"],
                checkpoint_version=data["checkpoint_version"],
                positions=positions,
                risk_state=risk,
                config_version=data["config_version"],
                feature_weights_version=data["feature_weights_version"],
                strategy_enabled=data.get("strategy_enabled", True),
                paper_mode=data.get("paper_mode", False),
                last_sequence=data.get("last_sequence", 0),
            )
            log.info(f"Recovered checkpoint with {len(positions)} positions")
            return state
        except Exception as e:
            log.error(f"Checkpoint recovery failed: {e}")
            return None

    def remove_position(self, order_id: str) -> None:
        """Remove position from state (closed)."""
        try:
            positions = self._load_positions()
            positions = [p for p in positions if p["order_id"] != order_id]
            self._atomic_write(self.positions_file, positions)
            log.debug(f"Removed position {order_id}")
        except Exception as e:
            log.error(f"Failed to remove position: {e}")

    def get_open_positions(self) -> List[PositionSnapshot]:
        """Load all open positions."""
        try:
            positions = self._load_positions()
            return [
                PositionSnapshot(**p) for p in positions
                if p.get("status") not in ("CLOSED", "FAILED")
            ]
        except Exception as e:
            log.error(f"Failed to load positions: {e}")
            return []

    def _load_positions(self) -> List[Dict]:
        """Load positions file."""
        if not self.positions_file.exists():
            return []
        with open(self.positions_file, 'r') as f:
            return json.load(f)

    def _atomic_write(self, filepath: Path, data: Any) -> None:
        """Write with temp file + rename for atomicity."""
        temp_file = filepath.with_suffix('.tmp')
        with open(temp_file, 'w') as f:
            json.dump(data, f, indent=2)
        temp_file.replace(filepath)

    def cleanup_old_checkpoints(self, keep_count: int = 5) -> None:
        """Keep only N most recent checkpoints."""
        # Implement checkpoint rotation if needed
        pass
