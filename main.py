"""
main.py — Orchestrator for index option scalping across 4 indices.

Flow per tick:
  Spot tick  → FeatureProcessor → RegimeDetector → OrderflowDetector
             → SignalEngine (score setup)
             → OptionChainManager.update_ltp() (keep ATM±2 subscribed)
             → SetupValidator (Gemini approve/reject)
             → StrikeSelector (Gemini picks best CE or PE from 5 candidates)
             → RiskManager → OrderExecutor (buy the option)
             → ScalpExitMonitor (exit at +15% / -30% / 15min / 3:15pm)

  Option tick → FeatureProcessor → OptionsFlowEngine.update_strike()
              → ScalpExitMonitor checks live PnL
"""
import asyncio
import logging
import signal
import sys
from datetime import datetime, time as dtime

import uvicorn

from settings import settings, validate_settings
from kite_stream import KiteStream
from tick_store import TickStore
from feature_processor import FeatureProcessor
from orderflow import OrderflowDetector
from options_flow import OptionsFlowEngine
from regime import RegimeDetector
from signals import SignalEngine
from gemini_client import GeminiClient
from narrator import MarketNarrator, SetupValidator, StrategyAdapter
from executor import OrderExecutor, TradeJournal, JournalEntry
from risk_engine import RiskManager
from decision_engine import TradeDecisionEngine
from option_chain import OptionChainManager, INDEX_DEFS
from strike_selector import StrikeSelector
from server import app, update_state, broadcast_event
from event_bus import get_event_bus, EventType, publish_event
from journaling import get_journal
from state_manager import StateManager
from config_version import get_config_manager
from circuit_breaker import CircuitBreaker
from statistical_governance import StatisticalGovernor
from microstructure_model import MicrostructureModel

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(name)s] %(levelname)s — %(message)s",
    handlers=[logging.StreamHandler(), logging.FileHandler("trading.log")]
)
log = logging.getLogger(__name__)

# ── IST helpers ───────────────────────────────────────────────────────────────
def ist_now() -> datetime:
    from datetime import timezone, timedelta
    return datetime.now(timezone(timedelta(hours=5, minutes=30)))

def market_open() -> bool:
    t = ist_now().time()
    return dtime(9, 15) <= t <= dtime(15, 25)

def force_exit_time() -> bool:
    t = ist_now().time()
    h, m = map(int, settings.risk.force_exit_time.split(":"))
    return t >= dtime(h, m)


class TradingSystem:
    def __init__(self):
        self._shadow_mode = settings.get('shadow_mode', False)  # Live decisions, no real execution
        self._divergence_log = []  # Track divergences between shadow and live
        # Phase 1
        self.stream = KiteStream()
        self.store = TickStore()
        self.features = FeatureProcessor()

        # Phase 2
        self.orderflow = OrderflowDetector()
        self.options_flow = OptionsFlowEngine()
        self.regime_detector = RegimeDetector()
        self.signals_engine = SignalEngine()

        # Phase 3
        self.gemini = GeminiClient()
        self.narrator = MarketNarrator(self.gemini)
        self.validator = SetupValidator(self.gemini)
        self.adapter = StrategyAdapter(self.gemini)
        self.strike_selector = StrikeSelector()
        self.decision_engine = TradeDecisionEngine()

        # Option chain
        self.chain_mgr = OptionChainManager()

        # Infrastructure: event bus, journaling, state persistence, config versions
        self.event_bus = get_event_bus()
        self.ml_journal = get_journal()
        self.state_manager = StateManager()
        self.config_mgr = get_config_manager()

        # Circuit breaker for graduated risk reduction
        self.circuit_breaker = CircuitBreaker()

        # Statistical governance for edge monitoring
        self.governor = StatisticalGovernor()

        # Microstructure model for execution analysis
        self.microstructure = MicrostructureModel()

        # Recover state on startup
        try:
            recovered = self.state_manager.recover()
            if recovered:
                log.info(f"Recovered {len(recovered.positions)} positions from crash")
                # Restore positions to risk manager
                for pos in recovered.positions:
                    self.risk.restore_position(pos)
        except Exception as e:
            log.error(f"State recovery failed: {e}", exc_info=True)

        # Phase 4
        self.risk = RiskManager()
        self.executor = OrderExecutor(self.risk, exit_callback=self._on_order_exit)
        self.journal = TradeJournal()

        self._running = True
        self._paused = False
        self._ltp_map: dict = {}            # {token: ltp} for ALL tokens (spot + options)
        self._option_snaps: dict = {}       # {token: FeatureSnapshot} for options
        self._last_narration: dict = {}     # {index_token: narration_text}
        self._last_signal_ts: dict = {}     # {index_token: timestamp} — cooldown

        self._control_handlers = {
            "pause":          lambda: setattr(self, "_paused", True),
            "resume":         lambda: setattr(self, "_paused", False),
            "force_exit_all": self._force_exit_all,
            "reset_daily":    self.risk.reset_daily,
        }

    async def start(self):
        log.info("=" * 60)
        log.info("AI INDEX OPTION SCALPER starting")
        log.info(f"Paper trading  : {settings.risk.paper_trading}")
        log.info(f"Indices        : NIFTY / BANKNIFTY / FINNIFTY / SENSEX")
        log.info(f"Strike range   : ATM ± {settings.watchlist.atm_range}")
        log.info(f"Scalp target   : +{settings.risk.scalp_target_pct}%  "
                 f"SL: -{settings.risk.scalp_sl_pct}%  "
                 f"Max hold: {settings.risk.scalp_max_hold_minutes}m")
        log.info("=" * 60)

        # Load instrument dump for option chain manager
        if not self.chain_mgr.load_instruments():
            log.error("Cannot start without instruments.json — run `python instruments.py`")
            sys.exit(1)

        await self.store.connect()
        loop = asyncio.get_event_loop()
        self.stream.start(loop)

        # Give ticker reference to chain manager for dynamic re-subscription
        self.chain_mgr.set_ticker(self.stream.kws)

        update_state({
            "status": "running",
            "paper": settings.risk.paper_trading,
            "indices": ["NIFTY", "BANKNIFTY", "FINNIFTY", "SENSEX"],
        })

        await asyncio.gather(
            self._tick_loop(),
            self._scalp_exit_loop(),
            self._daily_reset_loop(),
            self._control_loop(),
            self._force_exit_eod_loop(),
        )

    # ── Tick router ───────────────────────────────────────────────────────────
    async def _tick_loop(self):
        while self._running:
            try:
                tick = await asyncio.wait_for(self.stream.consume(), timeout=5)
                if self._paused or not market_open():
                    continue
                token = tick["instrument_token"]
                if token in INDEX_DEFS:
                    await self._process_spot_tick(tick)
                else:
                    await self._process_option_tick(tick)
            except asyncio.TimeoutError:
                continue
            except Exception as e:
                log.error(f"Tick loop error: {e}", exc_info=True)

    # ── Spot index tick ───────────────────────────────────────────────────────
    async def _process_spot_tick(self, tick: dict):
        token = tick["instrument_token"]
        await self.store.save(tick)
        snap = self.features.process(tick)
        self._ltp_map[token] = snap.ltp

        # Publish tick received event and log market state
        try:
            await publish_event(EventType.TICK_RECEIVED, "stream", {
                "instrument": token,
                "ltp": snap.ltp,
                "ts": snap.ts,
            })
            self.ml_journal.log_market_state({"instrument": token, "ltp": snap.ltp, "ts": snap.ts})
        except Exception:
            log.debug("Event publish/log market failed", exc_info=True)

        # Keep ATM±2 strikes subscribed (re-subscribes if ATM shifts)
        self.chain_mgr.update_ltp(token, snap.ltp)

        # Phase 2
        of_signals = self.orderflow.analyze(snap)
        self.regime_detector.update(snap)
        regime = self.regime_detector.detect(token)

        # Regime change/transition events
        try:
            if regime.transition:
                await publish_event(EventType.REGIME_TRANSITION, "regime", {"instrument": token, "transition": regime.transition, "regime": regime.regime.value, "confidence": regime.confidence})
            else:
                await publish_event(EventType.REGIME_CHANGED, "regime", {"instrument": token, "regime": regime.regime.value, "confidence": regime.confidence})
        except Exception:
            log.debug("Failed publishing regime event", exc_info=True)

        of_summary = "; ".join(s.signal_type for s in of_signals[:3]) or "none"
        chain = self.chain_mgr.get_chain(token)
        opt_summary = (
            f"Watching {len(chain.ce_contracts)} CE + {len(chain.pe_contracts)} PE "
            f"around ATM {chain.atm_strike:.0f}" if chain else "loading option chain..."
        )

        # Phase 3: narration (throttled)
        narration = await self.narrator.narrate(snap, regime, of_summary, opt_summary)
        if narration:
            self._last_narration[token] = narration
            index_name = INDEX_DEFS.get(token, {}).get("name", str(token))
            update_state({"narration": narration, "regime": regime.regime.value})
            await broadcast_event("narration", {
                "text": narration, "ts": snap.ts,
                "index": index_name,
                "regime": regime.regime.value,
                "regime_confidence": regime.confidence,
            })

        # Signal scoring
        if of_signals:
            setup = self.signals_engine.score(
                token, snap.ts, snap.ltp, regime, of_signals, [], snap
            )
            if setup and setup.score >= 40:
                # Cooldown: don't fire again within 60s on same index
                last = self._last_signal_ts.get(token, 0)
                import time
                if time.monotonic() - last > 60:
                    self._last_signal_ts[token] = time.monotonic()
                    # Record decision attempt and publish signal generated
                    try:
                        await publish_event(EventType.SIGNAL_GENERATED, "signals", {"instrument": token, "score": setup.score, "direction": setup.direction, "confidence": setup.confidence})
                        self.ml_journal.log_decision({"instrument": token, "score": setup.score, "direction": setup.direction, "ts": setup.ts, "order_id": None})
                    except Exception:
                        log.debug("Signal publish/log failed", exc_info=True)

                    await self._handle_setup(setup, snap, regime)

        # Broadcast spot tick to dashboard
        risk_status = self.risk.get_status()
        opt_snap_example = next(iter(self._option_snaps.values()), None)
        update_state({
            "ltp_map": {k: v for k, v in self._ltp_map.items() if k in INDEX_DEFS},
            "open_trades": self.risk.open_trades,
            "daily_pnl": self.risk.daily_pnl,
            "account_balance": risk_status["account_balance"],
            "current_equity": risk_status["current_equity"],
            "daily_drawdown_pct": risk_status["daily_pnl_pct"],
            "weekly_drawdown_pct": risk_status["weekly_drawdown_pct"],
            "total_open_exposure_pct": risk_status["open_risk_pct"],
            "regime_multiplier": 1.0,
            "ai_confidence_multiplier": 1.0,
            "live_spread_pct": opt_snap_example.spread if opt_snap_example else 0.0,
            "live_slippage_pct": 0.0,
            "execution_quality": self.executor.get_quality_summary(),
            "decision_performance": self.decision_engine.get_regime_summary(),
            "cooldown_status": risk_status["cooldown_active"],
            "risk_lock_status": risk_status["profit_lock_active"],
            "kill_switch_status": risk_status["kill_switch"],
        })
        await broadcast_event("tick", {
            "instrument": token,
            "index": INDEX_DEFS.get(token, {}).get("name", str(token)),
            "ltp": snap.ltp,
            "vwap": snap.vwap,
            "oi": snap.oi,
            "depth_imbalance": snap.depth_imbalance,
            "atm": self.chain_mgr.get_atm(token),
        })

    # ── Option tick ───────────────────────────────────────────────────────────
    async def _process_option_tick(self, tick: dict):
        token = tick["instrument_token"]
        await self.store.save(tick)
        snap = self.features.process(tick)
        self._ltp_map[token] = snap.ltp
        self._option_snaps[token] = snap

        # Feed into options flow engine
        contract = self.chain_mgr.token_to_contract(token)
        if contract:
            self.options_flow.update_strike(snap, contract.strike, contract.opt_type)

    # ── Handle a scored setup: validate → pick strike → execute ──────────────
    async def _handle_setup(self, setup, snap, regime):
        index_name = INDEX_DEFS.get(snap.instrument, {}).get("name", str(snap.instrument))
        log.info(f"[{index_name}] Setup: {setup.direction} "
                 f"score={setup.score:.0f} rr={setup.rr_ratio:.2f}")

        # Phase 3a: Gemini validates the underlying setup
        narration = self._last_narration.get(snap.instrument, "")
        validation = await self.validator.validate(setup, market_context=narration)
        setup.validated = validation.approved

        setup.feature_attribution["ai_confidence"] = validation.confidence * 15.0
        setup.raw_notes.append(f"AI validation confidence: {validation.confidence:.0%}")

        await broadcast_event("signal", {
            "index": index_name,
            "direction": setup.direction,
            "score": setup.score,
            "validated": validation.approved,
            "reasoning": validation.reasoning,
            "entry": list(setup.entry_zone),
            "sl": setup.stop_loss,
            "target": setup.target,
            "rr": setup.rr_ratio,
            "feature_attribution": setup.feature_attribution,
        })

        if not validation.approved:
            log.info(f"[{index_name}] REJECTED — {validation.reasoning[:80]}")
            try:
                await publish_event(EventType.SIGNAL_REJECTED, "validator", {"instrument": snap.instrument, "reason": validation.reasoning, "confidence": validation.confidence})
                self.ml_journal.log_risk_rejection({"instrument": snap.instrument, "reason": validation.reasoning, "ts": snap.ts})
            except Exception:
                log.debug("Publish rejected failed", exc_info=True)
            return

        log.info(f"[{index_name}] APPROVED — proceeding to deterministic strike selection")

        candidates = self.chain_mgr.get_contracts(snap.instrument, setup.direction)
        if not candidates:
            log.warning(f"[{index_name}] No option contracts available yet — skipping")
            return

        cluster_decision = self.decision_engine.cluster_check(
            setup, datetime.utcnow(), list(self.decision_engine.history)
        )
        if not cluster_decision.approved:
            log.info(f"[{index_name}] Rejected by clustering rules: {cluster_decision.reason}")
            return

        contract = self.strike_selector.select(
            direction=setup.direction,
            candidates=candidates,
            snap=snap,
            option_snaps=self._option_snaps,
            regime=regime.regime.value,
        )

        if not contract:
            log.warning(f"[{index_name}] Strike selection failed — skipping")
            return

        opt_ltp = self._ltp_map.get(contract.token, 0)
        opt_snap = self._option_snaps.get(contract.token)
        if opt_ltp == 0 or not opt_snap:
            log.warning(f"[{index_name}] Option data unavailable for {contract.tradingsymbol} — skipping")
            return

        ws_lag = abs((datetime.utcnow() - datetime.fromisoformat(snap.ts)).total_seconds())
        if ws_lag > settings.risk.max_ws_lag_sec:
            self.risk._kill_switch = True
            log.warning(f"[{index_name}] Kill switch: websocket lag {ws_lag:.1f}s exceeds threshold")
            return

        spread_pct = (opt_snap.spread / opt_ltp * 100) if opt_ltp > 0 else 0.0

        # Circuit breaker check for graduated risk reduction
        circuit_status = self.circuit_breaker.check_trading_allowed()
        if not circuit_status.allowed:
            log.warning(f"[{index_name}] Circuit breaker: {circuit_status.reason} (reduction: {circuit_status.risk_reduction:.1%})")
            # Apply risk reduction but don't block entirely
            # Could reduce position size or increase stops here

        # Statistical governance check
        governance = self.governor.get_governance_decision(index_name)
        if not governance.allow_trading:
            log.warning(f"[{index_name}] Governance halt: {governance.reason}")
            return
        if governance.risk_multiplier < 1.0:
            log.info(f"[{index_name}] Governance risk reduction: {governance.risk_multiplier:.1%}")

        risk_check = self.risk.can_trade(
            setup=setup,
            opt_snap=opt_snap,
            spread_pct=spread_pct,
            regime=regime.regime.value,
            current_time=datetime.utcnow().timestamp(),
        )
        update_state({
            "regime_multiplier": risk_check.regime_multiplier,
            "ai_confidence_multiplier": risk_check.confidence_multiplier,
            "live_spread_pct": risk_check.spread_pct,
            "live_slippage_pct": risk_check.slippage_pct,
        })

        if not risk_check.approved:
            log.info(f"[{index_name}] Risk rejected: {risk_check.reason} "
                     f"RR={setup.rr_ratio:.2f} conf={setup.confidence*100:.0f}% "
                     f"spread={risk_check.spread_pct:.2f}% slippage={risk_check.slippage_pct:.2f}%")
            return

        # Microstructure analysis for execution planning
        micro_analysis = self.microstructure.analyze_microstructure(opt_snap, lots * contract.lot_size, setup.direction)
        if micro_analysis.fill_probability < 0.3:
            log.warning(f"[{index_name}] Low fill probability: {micro_analysis.fill_probability:.1%}, spread regime: {micro_analysis.spread_regime}")
            # Could adjust order or skip

        setup.stop_loss = risk_check.stop_loss_price or opt_ltp * (1 - settings.risk.scalp_sl_pct / 100)
        setup.target = opt_ltp * (1 + settings.risk.scalp_target_pct / 100) if setup.direction == "long" else opt_ltp * (1 - settings.risk.scalp_target_pct / 100)
        setup.entry_zone = (opt_ltp * 0.999, opt_ltp * 1.001)

        ev_outcome = self.decision_engine.estimate_expected_value(
            setup=setup,
            contract=contract,
            snap=opt_snap,
            regime=regime.regime.value,
        )

        # Shadow mode: make decisions but don't execute
        if self._shadow_mode:
            log.info(f"[SHADOW] {index_name} Would place order: {contract.tradingsymbol} qty {lots} @ {opt_ltp}")
            # Log divergence if any (compare to what would happen in live mode)
            self._divergence_log.append({
                'timestamp': datetime.utcnow().isoformat(),
                'instrument': index_name,
                'decision': 'place_order',
                'contract': contract.tradingsymbol,
                'quantity': lots,
                'price': opt_ltp,
                'reason': 'shadow_mode_active'
            })
            return

        # Live execution

        if not ev_outcome.approved:
            log.info(f"[{index_name}] Expected value check failed: {ev_outcome.reason}")
            return

        lots = max(risk_check.qty // contract.lot_size, 1)
        qty = lots * contract.lot_size

        log.info(f"[{index_name}] POSITION SIZE: qty={qty} lots={lots} "
                 f"risk_pct={risk_check.effective_risk_pct:.2f}% "
                 f"regime_mult={risk_check.regime_multiplier:.2f} "
                 f"conf_mult={risk_check.confidence_multiplier:.2f} "
                 f"open_risk={risk_check.open_risk_pct:.2f}% "
                 f"EV={ev_outcome.expected_value:.4f}")

        order = await self.executor.execute(
            setup,
            qty,
            contract.tradingsymbol,
            contract.exchange,
            lot_size=contract.lot_size,
            risk_amount=risk_check.risk_amount,
            option_token=contract.token,
            spread_pct=risk_check.spread_pct,
            slippage_pct=risk_check.slippage_pct,
        )

        if order:
            order._option_token = contract.token
            order._entry_premium = opt_ltp
            order._max_hold_until = (
                datetime.now().timestamp() +
                settings.risk.scalp_max_hold_minutes * 60
            )
            order._contract_symbol = contract.tradingsymbol
            order._decision_ev = ev_outcome.expected_value
            order._regime = setup.regime.value

            log.info(f"[{index_name}] ORDER PLACED: {contract.tradingsymbol} "
                     f"{qty} lots @ {opt_ltp:.2f} "
                     f"TGT={setup.target:.2f} SL={setup.stop_loss:.2f}")

            await broadcast_event("order", {
                "index": index_name,
                "symbol": contract.tradingsymbol,
                "direction": setup.direction,
                "opt_type": contract.opt_type,
                "strike": contract.strike,
                "qty": qty,
                "lots": lots,
                "fill": opt_ltp,
                "sl": setup.stop_loss,
                "target": setup.target,
                "paper": settings.risk.paper_trading,
                "reasoning": ev_outcome.reason,
                "risk_pct": risk_check.effective_risk_pct,
                "regime_mult": risk_check.regime_multiplier,
                "confidence_mult": risk_check.confidence_multiplier,
                "spread_pct": risk_check.spread_pct,
                "slippage_pct": risk_check.slippage_pct,
                "expected_value": ev_outcome.expected_value,
                "feature_attribution": setup.feature_attribution,
            })

            # Publish order placed and write attribution
            try:
                await publish_event(EventType.ORDER_PLACED, "executor", {
                    "index": index_name,
                    "symbol": contract.tradingsymbol,
                    "qty": qty,
                    "fill": opt_ltp,
                    "order_id": order.id,
                })
                self.ml_journal.log_execution({
                    "order_id": order.id,
                    "symbol": contract.tradingsymbol,
                    "qty": qty,
                    "fill": opt_ltp,
                    "ts": datetime.utcnow().isoformat() + "Z",
                })
                self.ml_journal.log_attribution({"order_id": getattr(order, 'id', None), "feature_attribution": setup.feature_attribution})
                # Update position FSM to OPEN
                self.state_manager.position_fsm.transition(order.id, PositionState.OPEN)
            except Exception:
                log.debug("Order event/journal failed", exc_info=True)

            self.journal.record(JournalEntry(
                order=order,
                setup=setup,
                validation_reasoning=validation.reasoning,
                ai_explanation=ev_outcome.reason,
                narration_at_entry=narration,
                regime=setup.regime.value,
                signals=setup.raw_notes,
            ))

    async def _on_order_exit(self, order, reason: str, ltp: float, pnl: float, profit_pct: float):
        if hasattr(order, "_contract_symbol"):
            self.decision_engine.record_trade_outcome(
                instrument=order.underlying_instrument,
                direction=order.direction,
                contract_symbol=getattr(order, "_contract_symbol", "unknown"),
                pnl=pnl,
                regime=getattr(order, "_regime", "unknown"),
            )
            # Record in statistical governor
            self.governor.record_trade(
                instrument=order.underlying_instrument,
                pnl=pnl,
                features_used={}  # Could populate with actual features
            )
        update_state({
            "open_trades": self.risk.open_trades,
            "daily_pnl": self.risk.daily_pnl,
        })
        await broadcast_event("exit", {
            "order_id": order.id,
            "symbol": getattr(order, "kite_order_id", order.id),
            "reason": reason,
            "pnl": pnl,
            "pnl_pct": profit_pct,
            "exit_price": ltp,
            "status": order.status,
        })

        # Publish order filled event
        try:
            await publish_event(EventType.ORDER_FILLED, "executor", {
                "order_id": order.id,
                "pnl": pnl,
                "exit_price": ltp,
                "reason": reason,
            })
            # Update position FSM to CLOSED
            self.state_manager.position_fsm.transition(order.id, PositionState.CLOSED)
        except Exception:
            log.debug("Order filled event failed", exc_info=True)

    # ── Scalp exit monitor ────────────────────────────────────────────────────
    async def _scalp_exit_loop(self):
        """
        Every 0.5s: delegate open option trade exits to the order executor.
        """
        while self._running:
            await asyncio.sleep(0.5)
            await self.executor.check_exits(self._ltp_map)
            update_state({
                "open_trades": self.risk.open_trades,
                "daily_pnl": self.risk.daily_pnl,
            })

    # ── EOD force exit loop ───────────────────────────────────────────────────
    async def _force_exit_eod_loop(self):
        while self._running:
            if force_exit_time() and self.risk.open_trades > 0:
                log.warning("EOD: force closing all open positions")
                self._force_exit_all()
            await asyncio.sleep(30)

    def _force_exit_all(self):
        for oid, order in list(self.executor._open_orders.items()):
            opt_token = getattr(order, "_option_token", None)
            ltp = self._ltp_map.get(opt_token, order.fill_price or 0)
            entry = getattr(order, "_entry_premium", order.fill_price or ltp)
            qty = order.remaining_qty() if hasattr(order, "remaining_qty") else order.qty
            order.exit_price = ltp
            order.status = "closed"
            direction = 1 if order.direction == "long" else -1
            order.pnl = direction * (ltp - entry) * qty
            self.risk.on_trade_close(order.pnl)
        self.executor._open_orders.clear()
        log.warning("Force exit complete — all positions closed")

    # ── Control listener ──────────────────────────────────────────────────────
    async def _control_loop(self):
        from server import control_queue
        while self._running:
            try:
                action = await asyncio.wait_for(control_queue.get(), timeout=1)
                handler = self._control_handlers.get(action)
                if handler:
                    result = handler()
                    if asyncio.iscoroutine(result):
                        await result
                    log.info(f"Control: {action}")
            except asyncio.TimeoutError:
                continue

    # ── Daily reset ───────────────────────────────────────────────────────────
    async def _daily_reset_loop(self):
        while self._running:
            t = ist_now().time()
            if dtime(9, 14) <= t <= dtime(9, 16):
                self.risk.reset_daily()
                log.info("Daily PnL reset at market open")
                await asyncio.sleep(120)
            await asyncio.sleep(30)

    async def shutdown(self):
        log.info("Shutting down...")
        self._running = False
        await self.store.flush()
        await self.gemini.close()
        log.info(f"Final summary: {self.journal.summary()}")


# ─── Entry point ──────────────────────────────────────────────────────────────
async def main():
    print("\n" + "=" * 60)
    print("  AI INDEX OPTION SCALPER")
    print("=" * 60)
    if not validate_settings():
        print("\n❌  Fix the above before starting.\n")
        sys.exit(1)
    print(f"  ✓  Paper mode   : {settings.risk.paper_trading}")
    print(f"  ✓  Target       : +{settings.risk.scalp_target_pct}% premium")
    print(f"  ✓  Stop loss    : -{settings.risk.scalp_sl_pct}% premium")
    print(f"  ✓  Max hold     : {settings.risk.scalp_max_hold_minutes} min")
    print(f"  ✓  Force exit   : {settings.risk.force_exit_time} IST")
    print("=" * 60 + "\n")

    system = TradingSystem()

    def _sig(s, f):
        asyncio.create_task(system.shutdown())
        sys.exit(0)

    signal.signal(signal.SIGINT, _sig)
    signal.signal(signal.SIGTERM, _sig)

    config = uvicorn.Config(app, host=settings.ws_host, port=settings.ws_port,
                            log_level="warning")
    server = uvicorn.Server(config)
    await asyncio.gather(system.start(), server.serve())


if __name__ == "__main__":
    asyncio.run(main())
