"""
FastAPI backend.
- WebSocket: streams realtime narration, signals, orders to the React dashboard
- REST: manual control, journal query, system status
"""
import asyncio
import json
import logging
from typing import Set

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware

log = logging.getLogger(__name__)
app = FastAPI(title="AI Trading System")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],    # lock down in production
    allow_methods=["*"],
    allow_headers=["*"],
)

# ── Control queue (server → main.py) ─────────────────────────────────────────
control_queue: asyncio.Queue = asyncio.Queue()


# ── Connection manager ────────────────────────────────────────────────────────
class ConnectionManager:
    def __init__(self):
        self._clients: Set[WebSocket] = set()

    async def connect(self, ws: WebSocket):
        await ws.accept()
        self._clients.add(ws)
        log.info(f"WS client connected — total: {len(self._clients)}")

    def disconnect(self, ws: WebSocket):
        self._clients.discard(ws)

    async def broadcast(self, msg: dict):
        dead = set()
        for ws in self._clients:
            try:
                await ws.send_json(msg)
            except Exception:
                dead.add(ws)
        self._clients -= dead


manager = ConnectionManager()

# ── Shared state ──────────────────────────────────────────────────────────────
_system_state: dict = {
    "status": "initializing",
    "narration": "",
    "regime": "unknown",
    "open_trades": 0,
    "daily_pnl": 0.0,
    "signals": [],
    "ltp_map": {},
    "paper": True,
    "account_balance": 0.0,
    "current_equity": 0.0,
    "daily_drawdown_pct": 0.0,
    "weekly_drawdown_pct": 0.0,
    "total_open_exposure_pct": 0.0,
    "regime_multiplier": 1.0,
    "ai_confidence_multiplier": 1.0,
    "live_spread_pct": 0.0,
    "live_slippage_pct": 0.0,
    "cooldown_status": False,
    "risk_lock_status": False,
    "kill_switch_status": False,
}


def update_state(patch: dict):
    _system_state.update(patch)


async def broadcast_event(event_type: str, data: dict):
    await manager.broadcast({"type": event_type, "data": data})


# ── WebSocket endpoint ────────────────────────────────────────────────────────
@app.websocket("/ws")
async def websocket_endpoint(ws: WebSocket):
    await manager.connect(ws)
    await ws.send_json({"type": "state", "data": _system_state})
    try:
        while True:
            await asyncio.sleep(30)
    except WebSocketDisconnect:
        manager.disconnect(ws)


# ── REST endpoints ────────────────────────────────────────────────────────────
@app.get("/status")
def status():
    return _system_state


@app.get("/journal")
def journal():
    try:
        entries = []
        with open("trade_journal.jsonl") as f:
            for line in f:
                entries.append(json.loads(line))
        return {"entries": entries[-50:]}
    except FileNotFoundError:
        return {"entries": []}


@app.post("/control/{action}")
async def control(action: str):
    valid = {"pause", "resume", "force_exit_all", "reset_daily"}
    if action not in valid:
        return {"error": f"Unknown action. Valid: {valid}"}
    await control_queue.put(action)
    await broadcast_event("control", {"action": action})
    return {"ok": True, "action": action}


@app.get("/health")
def health():
    return {"status": "ok", "clients": len(manager._clients)}
