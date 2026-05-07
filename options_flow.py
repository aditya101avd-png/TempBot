"""
Phase 2: Options flow engine.
Tracks OI changes, IV, PCR, delta exposure, gamma walls, option sweeps.
Designed for Indian market F&O — Nifty/BankNifty weekly + monthly expiries.
"""
import logging
from collections import defaultdict, deque
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from feature_processor import FeatureSnapshot

log = logging.getLogger(__name__)


@dataclass
class OptionsSignal:
    instrument: int
    ts: str
    signal_type: str   # oi_buildup|oi_unwind|iv_spike|pcr_extreme|gamma_wall|sweep|writing
    strength: float
    description: str
    raw: dict


@dataclass
class StrikeData:
    strike: float
    option_type: str    # CE|PE
    oi: int
    prev_oi: int
    iv: float
    ltp: float
    volume: int
    token: int


class OptionsFlowEngine:
    """
    Call update_strike() for each option instrument tick.
    Call analyze() periodically (every ~5s) to get signals.
    """

    def __init__(self):
        self._strikes: Dict[int, StrikeData] = {}   # token → StrikeData
        self._pcr_history: deque = deque(maxlen=100)
        self._iv_history: Dict[int, deque] = defaultdict(lambda: deque(maxlen=50))
        self._oi_history: Dict[int, deque] = defaultdict(lambda: deque(maxlen=20))
        self._sweep_vol: Dict[int, int] = {}

    def update_strike(self, snap: FeatureSnapshot, strike: float, opt_type: str):
        """Call when an option instrument tick arrives."""
        token = snap.instrument
        prev = self._strikes.get(token)
        self._strikes[token] = StrikeData(
            strike=strike,
            option_type=opt_type,
            oi=snap.oi,
            prev_oi=prev.oi if prev else snap.oi,
            iv=snap.iv,
            ltp=snap.ltp,
            volume=snap.volume,
            token=token,
        )
        self._iv_history[token].append(snap.iv)
        self._oi_history[token].append(snap.oi)

    def analyze(self, underlying_token: int, atm_price: float, ts: str) -> List[OptionsSignal]:
        signals = []
        signals += self._pcr_signal(ts)
        signals += self._oi_buildup_signals(ts)
        signals += self._iv_spike_signals(ts)
        signals += self._gamma_wall_signals(atm_price, ts)
        signals += self._sweep_signals(ts)
        return signals

    def _pcr_signal(self, ts: str) -> List[OptionsSignal]:
        """Put-Call ratio from OI."""
        ce_oi = sum(s.oi for s in self._strikes.values() if s.option_type == "CE")
        pe_oi = sum(s.oi for s in self._strikes.values() if s.option_type == "PE")
        if ce_oi == 0:
            return []
        pcr = pe_oi / ce_oi
        self._pcr_history.append(pcr)

        signals = []
        if pcr > 1.4:
            signals.append(OptionsSignal(
                instrument=0, ts=ts,
                signal_type="pcr_extreme",
                strength=min((pcr - 1.4) / 0.6, 1.0),
                description=f"PCR {pcr:.2f} — extreme put buying. Suggests bearish hedging or "
                            f"contrarian bullish signal (crowded put trade).",
                raw={"pcr": pcr, "pe_oi": pe_oi, "ce_oi": ce_oi}
            ))
        elif pcr < 0.7:
            signals.append(OptionsSignal(
                instrument=0, ts=ts,
                signal_type="pcr_extreme",
                strength=min((0.7 - pcr) / 0.4, 1.0),
                description=f"PCR {pcr:.2f} — extreme call buying. Overconfident bulls or "
                            f"contrarian bearish signal.",
                raw={"pcr": pcr, "pe_oi": pe_oi, "ce_oi": ce_oi}
            ))
        return signals

    def _oi_buildup_signals(self, ts: str) -> List[OptionsSignal]:
        signals = []
        for token, strike in self._strikes.items():
            oi_hist = list(self._oi_history[token])
            if len(oi_hist) < 3:
                continue
            oi_chg = strike.oi - strike.prev_oi
            oi_chg_pct = oi_chg / max(strike.prev_oi, 1) * 100

            if oi_chg_pct > 15 and strike.ltp > 0:
                # OI up + price up = long buildup (CE) / short buildup (PE)
                if strike.option_type == "CE":
                    sig_type, desc = "oi_buildup", (
                        f"CE {strike.strike:.0f} OI +{oi_chg_pct:.1f}% with price up — "
                        f"fresh long positions. Bullish bias building."
                    )
                else:
                    sig_type, desc = "oi_buildup", (
                        f"PE {strike.strike:.0f} OI +{oi_chg_pct:.1f}% with price up — "
                        f"put writers confident. Support level strengthening."
                    )
                signals.append(OptionsSignal(
                    instrument=token, ts=ts, signal_type=sig_type,
                    strength=min(oi_chg_pct / 50, 1.0), description=desc,
                    raw={"strike": strike.strike, "oi_chg_pct": oi_chg_pct, "type": strike.option_type}
                ))
            elif oi_chg_pct < -10:
                signals.append(OptionsSignal(
                    instrument=token, ts=ts, signal_type="oi_unwind",
                    strength=min(abs(oi_chg_pct) / 40, 1.0),
                    description=f"{strike.option_type} {strike.strike:.0f} OI {oi_chg_pct:.1f}% — "
                                f"short covering / position unwinding. Momentum may continue.",
                    raw={"strike": strike.strike, "oi_chg_pct": oi_chg_pct}
                ))
        return signals

    def _iv_spike_signals(self, ts: str) -> List[OptionsSignal]:
        signals = []
        for token, strike in self._strikes.items():
            hist = list(self._iv_history[token])
            if len(hist) < 10 or strike.iv == 0:
                continue
            avg_iv = sum(hist[:-1]) / len(hist[:-1])
            if avg_iv == 0:
                continue
            iv_chg = (strike.iv - avg_iv) / avg_iv * 100
            if iv_chg > 20:
                signals.append(OptionsSignal(
                    instrument=token, ts=ts, signal_type="iv_spike",
                    strength=min(iv_chg / 60, 1.0),
                    description=f"{strike.option_type} {strike.strike:.0f} IV jumped {iv_chg:.1f}% "
                                f"({avg_iv:.1f}→{strike.iv:.1f}). Smart money buying protection "
                                f"or anticipating a big move.",
                    raw={"iv": strike.iv, "avg_iv": avg_iv, "iv_chg_pct": iv_chg}
                ))
        return signals

    def _gamma_wall_signals(self, atm_price: float, ts: str) -> List[OptionsSignal]:
        """Strikes with massive OI = gamma walls (price magnets / repellers)."""
        signals = []
        ce_oi_by_strike: Dict[float, int] = defaultdict(int)
        pe_oi_by_strike: Dict[float, int] = defaultdict(int)
        for s in self._strikes.values():
            if s.option_type == "CE":
                ce_oi_by_strike[s.strike] += s.oi
            else:
                pe_oi_by_strike[s.strike] += s.oi

        if not ce_oi_by_strike:
            return signals

        max_ce_oi = max(ce_oi_by_strike.values())
        max_pe_oi = max(pe_oi_by_strike.values()) if pe_oi_by_strike else 0

        for strike, oi in ce_oi_by_strike.items():
            if oi > max_ce_oi * 0.8 and abs(strike - atm_price) < atm_price * 0.03:
                signals.append(OptionsSignal(
                    instrument=0, ts=ts, signal_type="gamma_wall",
                    strength=0.8,
                    description=f"Gamma wall at CE {strike:.0f} — massive OI {oi:,}. "
                                f"Strong resistance / price magnet overhead.",
                    raw={"strike": strike, "oi": oi, "type": "CE"}
                ))

        for strike, oi in pe_oi_by_strike.items():
            if oi > max_pe_oi * 0.8 and abs(strike - atm_price) < atm_price * 0.03:
                signals.append(OptionsSignal(
                    instrument=0, ts=ts, signal_type="gamma_wall",
                    strength=0.8,
                    description=f"Gamma wall at PE {strike:.0f} — massive OI {oi:,}. "
                                f"Strong support / price magnet below.",
                    raw={"strike": strike, "oi": oi, "type": "PE"}
                ))
        return signals

    def _sweep_signals(self, ts: str) -> List[OptionsSignal]:
        """Sudden large volume in a single option = institutional sweep."""
        signals = []
        for token, s in self._strikes.items():
            prev_vol = self._sweep_vol.get(token, 0)
            vol_burst = s.volume - prev_vol
            self._sweep_vol[token] = s.volume

            avg_oi = sum(self._oi_history[token]) / len(self._oi_history[token]) if self._oi_history[token] else 1
            if vol_burst > avg_oi * 0.5 and vol_burst > 1000:
                signals.append(OptionsSignal(
                    instrument=token, ts=ts, signal_type="sweep",
                    strength=min(vol_burst / (avg_oi * 2), 1.0),
                    description=f"Option sweep — {s.option_type} {s.strike:.0f} traded "
                                f"{vol_burst:,} contracts in burst. Institutional urgency.",
                    raw={"strike": s.strike, "vol_burst": vol_burst, "type": s.option_type}
                ))
        return signals
