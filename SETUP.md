# AI Trading System — Complete Setup Guide

## Prerequisites

- Python 3.11+
- Node.js 18+
- Docker + Docker Compose
- Kite Connect app (api_key + api_secret) → https://developers.kite.trade
- Gemini API key → https://ai.google.dev

---

## Step 1 — Clone / arrange files

Your project directory should look like this:

```
trading/
├── main.py
├── settings.py
├── server.py
├── kite_auth.py
├── instruments.py
├── kite_stream.py
├── tick_store.py
├── feature_processor.py
├── orderflow.py
├── options_flow.py
├── regime.py
├── signals.py
├── narrator.py
├── gemini_client.py
├── executor.py
├── requirements.txt
├── docker-compose.yml
├── .env.example
└── frontend/
    ├── package.json
    ├── vite.config.js
    ├── index.html
    └── src/
        ├── main.jsx
        └── Dashboard.jsx
```

---

## Step 2 — Create your .env file

```bash
cp .env.example .env
```

Edit `.env` and fill in:

```
KITE_API_KEY=your_actual_api_key
KITE_API_SECRET=your_actual_api_secret
GEMINI_API_KEY=your_actual_gemini_key
```

Leave `KITE_ACCESS_TOKEN` blank — it's filled automatically by `kite_auth.py`.

---

## Step 3 — Start infrastructure (Redis + TimescaleDB)

```bash
docker compose up -d
```

Verify both containers are healthy:

```bash
docker compose ps
```

You should see `trading_redis` and `trading_tsdb` with status `healthy`.

---

## Step 4 — Install Python dependencies

```bash
pip install -r requirements.txt
```

Or with a virtual environment (recommended):

```bash
python -m venv .venv
source .venv/bin/activate       # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

---

## Step 5 — Kite daily auth (run every trading day before 9:15 IST)

```bash
python kite_auth.py
```

This will:
1. Open Kite login in your browser
2. After you log in, auto-catch the redirect
3. Write `KITE_ACCESS_TOKEN` to your `.env` file

> ⚠️  Kite access tokens expire at midnight IST. Run this every morning.

---

## Step 6 — Download instrument tokens (run once, refresh weekly)

```bash
python instruments.py
```

This downloads the full NSE/NFO instrument list and creates:
- `instruments.json` — full dump
- `token_map.json` — token → symbol/exchange map

It also prints real token values for Nifty, BankNifty, etc.
Update `settings.py → WatchlistConfig.instruments` with actual tokens.

---

## Step 7 — Install and start the React dashboard

```bash
cd frontend
npm install
npm run dev
```

Dashboard available at: http://localhost:3000

---

## Step 8 — Start the trading system

In a new terminal (from the project root):

```bash
python main.py
```

You'll see:
```
============================================================
  AI TRADING SYSTEM
============================================================
  ✓  Paper trading : True
  ✓  Gemini model  : gemini-1.5-flash
  ✓  Instruments   : 5
============================================================
```

---

## Daily Routine

Every trading day:

```bash
# 1. Start infra (if not running)
docker compose up -d

# 2. Get fresh Kite token (do this before 9:15 IST)
python kite_auth.py

# 3. Start dashboard
cd frontend && npm run dev &

# 4. Start system
python main.py
```

---

## Dashboard Controls

| Button | Action |
|--------|--------|
| PAUSE | Stop processing new signals (keeps open trades) |
| RESUME | Resume signal processing |
| FORCE EXIT ALL | Close all open paper trades immediately |

---

## Going Live (when ready)

In `.env`, change:
```
PAPER_TRADING=false
```

⚠️  Make sure you've tested extensively in paper mode first.
⚠️  Kite requires the redirect URL `http://localhost:5000` to be whitelisted
    in your app settings at developers.kite.trade.

---

## Troubleshooting

**"KITE_ACCESS_TOKEN not set"**
→ Run `python kite_auth.py` first

**"Connection refused" on Redis/TimescaleDB**
→ Run `docker compose up -d` and wait for healthy status

**Dashboard shows DISCONNECTED**
→ Make sure `python main.py` is running (starts the WebSocket on port 8000)

**Gemini errors / 429**
→ Check your `GEMINI_API_KEY` and quota at https://ai.google.dev

**No ticks arriving**
→ Check that instrument tokens in `settings.py` match tokens from `instruments.py`
→ Kite only streams tokens you subscribe to — verify your Kite app permissions

---

## Architecture Quick Reference

```
Kite WS ticks
    │
    ▼
FeatureProcessor          (OHLCV, VWAP, OI, delta, depth, Greeks)
    │
    ├──▶ OrderflowDetector    (absorption, spoofing, icebergs, aggression)
    ├──▶ OptionsFlowEngine    (PCR, OI buildup, IV spike, gamma walls)
    ├──▶ RegimeDetector       (trending/choppy/panic/squeeze/expansion)
    └──▶ SignalEngine         (scores + ranks setups)
                │
                ▼
         SetupValidator       (Gemini: approve/reject + adjust levels)
         MarketNarrator       (Gemini: realtime commentary every 30s)
                │
                ▼
         RiskManager          (position sizing, daily loss limits)
         OrderExecutor        (paper or live Kite orders)
         TradeJournal         (JSONL log with AI reasoning)
                │
                ▼
         FastAPI + WebSocket  (streams everything to React dashboard)
```
