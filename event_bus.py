"""
event_bus.py — Production event-driven pub/sub architecture.

Every engine publishes events instead of direct calls.
Subscribers react independently.

Benefits:
- Loose coupling (engines don't know about each other)
- Async scalability (easy to defer)
- Replay capability (events are immutable records)
- Debugging (event trace = full execution path)
- Distributed ready (events can cross process boundaries)
"""
import asyncio
import logging
import json
from dataclasses import dataclass, asdict
from datetime import datetime
from enum import Enum
from typing import Callable, List, Dict, Any, Optional

log = logging.getLogger(__name__)


class EventType(str, Enum):
    # ── Market Events ────────────────────────────────────────────────────
    TICK_RECEIVED = "tick_received"
    REGIME_CHANGED = "regime_changed"
    REGIME_TRANSITION = "regime_transition"

    # ── Signal Events ────────────────────────────────────────────────────
    SIGNAL_GENERATED = "signal_generated"
    SIGNAL_REJECTED = "signal_rejected"

    # ── Decision Events ──────────────────────────────────────────────────
    ENTRY_APPROVED = "entry_approved"
    ENTRY_REJECTED = "entry_rejected"

    # ── Execution Events ─────────────────────────────────────────────────
    ORDER_PLACED = "order_placed"
    ORDER_FILLED = "order_filled"
    ORDER_PARTIAL_FILLED = "order_partial_filled"
    ORDER_REJECTED = "order_rejected"
    ORDER_CANCELLED = "order_cancelled"
    ORDER_RETRY = "order_retry"

    # ── Position Events ──────────────────────────────────────────────────
    POSITION_OPENED = "position_opened"
    POSITION_MODIFIED = "position_modified"
    POSITION_CLOSED = "position_closed"
    POSITION_FAILED = "position_failed"

    # ── Risk Events ──────────────────────────────────────────────────────
    KILL_SWITCH_TRIGGERED = "kill_switch_triggered"
    CIRCUIT_BREAKER_TRIGGERED = "circuit_breaker_triggered"
    DAILY_LOSS_LIMIT_HIT = "daily_loss_limit_hit"
    WEEKLY_DRAWDOWN_HIT = "weekly_drawdown_hit"
    COOLDOWN_ACTIVATED = "cooldown_activated"

    # ── Health Events ────────────────────────────────────────────────────
    STRATEGY_HEALTH_DEGRADED = "strategy_health_degraded"
    FEATURE_DEGRADED = "feature_degraded"
    EXECUTION_QUALITY_DEGRADED = "execution_quality_degraded"
    EDGE_COLLAPSED = "edge_collapsed"

    # ── System Events ────────────────────────────────────────────────────
    SYSTEM_INITIALIZED = "system_initialized"
    SYSTEM_SHUTDOWN = "system_shutdown"
    WEBSOCKET_CONNECTED = "websocket_connected"
    WEBSOCKET_DISCONNECTED = "websocket_disconnected"
    BROKER_DESYNC_DETECTED = "broker_desync_detected"
    STATE_RECOVERED = "state_recovered"


@dataclass
class Event:
    """Immutable event record."""
    event_type: EventType
    timestamp: str  # ISO 8601
    sequence: int  # Global sequence counter
    source: str  # Which engine generated this
    data: Dict[str, Any]
    
    def to_json(self) -> str:
        return json.dumps({
            "event_type": self.event_type.value,
            "timestamp": self.timestamp,
            "sequence": self.sequence,
            "source": self.source,
            "data": self.data,
        })

    @staticmethod
    def from_json(json_str: str) -> "Event":
        obj = json.loads(json_str)
        return Event(
            event_type=EventType(obj["event_type"]),
            timestamp=obj["timestamp"],
            sequence=obj["sequence"],
            source=obj["source"],
            data=obj["data"],
        )


class EventBus:
    """
    Central event dispatcher.
    
    Pub/Sub with:
    - async subscribers
    - event replay capability
    - optional persistence
    """

    def __init__(self, persist_events: bool = True):
        self._subscribers: Dict[EventType, List[Callable]] = {}
        self._event_log: List[Event] = []
        self._sequence_counter = 0
        self._persist = persist_events
        self._lock = asyncio.Lock()

    async def subscribe(self, event_type: EventType, handler: Callable) -> None:
        """Register async handler for event type."""
        if event_type not in self._subscribers:
            self._subscribers[event_type] = []
        self._subscribers[event_type].append(handler)
        log.debug(f"Subscribed {handler.__name__} to {event_type.value}")

    async def publish(self, event_type: EventType, source: str, data: Dict[str, Any]) -> Event:
        """
        Publish event to all subscribers.
        
        Returns the Event object for tracing/replay.
        """
        async with self._lock:
            self._sequence_counter += 1
            event = Event(
                event_type=event_type,
                timestamp=datetime.utcnow().isoformat() + "Z",
                sequence=self._sequence_counter,
                source=source,
                data=data,
            )

        # Log event for replay
        if self._persist:
            self._event_log.append(event)

        # Publish to all subscribers (fire-and-forget async)
        if event_type in self._subscribers:
            tasks = []
            for handler in self._subscribers[event_type]:
                tasks.append(asyncio.create_task(handler(event)))
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)

        log.info(f"Event #{event.sequence}: {event_type.value} from {source}")
        return event

    def get_event_log(self) -> List[Event]:
        """Return full event history (for replay)."""
        return self._event_log.copy()

    def get_events_since(self, sequence: int) -> List[Event]:
        """Return events after a given sequence number."""
        return [e for e in self._event_log if e.sequence > sequence]

    def save_events_to_file(self, filepath: str) -> None:
        """Persist events to JSONL."""
        with open(filepath, 'a') as f:
            for event in self._event_log:
                f.write(event.to_json() + '\n')
        log.info(f"Saved {len(self._event_log)} events to {filepath}")

    def load_events_from_file(self, filepath: str) -> None:
        """Load events from JSONL."""
        try:
            with open(filepath, 'r') as f:
                for line in f:
                    if line.strip():
                        event = Event.from_json(line)
                        self._event_log.append(event)
                        self._sequence_counter = max(self._sequence_counter, event.sequence)
            log.info(f"Loaded {len(self._event_log)} events from {filepath}")
        except FileNotFoundError:
            log.warning(f"Event file not found: {filepath}")

    def clear_log(self) -> None:
        """Clear in-memory event log."""
        self._event_log.clear()


# Global event bus instance
_event_bus: Optional[EventBus] = None


def get_event_bus() -> EventBus:
    """Get or create global event bus."""
    global _event_bus
    if _event_bus is None:
        _event_bus = EventBus(persist_events=True)
    return _event_bus


async def publish_event(event_type: EventType, source: str, data: Dict[str, Any]) -> Event:
    """Convenience function to publish to global bus."""
    return await get_event_bus().publish(event_type, source, data)
