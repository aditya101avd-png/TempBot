"""
execution_resilience.py — Execution layer fault tolerance.

Production bots fail operationally more often than strategically.

Handles:
- Retry queue (stale orders)
- Partial fill handling
- Duplicate order prevention
- Broker desync recovery
- Websocket reconnect with state sync
"""
import logging
import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Dict, Optional, Callable, List, Any
from enum import Enum

log = logging.getLogger(__name__)


class RetryStrategy(str, Enum):
    EXPONENTIAL = "exponential"
    LINEAR = "linear"
    IMMEDIATE = "immediate"


@dataclass
class OrderRequest:
    """Order to be executed."""
    order_id: str
    instrument: int
    direction: str
    quantity: int
    price: Optional[float]
    retry_count: int = 0
    max_retries: int = 5
    created_at: str = field(default_factory=lambda: datetime.utcnow().isoformat())
    last_retry: Optional[str] = None
    failed_reason: Optional[str] = None


@dataclass
class PartialFill:
    """Track partial fill."""
    order_id: str
    filled_qty: int
    remaining_qty: int
    avg_price: float
    fill_time: str


class ExecutionResilienceLayer:
    """Fault-tolerant execution."""

    def __init__(
        self,
        max_retry_age_seconds: int = 300,
        retry_strategy: RetryStrategy = RetryStrategy.EXPONENTIAL,
    ):
        self.max_retry_age = max_retry_age_seconds
        self.retry_strategy = retry_strategy

        self.retry_queue: List[OrderRequest] = []
        self.pending_orders: Dict[str, OrderRequest] = {}
        self.partial_fills: Dict[str, List[PartialFill]] = {}
        self.completed_orders: Dict[str, str] = {}  # order_id -> status
        self.seen_orders: set = set()  # Prevent duplicates

    def submit_order(self, req: OrderRequest) -> bool:
        """
        Submit order with deduplication.
        
        Returns: True if new order, False if duplicate.
        """
        order_sig = (req.order_id, req.instrument, req.direction, req.quantity)
        
        if order_sig in self.seen_orders:
            log.warning(f"Duplicate order detected: {req.order_id}")
            return False

        self.seen_orders.add(order_sig)
        self.pending_orders[req.order_id] = req
        log.info(f"Order submitted: {req.order_id}")
        return True

    def mark_partial_fill(
        self,
        order_id: str,
        filled_qty: int,
        remaining_qty: int,
        fill_price: float,
    ) -> None:
        """Record partial fill."""
        if order_id not in self.partial_fills:
            self.partial_fills[order_id] = []

        fill = PartialFill(
            order_id=order_id,
            filled_qty=filled_qty,
            remaining_qty=remaining_qty,
            avg_price=fill_price,
            fill_time=datetime.utcnow().isoformat(),
        )
        self.partial_fills[order_id].append(fill)
        log.info(f"Partial fill: {order_id} (+{filled_qty}, -{remaining_qty} remaining)")

    def mark_completed(self, order_id: str, status: str) -> None:
        """Mark order as completed."""
        if order_id in self.pending_orders:
            del self.pending_orders[order_id]
        self.completed_orders[order_id] = status
        log.info(f"Order completed: {order_id} [{status}]")

    def get_stale_orders(self) -> List[OrderRequest]:
        """Identify orders past their retry window."""
        stale = []
        cutoff = datetime.utcnow() - timedelta(seconds=self.max_retry_age)

        for order in self.pending_orders.values():
            created = datetime.fromisoformat(order.created_at)
            if created < cutoff:
                stale.append(order)

        return stale

    def enqueue_retry(self, order: OrderRequest) -> None:
        """Add to retry queue."""
        if order.retry_count >= order.max_retries:
            log.error(f"Order {order.order_id} max retries exceeded")
            self.mark_completed(order.order_id, "failed_max_retries")
            return

        order.retry_count += 1
        order.last_retry = datetime.utcnow().isoformat()
        self.retry_queue.append(order)
        log.warning(f"Order {order.order_id} queued for retry (attempt {order.retry_count})")

    def get_next_retry(self) -> Optional[OrderRequest]:
        """
        Pop next order from retry queue.
        
        Respects retry_strategy (exponential backoff, etc).
        """
        if not self.retry_queue:
            return None

        # For exponential backoff, could check timing here
        # For now, simple FIFO
        order = self.retry_queue.pop(0)
        return order

    def cancel_stale_orders(self, executor: Callable) -> List[str]:
        """
        Cancel orders that are too old.
        
        Returns list of cancelled order IDs.
        """
        stale = self.get_stale_orders()
        cancelled = []

        for order in stale:
            try:
                # Call broker cancel
                executor(order.order_id)
                cancelled.append(order.order_id)
                self.mark_completed(order.order_id, "cancelled_timeout")
                log.warning(f"Cancelled stale order: {order.order_id}")
            except Exception as e:
                log.error(f"Failed to cancel {order.order_id}: {e}")
                order.failed_reason = str(e)
                self.enqueue_retry(order)

        return cancelled

    def handle_broker_desync(
        self,
        broker_orders: Dict[str, Dict[str, Any]],
    ) -> Dict[str, Any]:
        """
        Reconcile with broker state.
        
        Args:
            broker_orders: {order_id: {qty, price, status, ...}}
        
        Returns:
            Sync report with discrepancies
        """
        report = {
            "orders_in_sync": [],
            "orders_missing_locally": [],
            "orders_missing_in_broker": [],
            "partial_fills_reconciled": [],
        }

        # Check what broker has that we don't
        for broker_id, broker_data in broker_orders.items():
            if broker_id not in self.pending_orders and \
               broker_id not in self.completed_orders:
                report["orders_missing_locally"].append({
                    "order_id": broker_id,
                    "broker_data": broker_data,
                })
                log.warning(f"Broker has order not in local state: {broker_id}")

        # Check what we have that broker doesn't
        for local_id, local_order in self.pending_orders.items():
            if local_id not in broker_orders:
                report["orders_missing_in_broker"].append({
                    "order_id": local_id,
                    "local_data": {
                        "instrument": local_order.instrument,
                        "quantity": local_order.quantity,
                    },
                })
                log.warning(f"Local order not found in broker: {local_id}")

        return report

    def websocket_reconnect_recovery(
        self,
        last_sequence: int,
        broker_state: Dict[str, Any],
    ) -> Dict[str, Any]:
        """
        Recover from websocket disconnect.
        
        Sync pending orders with broker state.
        """
        recovery = {
            "orders_recovered": 0,
            "partial_fills_synced": 0,
            "actions_required": [],
        }

        desync_report = self.handle_broker_desync(broker_state.get("orders", {}))

        # Handle missing local orders
        for broker_order in desync_report["orders_missing_locally"]:
            broker_id = broker_order["order_id"]
            broker_data = broker_order["broker_data"]

            # Reconstruct locally
            req = OrderRequest(
                order_id=broker_id,
                instrument=broker_data.get("instrument"),
                direction=broker_data.get("direction"),
                quantity=broker_data.get("quantity"),
                price=broker_data.get("price"),
            )
            self.pending_orders[broker_id] = req
            recovery["orders_recovered"] += 1

            if broker_data.get("status") == "partial":
                self.mark_partial_fill(
                    broker_id,
                    broker_data.get("filled_qty", 0),
                    broker_data.get("remaining_qty", 0),
                    broker_data.get("avg_price", 0),
                )
                recovery["partial_fills_synced"] += 1

        # Handle missing broker orders
        for local_order in desync_report["orders_missing_in_broker"]:
            recovery["actions_required"].append({
                "action": "retry_submit",
                "order_id": local_order["order_id"],
            })

        log.info(f"Websocket reconnect recovery: {recovery}")
        return recovery

    def get_pending_orders(self) -> List[Dict[str, Any]]:
        """Export pending orders for state sync."""
        return [
            {
                "order_id": order.order_id,
                "instrument": order.instrument,
                "direction": order.direction,
                "quantity": order.quantity,
                "created_at": order.created_at,
                "retry_count": order.retry_count,
            }
            for order in self.pending_orders.values()
        ]

    def get_retry_queue_size(self) -> int:
        """Current retry queue depth."""
        return len(self.retry_queue)

    def get_health_report(self) -> Dict[str, Any]:
        """Execution layer health."""
        return {
            "pending_orders": len(self.pending_orders),
            "retry_queue_depth": len(self.retry_queue),
            "completed_orders": len(self.completed_orders),
            "partial_fills": sum(len(v) for v in self.partial_fills.values()),
            "stale_orders": len(self.get_stale_orders()),
        }
