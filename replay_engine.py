"""
replay_engine.py — Tick-by-tick deterministic replay.

Capability to:
- Replay entire trading sessions
- Simulate decisions
- Reproduce trades exactly

Required for:
- debugging failures
- validating changes
- understanding P&L

Core idea:
1. Record all ticks + state
2. Replay with deterministic timestamps
3. Run engines through same data
4. Validate decisions match
"""
import json
import logging
from dataclasses import dataclass, asdict
from datetime import datetime
from pathlib import Path
from typing import List, Dict, Any, Optional, Callable

log = logging.getLogger(__name__)


@dataclass
class ReplayTick:
    """Single tick record."""
    timestamp: str  # ISO 8601
    instrument: int
    ltp: float
    bid: float
    ask: float
    volume: int
    oi: int
    iv: float
    delta: float
    sequence: int


@dataclass
class ReplayDecision:
    """Trade decision record."""
    timestamp: str
    sequence: int
    decision_type: str  # entry|exit|reject
    setup: Dict[str, Any]
    regime: str
    confidence: float
    accepted: bool
    reason: str


@dataclass
class ReplayFill:
    """Fill record."""
    timestamp: str
    sequence: int
    order_id: str
    instrument: int
    filled_qty: int
    fill_price: float
    fill_latency_ms: float


class ReplayRecorder:
    """Record ticks, decisions, fills for replay."""

    def __init__(self, record_dir: str = "./replay_records"):
        self.record_dir = Path(record_dir)
        self.record_dir.mkdir(parents=True, exist_ok=True)

        self.session_id = datetime.utcnow().strftime("%Y%m%d_%H%M%S")
        self.ticks_file = self.record_dir / f"ticks_{self.session_id}.jsonl"
        self.decisions_file = self.record_dir / f"decisions_{self.session_id}.jsonl"
        self.fills_file = self.record_dir / f"fills_{self.session_id}.jsonl"
        self.metadata_file = self.record_dir / f"metadata_{self.session_id}.json"

    def record_tick(self, tick: ReplayTick) -> None:
        """Append tick."""
        self._append(self.ticks_file, asdict(tick))

    def record_decision(self, decision: ReplayDecision) -> None:
        """Append decision."""
        self._append(self.decisions_file, asdict(decision))

    def record_fill(self, fill: ReplayFill) -> None:
        """Append fill."""
        self._append(self.fills_file, asdict(fill))

    def finalize_session(self, metadata: Dict[str, Any]) -> None:
        """Close session with metadata."""
        metadata["session_id"] = self.session_id
        metadata["created_at"] = datetime.utcnow().isoformat()
        metadata["ticks_file"] = str(self.ticks_file)
        metadata["decisions_file"] = str(self.decisions_file)
        metadata["fills_file"] = str(self.fills_file)

        with open(self.metadata_file, 'w') as f:
            json.dump(metadata, f, indent=2)

        log.info(f"Session finalized: {self.session_id}")

    @staticmethod
    def _append(filepath: Path, entry: Dict) -> None:
        """Atomic append."""
        with open(filepath, 'a') as f:
            f.write(json.dumps(entry) + '\n')


class ReplayPlayer:
    """Replay recorded session."""

    def __init__(self, session_id: str, record_dir: str = "./replay_records"):
        self.session_id = session_id
        self.record_dir = Path(record_dir)
        self.ticks: List[ReplayTick] = []
        self.decisions: List[ReplayDecision] = []
        self.fills: List[ReplayFill] = []
        self._load_session()

    def _load_session(self) -> None:
        """Load all records."""
        ticks_file = self.record_dir / f"ticks_{self.session_id}.jsonl"
        decisions_file = self.record_dir / f"decisions_{self.session_id}.jsonl"
        fills_file = self.record_dir / f"fills_{self.session_id}.jsonl"

        if ticks_file.exists():
            with open(ticks_file, 'r') as f:
                for line in f:
                    self.ticks.append(ReplayTick(**json.loads(line)))

        if decisions_file.exists():
            with open(decisions_file, 'r') as f:
                for line in f:
                    self.decisions.append(ReplayDecision(**json.loads(line)))

        if fills_file.exists():
            with open(fills_file, 'r') as f:
                for line in f:
                    self.fills.append(ReplayFill(**json.loads(line)))

        log.info(
            f"Loaded session {self.session_id}: "
            f"{len(self.ticks)} ticks, {len(self.decisions)} decisions, "
            f"{len(self.fills)} fills"
        )

    async def replay(
        self,
        tick_handler: Callable,
        speed: float = 1.0,
    ) -> Dict[str, Any]:
        """
        Replay session tick by tick.
        
        Args:
            tick_handler: async function(ReplayTick) -> None
            speed: 1.0 = real-time, >1 = faster
        
        Returns:
            Replay statistics
        """
        if not self.ticks:
            log.warning("No ticks to replay")
            return {}

        start_time = datetime.utcnow()
        last_timestamp = None

        for i, tick in enumerate(self.ticks):
            if last_timestamp:
                # Simulate realistic timing
                import asyncio
                delay = (datetime.fromisoformat(tick.timestamp) -
                        datetime.fromisoformat(last_timestamp)).total_seconds()
                delay_ms = delay / speed
                await asyncio.sleep(delay_ms / 1000)

            await tick_handler(tick)
            last_timestamp = tick.timestamp

            if (i + 1) % 100 == 0:
                log.debug(f"Replayed {i + 1}/{len(self.ticks)} ticks")

        elapsed = (datetime.utcnow() - start_time).total_seconds()
        return {
            "session_id": self.session_id,
            "ticks_replayed": len(self.ticks),
            "decisions_recorded": len(self.decisions),
            "fills_recorded": len(self.fills),
            "elapsed_seconds": elapsed,
            "speed_factor": speed,
        }

    def get_decision_trace(self, order_id: Optional[str] = None) -> List[Dict]:
        """Get decision history, optionally filtered by order."""
        if order_id:
            return [
                asdict(d) for d in self.decisions
                if d.decision_type == "entry" and
                   d.setup.get("order_id") == order_id
            ]
        return [asdict(d) for d in self.decisions]

    def get_fill_trace(self, order_id: Optional[str] = None) -> List[Dict]:
        """Get fill history."""
        if order_id:
            return [asdict(f) for f in self.fills if f.order_id == order_id]
        return [asdict(f) for f in self.fills]

    def compare_decisions(
        self,
        other_session_id: str,
    ) -> Dict[str, Any]:
        """
        Compare decisions between two sessions.
        
        Helps validate determinism.
        """
        other = ReplayPlayer(other_session_id, self.record_dir)

        if len(self.decisions) != len(other.decisions):
            return {
                "match": False,
                "reason": "Different number of decisions",
                "count_self": len(self.decisions),
                "count_other": len(other.decisions),
            }

        mismatches = []
        for i, (d1, d2) in enumerate(zip(self.decisions, other.decisions)):
            if d1.decision_type != d2.decision_type or d1.accepted != d2.accepted:
                mismatches.append({
                    "index": i,
                    "d1": asdict(d1),
                    "d2": asdict(d2),
                })

        return {
            "match": len(mismatches) == 0,
            "total_decisions": len(self.decisions),
            "mismatches": len(mismatches),
            "mismatch_details": mismatches[:10],  # First 10
        }
