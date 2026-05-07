"""
option_chain.py — Option chain manager for index scalping.

Responsibilities:
  1. Knows the 4 indices: NIFTY, BANKNIFTY, FINNIFTY, SENSEX
  2. Reads instruments.json to find current-week expiry option tokens
  3. Subscribes ATM±2 strikes (5 CE + 5 PE = 10 tokens per index)
  4. Re-subscribes when ATM shifts by ≥1 strike
  5. Exposes get_best_strike() — asks Gemini to pick the best CE or PE
     from the 5 candidates given current market snapshot
"""
import json
import logging
import os
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Dict, List, Optional, Tuple

log = logging.getLogger(__name__)

# ── Index definitions ─────────────────────────────────────────────────────────
# underlying_token: the spot/futures token you're already streaming
# name:             display name
# strike_step:      distance between strikes (e.g. Nifty = 50, BankNifty = 100)
# exchange:         option exchange (NFO for NSE indices, BFO for Sensex)
# kite_name:        prefix used in Kite tradingsymbol  e.g. "NIFTY", "BANKNIFTY"

INDEX_DEFS = {
    256265: {   # NIFTY 50 spot
        "name": "NIFTY",
        "kite_name": "NIFTY",
        "strike_step": 50,
        "exchange": "NFO",
        "lot_size": 25,
    },
    260105: {   # BANKNIFTY spot
        "name": "BANKNIFTY",
        "kite_name": "BANKNIFTY",
        "strike_step": 100,
        "exchange": "NFO",
        "lot_size": 15,
    },
    257801: {   # FINNIFTY spot  (verify token via instruments.py)
        "name": "FINNIFTY",
        "kite_name": "FINNIFTY",
        "strike_step": 50,
        "exchange": "NFO",
        "lot_size": 40,
    },
    265: {      # SENSEX spot BSE  (verify token via instruments.py)
        "name": "SENSEX",
        "kite_name": "SENSEX",
        "strike_step": 100,
        "exchange": "BFO",
        "lot_size": 10,
    },
}


@dataclass
class OptionContract:
    token: int
    tradingsymbol: str
    strike: float
    opt_type: str       # CE | PE
    expiry: date
    index_token: int    # parent index spot token
    lot_size: int
    exchange: str


@dataclass
class IndexChain:
    index_token: int
    name: str
    atm_strike: float = 0.0
    expiry: Optional[date] = None
    ce_contracts: List[OptionContract] = field(default_factory=list)   # ATM-2 → ATM+2
    pe_contracts: List[OptionContract] = field(default_factory=list)   # ATM-2 → ATM+2
    subscribed_tokens: List[int] = field(default_factory=list)


class OptionChainManager:
    """
    Manages live option chain subscriptions for the 4 indices.
    Call update_ltp() every time a spot/futures tick arrives.
    Call get_option_contracts() to get the 5 CE or PE tokens for a direction.
    """

    STRIKES_EACH_SIDE = 2   # ATM ± 2 = 5 strikes total per side

    def __init__(self):
        self._instruments: List[dict] = []
        self._chains: Dict[int, IndexChain] = {}
        self._kws = None    # KiteTicker reference, set via set_ticker()
        self._loaded = False

    def load_instruments(self, path: str = "instruments.json") -> bool:
        """Load instrument dump from disk (created by instruments.py)."""
        if not os.path.exists(path):
            log.error(f"instruments.json not found — run `python instruments.py` first")
            return False
        with open(path) as f:
            self._instruments = json.load(f)
        log.info(f"Loaded {len(self._instruments)} instruments")
        self._loaded = True
        return True

    def set_ticker(self, kws):
        """Inject KiteTicker so we can subscribe to new strikes dynamically."""
        self._kws = kws

    # ── Expiry helpers ────────────────────────────────────────────────────────
    @staticmethod
    def _current_week_expiry(exchange: str) -> date:
        """
        Returns the nearest weekly expiry.
        NSE (NFO): Thursday expiry
        BSE (BFO / SENSEX): Friday expiry
        If today IS expiry day and it's past 3pm, roll to next week.
        """
        from datetime import datetime
        today = date.today()
        now = datetime.now()
        target_weekday = 3 if exchange == "NFO" else 4   # Thu=3, Fri=4

        days_ahead = (target_weekday - today.weekday()) % 7
        expiry = today + timedelta(days=days_ahead)

        # If expiry is today but past 3pm IST, use next week
        if expiry == today and now.hour >= 15:
            expiry += timedelta(days=7)

        return expiry

    # ── ATM calculation ───────────────────────────────────────────────────────
    @staticmethod
    def _round_to_strike(price: float, step: float) -> float:
        return round(round(price / step) * step, 2)

    # ── Find option tokens from instrument dump ───────────────────────────────
    def _find_options(
        self,
        kite_name: str,
        expiry: date,
        atm: float,
        strike_step: float,
        exchange: str,
        lot_size: int,
        index_token: int,
    ) -> Tuple[List[OptionContract], List[OptionContract]]:
        """Return (ce_contracts, pe_contracts) for ATM±2 strikes."""

        target_strikes = [
            atm + (i * strike_step)
            for i in range(-self.STRIKES_EACH_SIDE, self.STRIKES_EACH_SIDE + 1)
        ]

        ce_list, pe_list = [], []

        for inst in self._instruments:
            if inst.get("exchange") != exchange:
                continue
            if inst.get("name") != kite_name:
                continue
            if inst.get("instrument_type") not in ("CE", "PE"):
                continue

            # Parse expiry
            try:
                inst_expiry = date.fromisoformat(str(inst["expiry"]))
            except Exception:
                continue
            if inst_expiry != expiry:
                continue

            strike = float(inst.get("strike", 0))
            if strike not in target_strikes:
                continue

            contract = OptionContract(
                token=inst["instrument_token"],
                tradingsymbol=inst["tradingsymbol"],
                strike=strike,
                opt_type=inst["instrument_type"],
                expiry=inst_expiry,
                index_token=index_token,
                lot_size=inst.get("lot_size", lot_size),
                exchange=exchange,
            )
            if inst["instrument_type"] == "CE":
                ce_list.append(contract)
            else:
                pe_list.append(contract)

        ce_list.sort(key=lambda x: x.strike)
        pe_list.sort(key=lambda x: x.strike)
        return ce_list, pe_list

    # ── Public: update when spot price changes ────────────────────────────────
    def update_ltp(self, index_token: int, ltp: float):
        """
        Call every time the spot index tick arrives.
        Re-subscribes strikes if ATM has shifted by ≥1 strike.
        """
        if not self._loaded:
            return
        if index_token not in INDEX_DEFS:
            return

        defn = INDEX_DEFS[index_token]
        new_atm = self._round_to_strike(ltp, defn["strike_step"])

        chain = self._chains.get(index_token)

        # First time or ATM shifted
        if chain is None or chain.atm_strike != new_atm:
            expiry = self._current_week_expiry(defn["exchange"])
            ce, pe = self._find_options(
                kite_name=defn["kite_name"],
                expiry=expiry,
                atm=new_atm,
                strike_step=defn["strike_step"],
                exchange=defn["exchange"],
                lot_size=defn["lot_size"],
                index_token=index_token,
            )

            if not ce and not pe:
                log.warning(f"{defn['name']}: no option contracts found for "
                            f"ATM {new_atm} expiry {expiry}. "
                            f"Make sure instruments.json is up to date.")
                return

            new_tokens = [c.token for c in ce + pe]
            old_tokens = chain.subscribed_tokens if chain else []

            # Subscribe new tokens, unsubscribe stale ones
            to_add = list(set(new_tokens) - set(old_tokens))
            to_remove = list(set(old_tokens) - set(new_tokens))

            if self._kws and to_add:
                self._kws.subscribe(to_add)
                self._kws.set_mode(self._kws.MODE_FULL, to_add)
                log.info(f"{defn['name']} subscribed {len(to_add)} new option tokens "
                         f"(ATM={new_atm} expiry={expiry})")
            if self._kws and to_remove:
                self._kws.unsubscribe(to_remove)

            self._chains[index_token] = IndexChain(
                index_token=index_token,
                name=defn["name"],
                atm_strike=new_atm,
                expiry=expiry,
                ce_contracts=ce,
                pe_contracts=pe,
                subscribed_tokens=new_tokens,
            )

            if chain and chain.atm_strike != new_atm:
                log.info(f"{defn['name']} ATM shifted "
                         f"{chain.atm_strike:.0f} → {new_atm:.0f}")

    # ── Public: get contracts for a direction ─────────────────────────────────
    def get_contracts(self, index_token: int, direction: str) -> List[OptionContract]:
        """
        Returns the 5 CE contracts (if direction='long') or
        5 PE contracts (if direction='short') sorted by strike.
        """
        chain = self._chains.get(index_token)
        if not chain:
            return []
        return chain.ce_contracts if direction == "long" else chain.pe_contracts

    def get_atm(self, index_token: int) -> float:
        chain = self._chains.get(index_token)
        return chain.atm_strike if chain else 0.0

    def get_chain(self, index_token: int) -> Optional[IndexChain]:
        return self._chains.get(index_token)

    def all_option_tokens(self) -> List[int]:
        tokens = []
        for chain in self._chains.values():
            tokens.extend(chain.subscribed_tokens)
        return list(set(tokens))

    def token_to_contract(self, token: int) -> Optional[OptionContract]:
        """Reverse lookup: option token → OptionContract."""
        for chain in self._chains.values():
            for c in chain.ce_contracts + chain.pe_contracts:
                if c.token == token:
                    return c
        return None

    def index_token_for_option(self, option_token: int) -> Optional[int]:
        contract = self.token_to_contract(option_token)
        return contract.index_token if contract else None
