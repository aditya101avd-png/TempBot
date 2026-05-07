"""
risk_engine.py — dedicated risk engine.
Handles sizing, rejection rules, drawdown protection, exposure caps,
cooldowns, kill switch state, and risk status reporting.
"""
import logging
from collections import deque
from dataclasses import dataclass
from datetime import datetime
from typing import Dict, Optional

from settings import settings

log = logging.getLogger(__name__)


@dataclass
class RiskCheck:
    approved: bool
    qty: int
    reason: str
    effective_risk_pct: float = 0.0
    regime_multiplier: float = 1.0
    confidence_multiplier: float = 1.0
    spread_pct: float = 0.0
    slippage_pct: float = 0.0
    open_risk_pct: float = 0.0
    risk_amount: float = 0.0
    stop_loss_price: Optional[float] = None


class RiskManager:
    def __init__(self):
        self._account_balance: float = settings.risk.account_balance
        self._daily_pnl: float = 0.0
        self._weekly_peak_equity: float = self._account_balance
        self._open_risk_amount: float = 0.0
        self._open_orders: Dict[str, float] = {}
        self._trades_today: int = 0
        self._trades_last_hour: deque[float] = deque()
        self._consecutive_losses: int = 0
        self._cooldown_until: float = 0.0
        self._kill_switch: bool = False
        self._profit_lock_active: bool = False
        self._last_pnl_samples: deque[tuple[float, float]] = deque(maxlen=20)

    @property
    def current_equity(self) -> float:
        return self._account_balance + self._daily_pnl

    @property
    def daily_pnl_pct(self) -> float:
        return self._daily_pnl / max(self._account_balance, 1) * 100

    @property
    def weekly_drawdown_pct(self) -> float:
        if self._weekly_peak_equity <= 0:
            return 0.0
        return (self.current_equity - self._weekly_peak_equity) / self._weekly_peak_equity * 100

    @property
    def open_risk_pct(self) -> float:
        return self._open_risk_amount / max(self.current_equity, 1) * 100

    @property
    def consecutive_losses(self) -> int:
        return self._consecutive_losses

    @property
    def cooldown_active(self) -> bool:
        return datetime.utcnow().timestamp() < self._cooldown_until

    @property
    def kill_switch(self) -> bool:
        return self._kill_switch

    def _regime_multiplier(self, regime: str) -> float:
        return {
            "trending_up": 1.0,
            "trending_down": 1.0,
            "volatility_expansion": 0.7,
            "mean_reverting": 0.6,
            "choppy": 0.4,
            "panic": 0.3,
            "short_squeeze": 0.5,
        }.get(regime, 0.5)

    def _confidence_multiplier(self, confidence: float) -> float:
        if confidence >= 0.95:
            return 1.0
        if confidence >= 0.90:
            return 0.8
        if confidence >= 0.85:
            return 0.6
        if confidence >= 0.80:
            return 0.4
        return 0.0

    def _profit_lock_mult(self) -> float:
        if self.daily_pnl_pct >= settings.risk.daily_profit_lock_pct:
            return 1.0 - settings.risk.profit_lock_size_reduction_pct / 100
        return 1.0

    def _update_trades_last_hour(self) -> None:
        cutoff = datetime.utcnow().timestamp() - 3600
        while self._trades_last_hour and self._trades_last_hour[0] < cutoff:
            self._trades_last_hour.popleft()

    def _record_pnl_sample(self) -> None:
        now = datetime.utcnow().timestamp()
        self._last_pnl_samples.append((now, self.daily_pnl_pct))
        self._check_sudden_crash()

    def _check_sudden_crash(self) -> None:
        now = datetime.utcnow().timestamp()
        threshold = now - 60
        recent = [pct for ts, pct in self._last_pnl_samples if ts >= threshold]
        if len(recent) < 2:
            return
        if recent[-1] - min(recent) <= -2.0:
            self._kill_switch = True
            log.warning("Emergency kill switch triggered: sudden PnL crash > 2% in 1 minute")

    def _structural_stop_distance(self, setup, opt_ltp: float, snap) -> float:
        base_pct = 0.05
        if setup.direction == "long":
            if snap.get("ltp", 0) < snap.get("vwap", 0) or snap.get("depth_imbalance", 0) < 0:
                base_pct = 0.06
        else:
            if snap.get("ltp", 0) > snap.get("vwap", 0) or snap.get("depth_imbalance", 0) > 0:
                base_pct = 0.06
        return opt_ltp * base_pct

    def _estimate_atr(self, snap) -> float:
        candles = getattr(snap, "candles_1m", [])
        if not candles:
            return snap.ltp * 0.02
        ranges = [c.high - c.low for c in candles if c.high and c.low]
        if not ranges:
            return snap.ltp * 0.02
        return sum(ranges) / len(ranges)

    def calculate_stop_loss(self, setup, opt_ltp: float, snap) -> float:
        atr = self._estimate_atr(snap)
        atr_stop = 1.2 * atr
        structural_stop = self._structural_stop_distance(setup, opt_ltp, {
            "ltp": snap.ltp,
            "vwap": snap.vwap,
            "depth_imbalance": snap.depth_imbalance,
        })
        stop_dist = max(atr_stop, structural_stop)
        if setup.direction == "long":
            return max(opt_ltp - stop_dist, opt_ltp * 0.5)
        return min(opt_ltp + stop_dist, opt_ltp * 1.5)

    def _calculate_kelly_fraction(self, entry_price: float, stop_distance: float, rr_ratio: float, confidence: float) -> float:
        """Calculate fractional Kelly sizing for scalping safety."""
        # Estimate win probability from confidence and RR
        win_prob = min(confidence, 0.7)  # Cap at 70% for safety
        loss_prob = 1 - win_prob
        
        # Odds = RR ratio
        odds = rr_ratio
        
        # Kelly formula: f = (b*p - q) / b
        if odds <= 0:
            return 0.1  # Minimum size
        
        kelly = (odds * win_prob - loss_prob) / odds
        
        # Cap Kelly at 0.5 for safety, minimum 0.05
        return max(0.05, min(kelly, 0.5))

    def can_trade(self, setup, opt_snap, spread_pct: float, regime: str) -> RiskCheck:
        self._update_trades_last_hour()
        self._record_pnl_sample()

        if self._kill_switch:
            return RiskCheck(False, 0, "Kill switch active — entries disabled.")

        if self.cooldown_active:
            return RiskCheck(False, 0, "Trade cooldown active.")

        if self._trades_today >= settings.risk.max_trades_per_day:
            return RiskCheck(False, 0, f"Max trades per day ({settings.risk.max_trades_per_day}) reached.")

        if len(self._trades_last_hour) >= settings.risk.max_trades_per_hour:
            return RiskCheck(False, 0, f"Max trades per hour ({settings.risk.max_trades_per_hour}) reached.")

        if self.daily_pnl_pct <= -settings.risk.max_daily_loss_pct:
            return RiskCheck(False, 0, "Daily drawdown limit reached — trading disabled for the day.")

        if self.weekly_drawdown_pct <= -settings.risk.max_weekly_drawdown_pct:
            self._kill_switch = True
            return RiskCheck(False, 0, "Weekly drawdown limit reached — live trading disabled, switched to paper mode.")

        if self.open_risk_pct >= settings.risk.max_total_open_risk_pct:
            return RiskCheck(False, 0, f"Open exposure {self.open_risk_pct:.2f}% >= {settings.risk.max_total_open_risk_pct}%.")

        if self.open_trades >= settings.risk.max_open_trades:
            return RiskCheck(False, 0, f"Max open trades reached ({settings.risk.max_open_trades}).")

        if setup.rr_ratio < settings.risk.min_rr_ratio:
            return RiskCheck(False, 0, f"R:R {setup.rr_ratio:.2f} below minimum {settings.risk.min_rr_ratio}.")

        if setup.confidence < settings.risk.min_ai_confidence / 100.0:
            return RiskCheck(False, 0, f"AI confidence {setup.confidence*100:.0f}% below minimum {settings.risk.min_ai_confidence}%.")

        if spread_pct > settings.risk.max_spread_pct:
            return RiskCheck(False, 0, f"Spread {spread_pct:.2f}% above maximum {settings.risk.max_spread_pct}%.")

        slippage_pct = min(spread_pct / 2.0, 1.0)
        if slippage_pct > settings.risk.max_slippage_pct:
            log.warning(f"High slippage estimated: {slippage_pct:.2f}% — reducing size")

        if regime == "choppy" and setup.score < 85:
            return RiskCheck(False, 0, "Choppy market: setup score below 85 — rejecting trade.")

        if opt_snap is None:
            return RiskCheck(False, 0, "Missing option snapshot data — cannot size trade.")

        regime_mult = self._regime_multiplier(regime)
        confidence_mult = self._confidence_multiplier(setup.confidence)
        if confidence_mult <= 0:
            return RiskCheck(False, 0, f"AI confidence {setup.confidence*100:.0f}% too low.")

        effective_risk_pct = settings.risk.risk_per_trade_pct * regime_mult * confidence_mult * self._profit_lock_mult()
        effective_risk_pct *= max(0.1, 1.0 - slippage_pct * 0.1)

        stop_loss = self.calculate_stop_loss(setup, opt_snap.ltp, opt_snap)
        sl_dist = abs(opt_snap.ltp - stop_loss)
        if sl_dist <= 0:
            return RiskCheck(False, 0, "Invalid stop distance — cannot size trade.")

        risk_amount = self._account_balance * effective_risk_pct / 100.0
        raw_qty = risk_amount / max(sl_dist, 0.01)

        # Apply fractional Kelly adjustment (0.25 Kelly for scalping safety)
        kelly_fraction = 0.25
        kelly_size = self._calculate_kelly_fraction(opt_snap.ltp, sl_dist, setup.rr_ratio, setup.confidence)
        raw_qty *= (1 + kelly_fraction * (kelly_size - 1))  # Blend with base size

        lot_size = max(getattr(opt_snap, "lot_size", 1), 1)
        qty = max(int(raw_qty // lot_size) * lot_size, lot_size)
        if qty <= 0:
            return RiskCheck(False, 0, "Position size computed as zero — trade rejected.")

        risk_amount = qty * sl_dist
        open_risk_pct = (self._open_risk_amount + risk_amount) / max(self.current_equity, 1) * 100
        if open_risk_pct > settings.risk.max_total_open_risk_pct:
            return RiskCheck(False, 0, f"Projected open exposure {open_risk_pct:.2f}% exceeds limit.")

        return RiskCheck(
            True,
            qty,
            f"Approved — qty {qty}, risk_pct {effective_risk_pct:.2f}%, spread {spread_pct:.2f}%, slippage {slippage_pct:.2f}%.",
            effective_risk_pct=effective_risk_pct,
            regime_multiplier=regime_mult,
            confidence_multiplier=confidence_mult,
            spread_pct=spread_pct,
            slippage_pct=slippage_pct,
            open_risk_pct=open_risk_pct,
            risk_amount=risk_amount,
            stop_loss_price=stop_loss,
        )

    def on_trade_open(self, order, risk_amount: float) -> None:
        order_id = getattr(order, "id", str(order))
        self._open_orders[order_id] = risk_amount
        self._open_risk_amount += risk_amount
        self._trades_today += 1
        self._trades_last_hour.append(datetime.utcnow().timestamp())
        self._consecutive_losses = 0
        self._profit_lock_active = self.daily_pnl_pct >= settings.risk.daily_profit_lock_pct

    def on_trade_close(self, pnl: float, order=None, qty: int = 0, partial: bool = False) -> None:
        order_id = getattr(order, "id", None)
        if order_id and order_id in self._open_orders:
            if partial and qty > 0 and getattr(order, "initial_qty", 0) > 0:
                ratio = qty / max(order.initial_qty, 1)
                deducted = self._open_orders[order_id] * ratio
                self._open_risk_amount = max(0.0, self._open_risk_amount - deducted)
                self._open_orders[order_id] = max(0.0, self._open_orders[order_id] - deducted)
            else:
                self._open_risk_amount = max(0.0, self._open_risk_amount - self._open_orders.pop(order_id, 0.0))
        if not partial:
            self._trades_last_hour.append(datetime.utcnow().timestamp())

        self._daily_pnl += pnl
        self._profit_lock_active = self.daily_pnl_pct >= settings.risk.daily_profit_lock_pct

        if pnl < 0:
            self._consecutive_losses += 1
            if self._consecutive_losses >= settings.risk.max_consecutive_losses:
                self._cooldown_until = datetime.utcnow().timestamp() + settings.risk.trade_cooldown_after_losses
                log.warning("Max consecutive losses reached — 30 minute cooldown started")
        else:
            self._consecutive_losses = 0
            self._cooldown_until = datetime.utcnow().timestamp() + settings.risk.trade_cooldown_after_win

        if self.current_equity > self._weekly_peak_equity:
            self._weekly_peak_equity = self.current_equity

        if self.weekly_drawdown_pct <= -settings.risk.max_weekly_drawdown_pct:
            self._kill_switch = True
            log.warning("Weekly drawdown exceeded threshold — live trading disabled")

    def reset_daily(self) -> None:
        self._daily_pnl = 0.0
        self._trades_today = 0
        self._cooldown_until = 0.0
        self._profit_lock_active = False
        log.info("Daily PnL counter reset")

    @property
    def daily_pnl(self) -> float:
        return self._daily_pnl

    @property
    def open_trades(self) -> int:
        return len(self._open_orders)

    def get_status(self) -> dict:
        return {
            "account_balance": self._account_balance,
            "current_equity": self.current_equity,
            "daily_pnl_pct": self.daily_pnl_pct,
            "weekly_drawdown_pct": self.weekly_drawdown_pct,
            "open_risk_pct": self.open_risk_pct,
            "consecutive_losses": self._consecutive_losses,
            "cooldown_active": self.cooldown_active,
            "kill_switch": self.kill_switch,
            "profit_lock_active": self._profit_lock_active,
            "trades_today": self._trades_today,
            "trades_last_hour": len(self._trades_last_hour),
        }
