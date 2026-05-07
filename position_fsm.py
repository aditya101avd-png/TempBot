"""
position_fsm.py — Position lifecycle finite-state machine.

Every trade follows deterministic state transitions:

States:
  PENDING → ENTERING → PARTIAL_FILLED → ACTIVE
  ACTIVE → PARTIAL_EXIT → TRAILING → CLOSING → CLOSED
  
Or failure path:
  * → FAILED → RECOVERING

This removes execution chaos.
"""
import logging
from enum import Enum
from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional, Dict, List

log = logging.getLogger(__name__)


class PositionState(str, Enum):
    PENDING = "pending"  # Order created, awaiting broker
    ENTERING = "entering"  # Order sent, partial fill possible
    PARTIAL_FILLED = "partial_filled"  # Some qty filled, more pending
    ACTIVE = "active"  # Full entry filled, managing position
    TRAILING = "trailing"  # SL moved up, following momentum
    PARTIAL_EXIT = "partial_exit"  # Exiting incrementally
    CLOSING = "closing"  # Final exit order sent
    CLOSED = "closed"  # Position fully closed
    FAILED = "failed"  # Execution error
    RECOVERING = "recovering"  # Attempting to recover from error


class PositionEvent(str, Enum):
    # Entry events
    CREATED = "created"
    ORDER_SENT = "order_sent"
    PARTIAL_FILL = "partial_fill"
    FULL_FILL = "full_fill"
    
    # Active events
    SL_TRAILED = "sl_trailed"
    TARGET_ADJUSTED = "target_adjusted"
    
    # Exit events
    EXIT_SIGNAL = "exit_signal"
    PARTIAL_EXIT = "partial_exit"
    FULL_EXIT = "full_exit"
    
    # Error events
    FILL_REJECTED = "fill_rejected"
    CANCEL_FAILED = "cancel_failed"
    TIMEOUT = "timeout"
    BROKER_ERROR = "broker_error"
    
    # Recovery
    RECOVERY_STARTED = "recovery_started"
    RECOVERY_SUCCESS = "recovery_success"
    RECOVERY_FAILED = "recovery_failed"


@dataclass
class PositionEvent:
    """Track state transitions."""
    from_state: PositionState
    to_state: PositionState
    event_type: str
    timestamp: str
    details: Dict = field(default_factory=dict)


class PositionFSM:
    """Position lifecycle state machine."""

    # State transition rules
    TRANSITIONS = {
        PositionState.PENDING: {
            PositionEvent.ORDER_SENT: PositionState.ENTERING,
            PositionEvent.FILL_REJECTED: PositionState.FAILED,
        },
        PositionState.ENTERING: {
            PositionEvent.PARTIAL_FILL: PositionState.PARTIAL_FILLED,
            PositionEvent.FULL_FILL: PositionState.ACTIVE,
            PositionEvent.FILL_REJECTED: PositionState.FAILED,
            PositionEvent.TIMEOUT: PositionState.FAILED,
        },
        PositionState.PARTIAL_FILLED: {
            PositionEvent.PARTIAL_FILL: PositionState.PARTIAL_FILLED,
            PositionEvent.FULL_FILL: PositionState.ACTIVE,
            PositionEvent.CANCEL_FAILED: PositionState.FAILED,
        },
        PositionState.ACTIVE: {
            PositionEvent.SL_TRAILED: PositionState.TRAILING,
            PositionEvent.EXIT_SIGNAL: PositionState.CLOSING,
            PositionEvent.TIMEOUT: PositionState.FAILED,
        },
        PositionState.TRAILING: {
            PositionEvent.SL_TRAILED: PositionState.TRAILING,
            PositionEvent.EXIT_SIGNAL: PositionState.CLOSING,
            PositionEvent.TIMEOUT: PositionState.FAILED,
        },
        PositionState.CLOSING: {
            PositionEvent.PARTIAL_EXIT: PositionState.PARTIAL_EXIT,
            PositionEvent.FULL_EXIT: PositionState.CLOSED,
            PositionEvent.CANCEL_FAILED: PositionState.FAILED,
        },
        PositionState.PARTIAL_EXIT: {
            PositionEvent.PARTIAL_EXIT: PositionState.PARTIAL_EXIT,
            PositionEvent.FULL_EXIT: PositionState.CLOSED,
            PositionEvent.TIMEOUT: PositionState.FAILED,
        },
        PositionState.CLOSED: {},  # Terminal state
        PositionState.FAILED: {
            PositionEvent.RECOVERY_STARTED: PositionState.RECOVERING,
        },
        PositionState.RECOVERING: {
            PositionEvent.RECOVERY_SUCCESS: PositionState.ACTIVE,
            PositionEvent.RECOVERY_FAILED: PositionState.FAILED,
        },
    }

    def __init__(self, order_id: str):
        self.order_id = order_id
        self.current_state = PositionState.PENDING
        self.history: List[PositionEvent] = []
        self.created_at = datetime.utcnow().isoformat()

    def transition(self, event_type: str, details: Dict) -> bool:
        """
        Attempt state transition.
        
        Returns True if valid, False if invalid.
        """
        allowed = self.TRANSITIONS.get(self.current_state, {})
        
        if event_type not in allowed:
            log.warning(
                f"Invalid transition: {self.order_id} "
                f"{self.current_state.value} -> {event_type}"
            )
            return False

        new_state = allowed[event_type]
        
        # Record transition
        transition = PositionEvent(
            from_state=self.current_state,
            to_state=new_state,
            event_type=event_type,
            timestamp=datetime.utcnow().isoformat(),
            details=details,
        )
        self.history.append(transition)
        
        old_state = self.current_state
        self.current_state = new_state
        
        log.info(
            f"Position {self.order_id}: {old_state.value} -> "
            f"{new_state.value} ({event_type})"
        )
        
        return True

    def is_entry_phase(self) -> bool:
        """Still entering position?"""
        return self.current_state in (
            PositionState.PENDING,
            PositionState.ENTERING,
            PositionState.PARTIAL_FILLED,
        )

    def is_active(self) -> bool:
        """Position is open and being managed?"""
        return self.current_state in (
            PositionState.ACTIVE,
            PositionState.TRAILING,
        )

    def is_exit_phase(self) -> bool:
        """Exiting position?"""
        return self.current_state in (
            PositionState.CLOSING,
            PositionState.PARTIAL_EXIT,
        )

    def is_closed(self) -> bool:
        """Position fully resolved?"""
        return self.current_state in (
            PositionState.CLOSED,
            PositionState.FAILED,
        )

    def get_lifecycle(self) -> str:
        """Human-readable lifecycle description."""
        return f"{self.current_state.value} (entered {self.created_at})"

    def can_recover(self) -> bool:
        """Can we attempt recovery?"""
        return self.current_state == PositionState.FAILED

    def get_transition_history(self) -> List[Dict]:
        """Export history for auditing."""
        return [
            {
                "from": t.from_state.value,
                "to": t.to_state.value,
                "event": t.event_type,
                "timestamp": t.timestamp,
                "details": t.details,
            }
            for t in self.history
        ]
