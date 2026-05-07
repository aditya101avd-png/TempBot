"""
settings.py — All configuration, loaded from environment variables.
Run  `cp .env.example .env`  and fill in your keys before starting.
"""
import json
import os
from dataclasses import dataclass, field
from typing import Dict, List, Tuple

from dotenv import load_dotenv

load_dotenv()


@dataclass
class KiteConfig:
    api_key: str = os.getenv("KITE_API_KEY", "")
    api_secret: str = os.getenv("KITE_API_SECRET", "")
    access_token: str = os.getenv("KITE_ACCESS_TOKEN", "")


@dataclass
class GeminiConfig:
    api_key: str = os.getenv("GEMINI_API_KEY", "")
    model: str = "gemini-1.5-flash"
    model_deep: str = "gemini-1.5-pro"
    max_tokens: int = 512
    temperature: float = 0.2


@dataclass
class RedisConfig:
    url: str = os.getenv("REDIS_URL", "redis://localhost:6379")
    tick_ttl: int = 3600


@dataclass
class DBConfig:
    url: str = os.getenv(
        "TIMESCALE_URL",
        "postgresql://trader:trading123@localhost:5432/trading"
    )


@dataclass
class RiskConfig:
    # Capital and sizing
    account_balance: float = 100_000.0      # starting equity
    risk_per_trade_pct: float = 0.75        # % of account at risk per trade
    max_daily_loss_pct: float = 3.0         # disable trading after this drawdown
    max_weekly_drawdown_pct: float = 8.0    # switch to paper after this drawdown
    max_total_open_risk_pct: float = 2.0    # total open risk exposure limit
    max_open_trades: int = 2
    max_consecutive_losses: int = 3
    daily_profit_lock_pct: float = 5.0      # reduce sizing after this daily profit
    max_trades_per_day: int = 25
    max_trades_per_hour: int = 6
    min_ai_confidence: float = 75.0
    min_rr_ratio: float = 1.8
    max_spread_pct: float = 1.2
    max_slippage_pct: float = 0.5
    max_ws_lag_sec: float = 5.0
    trade_cooldown_after_win: int = 90      # seconds
    trade_cooldown_after_losses: int = 1800 # 30 minutes
    profit_lock_size_reduction_pct: float = 50.0

    # Scalp exit rules (options premium %)
    scalp_target_pct: float = 15.0          # exit at +15% premium gain
    scalp_sl_pct: float = 30.0             # exit at -30% premium loss
    scalp_max_hold_minutes: int = 10        # force exit after 10 min
    force_exit_time: str = "15:15"          # force exit all by 3:15 PM IST

    paper_trading: bool = os.getenv("PAPER_TRADING", "true").lower() != "false"


@dataclass
class WatchlistConfig:
    """
    The 4 spot indices only. Options are found dynamically by option_chain.py.
    Run `python instruments.py` to verify/update these tokens.
    """
    NIFTY_TOKEN: int = 256265       # NSE:NIFTY 50
    BANKNIFTY_TOKEN: int = 260105   # NSE:NIFTY BANK
    FINNIFTY_TOKEN: int = 257801    # NSE:NIFTY FIN SERVICE  <- verify
    SENSEX_TOKEN: int = 265         # BSE:SENSEX              <- verify

    @property
    def instruments(self) -> List[int]:
        return [
            self.NIFTY_TOKEN,
            self.BANKNIFTY_TOKEN,
            self.FINNIFTY_TOKEN,
            self.SENSEX_TOKEN,
        ]

    atm_range: int = 2              # ATM ± 2 = 5 strikes each side


@dataclass
class Settings:
    kite: KiteConfig = field(default_factory=KiteConfig)
    gemini: GeminiConfig = field(default_factory=GeminiConfig)
    redis: RedisConfig = field(default_factory=RedisConfig)
    db: DBConfig = field(default_factory=DBConfig)
    risk: RiskConfig = field(default_factory=RiskConfig)
    watchlist: WatchlistConfig = field(default_factory=WatchlistConfig)

    candle_intervals: List[int] = field(default_factory=lambda: [60, 300, 900])
    vwap_reset_hour: int = 9
    vwap_reset_minute: int = 15
    ai_narration_interval: int = 30
    ai_validation_on_signal: bool = True
    ws_host: str = os.getenv("WS_HOST", "0.0.0.0")
    ws_port: int = int(os.getenv("WS_PORT", "8000"))


settings = Settings()


# ── Token map ─────────────────────────────────────────────────────────────────
def _load_token_map() -> Dict[str, dict]:
    try:
        with open("token_map.json") as f:
            return json.load(f)
    except FileNotFoundError:
        return {}


TOKEN_MAP: Dict[str, dict] = _load_token_map()


def token_to_symbol(token: int) -> Tuple[str, str]:
    entry = TOKEN_MAP.get(str(token))
    if entry:
        return entry["tradingsymbol"], entry["exchange"]
    return f"INSTRUMENT_{token}", "NSE"


def token_lot_size(token: int) -> int:
    entry = TOKEN_MAP.get(str(token))
    if entry:
        return max(int(entry.get("lot_size", 1)), 1)
    return 1


def validate_settings() -> bool:
    errors = []
    if not settings.kite.api_key:
        errors.append("KITE_API_KEY not set")
    if not settings.kite.api_secret:
        errors.append("KITE_API_SECRET not set")
    if not settings.kite.access_token:
        errors.append("KITE_ACCESS_TOKEN not set — run kite_auth.py first")
    if not settings.gemini.api_key:
        errors.append("GEMINI_API_KEY not set")
    if errors:
        for e in errors:
            print(f"  ⚠️  {e}")
        return False
    return True
