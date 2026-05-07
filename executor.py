"""
Phase 4: Execution layer.
RiskManager  — position sizing, daily loss limits, max open trades
OrderExecutor — Kite order placement (paper + live)
TradeJournal  — full trade log with AI reasoning
"""
import asyncio
import json
import logging
import uuid
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Callable, Dict, List, Optional

from kiteconnect import KiteConnect

from execution_quality import ExecutionQualityTracker
from risk_engine import RiskManager
from signals import TradeSetup
from settings import settings

log = logging.getLogger(__name__)




# ─── Order Executor ───────────────────────────────────────────────────────────
@dataclass
class Order:
    id: str
    instrument: int
    underlying_instrument: int
    direction: str
    qty: int
    entry: float
    stop_loss: float
    target: float
    lot_size: int
    initial_qty: int
    status: str = "pending"     # pending|open|closed|rejected
    fill_price: Optional[float] = None
    exit_price: Optional[float] = None
    pnl: float = 0.0
    kite_order_id: Optional[str] = None
    kite_sl_id: Optional[str] = None
    ts_open: str = field(default_factory=lambda: datetime.utcnow().isoformat())
    ts_close: Optional[str] = None
    closed_qty: int = 0
    booked_stage: int = 0
    peak_price: float = 0.0
    trailing_stop: Optional[float] = None

    def remaining_qty(self) -> int:
        return self.initial_qty - self.closed_qty

    def direction_sign(self) -> int:
        return 1 if self.direction == "long" else -1


class OrderExecutor:
    def __init__(self, risk: RiskManager, exit_callback: Optional[Callable] = None):
        self.risk = risk
        self._kite: Optional[KiteConnect] = None
        self._open_orders: Dict[str, Order] = {}
        self._paper = settings.risk.paper_trading
        self._exit_callback = exit_callback
        self._quality_tracker = ExecutionQualityTracker()

        if not self._paper:
            self._kite = KiteConnect(api_key=settings.kite.api_key)
            self._kite.set_access_token(settings.kite.access_token)

    async def execute(
        self,
        setup: TradeSetup,
        qty: int,
        tradingsymbol: str,
        exchange: str = "NSE",
        lot_size: int = 1,
        risk_amount: float = 0.0,
        option_token: Optional[int] = None,
        spread_pct: float = 0.0,
        slippage_pct: float = 0.0,
    ) -> Optional[Order]:
        ltp = (setup.entry_zone[0] + setup.entry_zone[1]) / 2
        start_time = datetime.utcnow()
        order = Order(
            id=str(uuid.uuid4())[:8],
            instrument=option_token if option_token is not None else setup.instrument,
            underlying_instrument=setup.instrument,
            direction=setup.direction,
            qty=qty,
            entry=ltp,
            stop_loss=setup.stop_loss,
            target=setup.target,
            lot_size=lot_size,
            initial_qty=qty,
            peak_price=ltp,
        )

        if self._paper:
            order.fill_price = ltp
            order.status = "open"
            self._open_orders[order.id] = order
            self.risk.on_trade_open(order, risk_amount)
            latency_ms = (datetime.utcnow() - start_time).total_seconds() * 1000
            self._quality_tracker.record_execution(latency_ms, spread_pct, slippage_pct)
            log.info(f"[PAPER] Executed {setup.direction.upper()} {qty} {tradingsymbol} @ {ltp:.2f} "
                     f"SL:{setup.stop_loss:.2f} TGT:{setup.target:.2f} "
                     f"risk_amt={risk_amount:.2f} lot_size={lot_size}")
            return order

        try:
            kite_direction = "BUY" if setup.direction == "long" else "SELL"
            entry_id = self._kite.place_order(
                tradingsymbol=tradingsymbol,
                exchange=exchange,
                transaction_type=kite_direction,
                quantity=qty,
                product=self._kite.PRODUCT_MIS,
                order_type=self._kite.ORDER_TYPE_MARKET,
                variety=self._kite.VARIETY_REGULAR,
            )
            order.kite_order_id = entry_id
            order.fill_price = ltp

            latency_ms = (datetime.utcnow() - start_time).total_seconds() * 1000
            self._quality_tracker.record_execution(latency_ms, spread_pct, slippage_pct)

            sl_direction = "SELL" if setup.direction == "long" else "BUY"
            sl_id = self._kite.place_order(
                tradingsymbol=tradingsymbol,
                exchange=exchange,
                transaction_type=sl_direction,
                quantity=qty,
                product=self._kite.PRODUCT_MIS,
                order_type=self._kite.ORDER_TYPE_SL,
                trigger_price=setup.stop_loss,
                variety=self._kite.VARIETY_REGULAR,
            )
            order.kite_sl_id = sl_id
            order.status = "open"
            self._open_orders[order.id] = order
            self.risk.on_trade_open(order, risk_amount)
            log.info(f"[LIVE] {kite_direction} {qty} {tradingsymbol} @ market. Entry ID:{entry_id} SL ID:{sl_id} "
                     f"risk_amt={risk_amount:.2f} lot_size={lot_size}")
            return order

        except Exception as e:
            self.risk._kill_switch = True
            log.error(f"Order execution failed: {e} — kill switch engaged")
            order.status = "rejected"
            return None

    async def _close_order(self, oid: str, order: Order, ltp: float, reason: str):
        qty = order.remaining_qty()
        order.exit_price = ltp
        order.ts_close = datetime.utcnow().isoformat()
        order.status = "closed"
        pnl = order.direction_sign() * (ltp - order.fill_price) * qty
        order.pnl += pnl
        self.risk.on_trade_close(pnl, order=order)
        log.info(f"[{'PAPER' if self._paper else 'LIVE'}] Order {oid} closed ({reason}) qty={qty} pnl={order.pnl:+.2f}")
        if self._exit_callback:
            profit_pct = order.direction_sign() * (ltp - order.fill_price) / max(order.fill_price, 1) * 100
            await self._exit_callback(order, reason, ltp, order.pnl, profit_pct)
        del self._open_orders[oid]

    async def _partial_close(self, order: Order, ltp: float, qty_to_close: int, reason: str):
        if qty_to_close <= 0 or qty_to_close > order.remaining_qty():
            return
        pnl = order.direction_sign() * (ltp - order.fill_price) * qty_to_close
        order.closed_qty += qty_to_close
        order.pnl += pnl
        self.risk.on_trade_close(pnl, order=order, qty=qty_to_close, partial=True)
        log.info(f"[PAPER] Partial close {order.id} qty={qty_to_close} reason={reason} partial_pnl={pnl:+.2f}")
        if order.remaining_qty() <= 0:
            order.status = "closed"
            order.exit_price = ltp
            order.ts_close = datetime.utcnow().isoformat()
            del self._open_orders[order.id]

    async def check_exits(self, ltp_map: Dict[int, float]):
        for oid, order in list(self._open_orders.items()):
            if order.status != "open":
                continue
            ltp = ltp_map.get(order.instrument)
            if ltp is None:
                continue

            order.peak_price = max(order.peak_price, ltp)
            profit_pct = order.direction_sign() * (ltp - order.fill_price) / max(order.fill_price, 1) * 100
            hold_seconds = (datetime.utcnow() - datetime.fromisoformat(order.ts_open)).total_seconds()

            if self._paper:
                if order.booked_stage == 0 and profit_pct >= 10:
                    qty_to_book = max(int(order.remaining_qty() * 0.3 / order.lot_size) * order.lot_size, order.lot_size)
                    qty_to_book = min(qty_to_book, order.remaining_qty())
                    await self._partial_close(order, ltp, qty_to_book, "profit_book_10pct")
                    order.booked_stage = 1

                if order.booked_stage <= 1 and profit_pct >= 20:
                    order.stop_loss = order.fill_price
                    order.booked_stage = 2
                    log.info(f"[PAPER] Breakeven stop set for {oid} at {order.stop_loss:.2f}")

                if order.booked_stage <= 2 and profit_pct >= 30:
                    if order.direction == "long":
                        order.trailing_stop = order.peak_price * 0.93
                    else:
                        order.trailing_stop = order.peak_price * 1.07
                    order.booked_stage = 3
                    log.info(f"[PAPER] Trailing stop activated for {oid} at {order.trailing_stop:.2f}")

                if order.trailing_stop is not None:
                    if (order.direction == "long" and ltp <= order.trailing_stop) or \
                       (order.direction == "short" and ltp >= order.trailing_stop):
                        await self._close_order(oid, order, ltp, "trailing_stop")
                        continue

            if hold_seconds >= 600:
                await self._close_order(oid, order, ltp, "time_stop_10min")
                continue

            if hold_seconds >= 300 and profit_pct < 3:
                await self._close_order(oid, order, ltp, "time_stop_min5_low_pnl")
                continue

            if order.direction == "long":
                if ltp <= order.stop_loss:
                    await self._close_order(oid, order, ltp, "stop_loss")
                    continue
                if profit_pct >= settings.risk.scalp_target_pct:
                    await self._close_order(oid, order, ltp, "target")
                    continue
            else:
                if ltp >= order.stop_loss:
                    await self._close_order(oid, order, ltp, "stop_loss")
                    continue
                if profit_pct >= settings.risk.scalp_target_pct:
                    await self._close_order(oid, order, ltp, "target")
                    continue

            if hold_seconds >= settings.risk.scalp_max_hold_minutes * 60:
                await self._close_order(oid, order, ltp, "time_stop_max_hold")

    def get_quality_summary(self) -> dict:
        return self._quality_tracker.get_summary()


# ─── Trade Journal ───────────────────────────────────────────────────────────
@dataclass
class JournalEntry:
    order: Order
    setup: TradeSetup
    validation_reasoning: str
    ai_explanation: str
    narration_at_entry: str
    regime: str
    signals: List[str]
    ts: str = field(default_factory=lambda: datetime.utcnow().isoformat())


class TradeJournal:
    def __init__(self, path: str = "trade_journal.jsonl"):
        self._path = path
        self._entries: List[JournalEntry] = []

    def record(self, entry: JournalEntry):
        self._entries.append(entry)
        # Append to disk as JSONL for easy analysis
        with open(self._path, "a") as f:
            f.write(json.dumps({
                "ts": entry.ts,
                "order_id": entry.order.id,
                "instrument": entry.order.instrument,
                "direction": entry.order.direction,
                "qty": entry.order.qty,
                "fill_price": entry.order.fill_price,
                "exit_price": entry.order.exit_price,
                "pnl": entry.order.pnl,
                "status": entry.order.status,
                "score": entry.setup.score,
                "regime": entry.regime,
                "signals": entry.signals,
                "feature_attribution": entry.setup.feature_attribution,
                "validation": entry.validation_reasoning,
                "ai_explanation": entry.ai_explanation,
                "narration": entry.narration_at_entry,
            }) + "\n")
        log.info(f"Journal entry recorded: {entry.order.id} PnL={entry.order.pnl}")

    def summary(self) -> dict:
        closed = [e for e in self._entries if e.order.status == "closed"]
        if not closed:
            return {"trades": 0}
        pnls = [e.order.pnl or 0 for e in closed]
        winners = [p for p in pnls if p > 0]
        return {
            "trades": len(closed),
            "win_rate": len(winners) / len(pnls),
            "total_pnl": sum(pnls),
            "avg_pnl": sum(pnls) / len(pnls),
            "best": max(pnls),
            "worst": min(pnls),
        }
