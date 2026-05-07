"""
Phase 1: Kite WebSocket tick ingestion.
Connects to Kite's live feed, handles reconnects, and fans ticks
out to the processing pipeline via asyncio queues.
"""
import asyncio
import logging
from datetime import datetime
from typing import Callable, List

from kiteconnect import KiteTicker

from settings import settings

log = logging.getLogger(__name__)


class KiteStream:
    """
    Wraps KiteTicker in an async-friendly interface.
    Ticks are pushed into `tick_queue` for downstream consumers.
    """

    def __init__(self):
        self.kws: KiteTicker | None = None
        self.tick_queue: asyncio.Queue = asyncio.Queue(maxsize=10_000)
        self._loop = None
        self._reconnect_delay = 2   # seconds, doubles on each failure

    def start(self, loop: asyncio.AbstractEventLoop):
        self._loop = loop
        self._connect()

    def _connect(self):
        self.kws = KiteTicker(
            api_key=settings.kite.api_key,
            access_token=settings.kite.access_token,
        )
        self.kws.on_ticks = self._on_ticks
        self.kws.on_connect = self._on_connect
        self.kws.on_close = self._on_close
        self.kws.on_error = self._on_error
        self.kws.on_reconnect = self._on_reconnect
        self.kws.connect(threaded=True)

    # ── Kite callbacks (run in Kite's thread) ──────────────────────────────
    def _on_connect(self, ws, response):
        log.info("Kite WS connected")
        self._reconnect_delay = 2
        tokens = settings.watchlist.instruments
        ws.subscribe(tokens)
        ws.set_mode(ws.MODE_FULL, tokens)   # full mode = depth + OI + Greeks
        log.info(f"Subscribed to {len(tokens)} instruments")

    def _on_ticks(self, ws, ticks: list):
        for tick in ticks:
            tick["_ts"] = datetime.utcnow().isoformat()
            try:
                self._loop.call_soon_threadsafe(
                    self.tick_queue.put_nowait, tick
                )
            except asyncio.QueueFull:
                log.warning("Tick queue full — dropping tick")

    def _on_close(self, ws, code, reason):
        log.warning(f"Kite WS closed: {code} {reason}")

    def _on_error(self, ws, code, reason):
        log.error(f"Kite WS error: {code} {reason}")

    def _on_reconnect(self, ws, attempts):
        delay = min(self._reconnect_delay * attempts, 60)
        log.info(f"Reconnecting (attempt {attempts}, delay {delay}s)")

    async def consume(self) -> dict:
        """Await the next tick from the queue."""
        return await self.tick_queue.get()


# ── Standalone test ─────────────────────────────────────────────────────────
async def _test():
    loop = asyncio.get_event_loop()
    stream = KiteStream()
    stream.start(loop)
    print("Listening for ticks... (ctrl-c to stop)")
    while True:
        tick = await stream.consume()
        print(f"  {tick.get('instrument_token')} LTP={tick.get('last_price')}")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(_test())
