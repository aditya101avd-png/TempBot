"""
Phase 1: Feature extraction from raw ticks.
Produces a structured FeatureSnapshot per instrument per tick,
which downstream analysis modules consume.
"""
import logging
from collections import defaultdict, deque
from dataclasses import dataclass, field
from datetime import datetime, time as dtime
from typing import Dict, List, Optional

from settings import settings

log = logging.getLogger(__name__)


@dataclass
class Candle:
    open: float
    high: float
    low: float
    close: float
    volume: int
    oi: int
    ts: str


@dataclass
class FeatureSnapshot:
    instrument: int
    ts: str
    ltp: float
    volume: int
    oi: int
    oi_delta: int           # OI change since last tick
    buy_qty: int
    sell_qty: int
    depth_imbalance: float  # (bid_qty - ask_qty) / total_qty  [-1, 1]
    vwap: float
    delta: float            # directional flow: rolling buy-sell delta
    candles_1m: List[Candle] = field(default_factory=list)
    candles_5m: List[Candle] = field(default_factory=list)
    candles_15m: List[Candle] = field(default_factory=list)
    iv: float = 0.0
    option_greeks: dict = field(default_factory=dict)
    spread: float = 0.0     # best ask - best bid


class FeatureProcessor:
    """
    Stateful per-instrument feature engine.
    Call process(tick) on every tick; returns a FeatureSnapshot.
    """

    def __init__(self):
        # per-instrument state
        self._prev_oi: Dict[int, int] = {}
        self._cum_vol_price: Dict[int, float] = defaultdict(float)   # Σ(price×vol)
        self._cum_vol: Dict[int, int] = defaultdict(int)             # Σvol
        self._delta: Dict[int, deque] = defaultdict(lambda: deque(maxlen=200))

        # candle builders: {token: {interval_sec: current_candle_dict}}
        self._candle_builders: Dict[int, Dict[int, dict]] = defaultdict(
            lambda: {60: None, 300: None, 900: None}
        )
        self._candle_history: Dict[int, Dict[int, deque]] = defaultdict(
            lambda: {60: deque(maxlen=100), 300: deque(maxlen=50), 900: deque(maxlen=30)}
        )
        self._last_vwap_reset = datetime.now().date()

    def process(self, tick: dict) -> FeatureSnapshot:
        token = tick["instrument_token"]
        ltp = tick.get("last_price", 0)
        volume = tick.get("volume_traded", 0)
        oi = tick.get("oi", 0)
        buy_qty = tick.get("buy_quantity", 0)
        sell_qty = tick.get("sell_quantity", 0)
        ts = tick.get("_ts", datetime.utcnow().isoformat())
        depth = tick.get("depth", {})

        # ── OI delta ──────────────────────────────────────────────────────
        oi_delta = oi - self._prev_oi.get(token, oi)
        self._prev_oi[token] = oi

        # ── VWAP (reset at market open) ───────────────────────────────────
        now = datetime.utcnow()
        if now.date() != self._last_vwap_reset:
            self._cum_vol_price.clear()
            self._cum_vol.clear()
            self._last_vwap_reset = now.date()

        self._cum_vol_price[token] += ltp * volume
        self._cum_vol[token] += volume
        vwap = (self._cum_vol_price[token] / self._cum_vol[token]
                if self._cum_vol[token] > 0 else ltp)

        # ── Delta (rolling directional flow) ─────────────────────────────
        tick_delta = buy_qty - sell_qty
        self._delta[token].append(tick_delta)
        rolling_delta = sum(self._delta[token])

        # ── Depth imbalance ───────────────────────────────────────────────
        bids = depth.get("buy", [])
        asks = depth.get("sell", [])
        total_bid = sum(b.get("quantity", 0) for b in bids[:5])
        total_ask = sum(a.get("quantity", 0) for a in asks[:5])
        total_depth = total_bid + total_ask
        depth_imbalance = ((total_bid - total_ask) / total_depth
                           if total_depth > 0 else 0.0)
        spread = (asks[0]["price"] - bids[0]["price"]
                  if bids and asks else 0.0)

        # ── Candle building ───────────────────────────────────────────────
        ts_dt = datetime.fromisoformat(ts)
        for interval in [60, 300, 900]:
            self._update_candle(token, interval, ts_dt, ltp, volume, oi)

        candles_1m = list(self._candle_history[token][60])
        candles_5m = list(self._candle_history[token][300])
        candles_15m = list(self._candle_history[token][900])

        # ── Option Greeks (Kite provides these in full mode) ──────────────
        greeks = {
            "iv": tick.get("iv", 0),
            "delta": tick.get("greeks", {}).get("delta", 0),
            "gamma": tick.get("greeks", {}).get("gamma", 0),
            "theta": tick.get("greeks", {}).get("theta", 0),
            "vega": tick.get("greeks", {}).get("vega", 0),
        }
        iv = greeks["iv"]

        return FeatureSnapshot(
            instrument=token,
            ts=ts,
            ltp=ltp,
            volume=volume,
            oi=oi,
            oi_delta=oi_delta,
            buy_qty=buy_qty,
            sell_qty=sell_qty,
            depth_imbalance=depth_imbalance,
            vwap=vwap,
            delta=rolling_delta,
            candles_1m=candles_1m[-20:],    # last 20 for speed
            candles_5m=candles_5m[-20:],
            candles_15m=candles_15m[-10:],
            iv=iv,
            option_greeks=greeks,
            spread=spread,
        )

    def _update_candle(self, token: int, interval: int,
                       ts: datetime, ltp: float, vol: int, oi: int):
        bucket = int(ts.timestamp()) // interval * interval
        builder = self._candle_builders[token][interval]

        if builder is None or builder["bucket"] != bucket:
            # close previous candle
            if builder:
                self._candle_history[token][interval].append(Candle(
                    open=builder["open"], high=builder["high"],
                    low=builder["low"], close=builder["close"],
                    volume=builder["volume"], oi=builder["oi"],
                    ts=datetime.fromtimestamp(builder["bucket"]).isoformat()
                ))
            # open new candle
            self._candle_builders[token][interval] = {
                "bucket": bucket, "open": ltp, "high": ltp,
                "low": ltp, "close": ltp, "volume": vol, "oi": oi
            }
        else:
            builder["high"] = max(builder["high"], ltp)
            builder["low"] = min(builder["low"], ltp)
            builder["close"] = ltp
            builder["volume"] += vol
            builder["oi"] = oi
