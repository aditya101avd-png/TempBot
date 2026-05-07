"""
Phase 2: Smart money detection.
Detects: absorption, spoofing, iceberg orders, institutional footprints,
liquidity grabs, aggressive buyers/sellers.
"""
import logging
from collections import deque
from dataclasses import dataclass
from typing import Dict, List, Optional

from feature_processor import FeatureSnapshot

log = logging.getLogger(__name__)


@dataclass
class OrderflowSignal:
    instrument: int
    ts: str
    signal_type: str            # absorption|spoofing|iceberg|aggressive_buy|aggressive_sell|liquidity_grab
    strength: float             # 0–1
    description: str
    raw: dict


class OrderflowDetector:
    def __init__(self):
        # rolling windows per instrument
        self._vol_window: Dict[int, deque] = {}
        self._price_window: Dict[int, deque] = {}
        self._delta_window: Dict[int, deque] = {}
        self._depth_history: Dict[int, deque] = {}
        self._avg_vol: Dict[int, float] = {}

        self._window = 20       # ticks for rolling averages

    def _init(self, token: int):
        if token not in self._vol_window:
            self._vol_window[token] = deque(maxlen=self._window)
            self._price_window[token] = deque(maxlen=self._window)
            self._delta_window[token] = deque(maxlen=self._window)
            self._depth_history[token] = deque(maxlen=self._window)

    def analyze(self, snap: FeatureSnapshot) -> List[OrderflowSignal]:
        token = snap.instrument
        self._init(token)

        self._vol_window[token].append(snap.volume)
        self._price_window[token].append(snap.ltp)
        self._delta_window[token].append(snap.delta)
        self._depth_history[token].append(snap.depth_imbalance)

        signals = []
        if len(self._vol_window[token]) < 5:
            return signals

        avg_vol = sum(self._vol_window[token]) / len(self._vol_window[token])
        self._avg_vol[token] = avg_vol

        signals += self._detect_absorption(snap, avg_vol)
        signals += self._detect_aggressive_flow(snap, avg_vol)
        signals += self._detect_spoofing(snap)
        signals += self._detect_iceberg(snap, avg_vol)
        signals += self._detect_liquidity_grab(snap)

        return signals

    def _detect_absorption(self, snap: FeatureSnapshot, avg_vol: float) -> List[OrderflowSignal]:
        """High volume + price NOT moving = absorption (smart money absorbing supply/demand)"""
        signals = []
        prices = list(self._price_window[snap.instrument])
        if len(prices) < 5:
            return signals

        price_move = max(prices[-5:]) - min(prices[-5:])
        vol_ratio = snap.volume / max(avg_vol, 1)

        # Big volume but tiny price movement
        if vol_ratio > 2.5 and price_move < snap.ltp * 0.001:
            side = "sell" if snap.delta < 0 else "buy"
            strength = min(vol_ratio / 5.0, 1.0)
            signals.append(OrderflowSignal(
                instrument=snap.instrument, ts=snap.ts,
                signal_type="absorption",
                strength=strength,
                description=f"Large {side} absorption — {vol_ratio:.1f}x avg volume, "
                            f"price flat ({price_move:.2f}). "
                            f"Smart money absorbing {'supply' if side == 'buy' else 'demand'}.",
                raw={"vol_ratio": vol_ratio, "price_move": price_move, "side": side}
            ))
        return signals

    def _detect_aggressive_flow(self, snap: FeatureSnapshot, avg_vol: float) -> List[OrderflowSignal]:
        """Sudden directional volume burst = aggressive institutional entry"""
        signals = []
        vol_ratio = snap.volume / max(avg_vol, 1)
        if vol_ratio < 3.0:
            return signals

        if snap.buy_qty > snap.sell_qty * 2:
            signals.append(OrderflowSignal(
                instrument=snap.instrument, ts=snap.ts,
                signal_type="aggressive_buy",
                strength=min(vol_ratio / 6.0, 1.0),
                description=f"Aggressive institutional buying — {vol_ratio:.1f}x avg volume, "
                            f"buy/sell ratio {snap.buy_qty / max(snap.sell_qty, 1):.1f}x.",
                raw={"vol_ratio": vol_ratio, "buy_qty": snap.buy_qty, "sell_qty": snap.sell_qty}
            ))
        elif snap.sell_qty > snap.buy_qty * 2:
            signals.append(OrderflowSignal(
                instrument=snap.instrument, ts=snap.ts,
                signal_type="aggressive_sell",
                strength=min(vol_ratio / 6.0, 1.0),
                description=f"Aggressive institutional selling — {vol_ratio:.1f}x avg volume, "
                            f"sell/buy ratio {snap.sell_qty / max(snap.buy_qty, 1):.1f}x.",
                raw={"vol_ratio": vol_ratio, "buy_qty": snap.buy_qty, "sell_qty": snap.sell_qty}
            ))
        return signals

    def _detect_spoofing(self, snap: FeatureSnapshot) -> List[OrderflowSignal]:
        """
        Spoofing: large order appears in depth but depth imbalance flips rapidly.
        Simplified: extreme depth imbalance that doesn't match delta direction.
        """
        signals = []
        depth_hist = list(self._depth_history[snap.instrument])
        if len(depth_hist) < 3:
            return signals

        prev_imb = depth_hist[-2] if len(depth_hist) >= 2 else 0
        curr_imb = snap.depth_imbalance

        # Extreme flip in depth imbalance
        if abs(curr_imb - prev_imb) > 0.6 and abs(curr_imb) > 0.5:
            # Check if delta contradicts the new imbalance
            if (curr_imb > 0 and snap.delta < 0) or (curr_imb < 0 and snap.delta > 0):
                signals.append(OrderflowSignal(
                    instrument=snap.instrument, ts=snap.ts,
                    signal_type="spoofing",
                    strength=0.6,
                    description=f"Possible spoofing — depth imbalance flipped {prev_imb:.2f} → {curr_imb:.2f} "
                                f"but delta contradicts. Large fake order likely.",
                    raw={"prev_imb": prev_imb, "curr_imb": curr_imb, "delta": snap.delta}
                ))
        return signals

    def _detect_iceberg(self, snap: FeatureSnapshot, avg_vol: float) -> List[OrderflowSignal]:
        """
        Iceberg: consistent moderate volume at same price level (hidden large order
        executing in chunks). Look for repeated volume at narrow price range.
        """
        signals = []
        prices = list(self._price_window[snap.instrument])
        vols = list(self._vol_window[snap.instrument])
        if len(prices) < 8:
            return signals

        recent_prices = prices[-8:]
        recent_vols = vols[-8:]
        price_range = max(recent_prices) - min(recent_prices)

        # Tight price range + consistent moderate volume
        consistent = all(v > avg_vol * 0.8 for v in recent_vols[-5:])
        if price_range < snap.ltp * 0.002 and consistent and avg_vol > 100:
            signals.append(OrderflowSignal(
                instrument=snap.instrument, ts=snap.ts,
                signal_type="iceberg",
                strength=0.7,
                description=f"Possible iceberg order — 8 ticks in {price_range:.2f} range "
                            f"with consistent volume ({avg_vol:.0f} avg). Hidden large order.",
                raw={"price_range": price_range, "avg_vol": avg_vol}
            ))
        return signals

    def _detect_liquidity_grab(self, snap: FeatureSnapshot) -> List[OrderflowSignal]:
        """
        Liquidity grab / stop hunt: quick spike beyond key level then immediate reversal.
        """
        signals = []
        prices = list(self._price_window[snap.instrument])
        if len(prices) < 6:
            return signals

        # spike up then back: high > recent high, current price back below mid
        recent_high = max(prices[-6:-1])
        recent_low = min(prices[-6:-1])
        mid = (recent_high + recent_low) / 2

        if snap.ltp > recent_high * 1.001 and snap.delta < 0:
            signals.append(OrderflowSignal(
                instrument=snap.instrument, ts=snap.ts,
                signal_type="liquidity_grab",
                strength=0.65,
                description=f"Bullish liquidity grab — spiked above recent high {recent_high:.2f} "
                            f"but sellers dominating (delta {snap.delta:+.0f}). Stop hunt likely.",
                raw={"recent_high": recent_high, "spike": snap.ltp}
            ))
        elif snap.ltp < recent_low * 0.999 and snap.delta > 0:
            signals.append(OrderflowSignal(
                instrument=snap.instrument, ts=snap.ts,
                signal_type="liquidity_grab",
                strength=0.65,
                description=f"Bearish liquidity grab — dipped below recent low {recent_low:.2f} "
                            f"but buyers dominating (delta {snap.delta:+.0f}). Stop hunt likely.",
                raw={"recent_low": recent_low, "dip": snap.ltp}
            ))
        return signals
