"""
instruments.py — Download Kite instrument dump and build the token→symbol map.

Run once after kite_auth.py to refresh the instrument list (Kite updates it daily).

Usage:
  python instruments.py

Outputs:
  instruments.json  — full dump
  token_map.json    — {token: {symbol, exchange, segment, lot_size, ...}}

The TradingSystem in main.py loads token_map.json at startup so order
execution uses real tradingsymbols instead of INSTRUMENT_XXXXX placeholders.
"""
import json
import os
import sys

from dotenv import load_dotenv
from kiteconnect import KiteConnect

load_dotenv()

API_KEY = os.getenv("KITE_API_KEY", "")
ACCESS_TOKEN = os.getenv("KITE_ACCESS_TOKEN", "")

if not API_KEY or not ACCESS_TOKEN:
    print("❌  Run kite_auth.py first to get an access token.")
    sys.exit(1)

kite = KiteConnect(api_key=API_KEY)
kite.set_access_token(ACCESS_TOKEN)


def fetch_and_save():
    print("Downloading instrument dump from Kite...")

    # Download NSE + NFO (futures + options)
    all_instruments = []
    for exchange in ["NSE", "NFO", "BFO"]:
        try:
            instruments = kite.instruments(exchange)
            all_instruments.extend(instruments)
            print(f"  {exchange}: {len(instruments)} instruments")
        except Exception as e:
            print(f"  {exchange}: failed ({e})")

    print(f"  Total: {len(all_instruments)}")

    # Save full dump
    with open("instruments.json", "w") as f:
        json.dump(all_instruments, f)

    # Build token map
    token_map = {}
    for inst in all_instruments:
        token = inst.get("instrument_token")
        if token:
            token_map[str(token)] = {
                "tradingsymbol": inst.get("tradingsymbol"),
                "name": inst.get("name"),
                "exchange": inst.get("exchange"),
                "segment": inst.get("segment"),
                "instrument_type": inst.get("instrument_type"),
                "lot_size": inst.get("lot_size", 1),
                "tick_size": inst.get("tick_size", 0.05),
                "expiry": str(inst.get("expiry", "")),
                "strike": inst.get("strike", 0),
            }

    with open("token_map.json", "w") as f:
        json.dump(token_map, f, indent=2)

    print(f"\n✅  Saved instruments.json and token_map.json")

    # Print common tokens for reference
    print("\nCommon tokens (copy to settings.py if needed):")
    common_names = ["NIFTY 50", "NIFTY BANK", "HDFCBANK", "ICICIBANK", "RELIANCE", "INFY"]
    for inst in all_instruments:
        if inst.get("exchange") == "NSE" and inst.get("name") in common_names:
            print(f"  {inst['instrument_token']:>10}  {inst['exchange']}:{inst['tradingsymbol']}")

    return token_map


def lookup(symbol: str, exchange: str = "NSE") -> dict | None:
    """Helper: find instrument by symbol."""
    try:
        with open("instruments.json") as f:
            instruments = json.load(f)
    except FileNotFoundError:
        return None
    for inst in instruments:
        if inst.get("tradingsymbol") == symbol and inst.get("exchange") == exchange:
            return inst
    return None


if __name__ == "__main__":
    fetch_and_save()
