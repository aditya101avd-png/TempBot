"""
Phase 1: Tick storage.
- Redis: hot cache of latest ticks + recent tick lists per instrument
- TimescaleDB: permanent hypertable storage for backtesting / replay
"""
import json
import logging
from datetime import datetime

import asyncpg
import redis.asyncio as aioredis

from settings import settings

log = logging.getLogger(__name__)

# TimescaleDB CREATE TABLE (run once):
CREATE_TICKS_TABLE = """
CREATE TABLE IF NOT EXISTS ticks (
    time            TIMESTAMPTZ NOT NULL,
    instrument      INTEGER NOT NULL,
    ltp             DOUBLE PRECISION,
    volume          BIGINT,
    oi              BIGINT,
    buy_qty         BIGINT,
    sell_qty        BIGINT,
    depth_bids      JSONB,
    depth_asks      JSONB
);
SELECT create_hypertable('ticks', 'time', if_not_exists => TRUE);
CREATE INDEX IF NOT EXISTS ticks_instrument_idx ON ticks (instrument, time DESC);
"""


class TickStore:
    def __init__(self):
        self.redis: aioredis.Redis | None = None
        self.pg: asyncpg.Pool | None = None
        self._pg_buffer: list = []
        self._flush_size = 200          # batch writes to PG

    async def connect(self):
        self.redis = await aioredis.from_url(
            settings.redis.url, decode_responses=True
        )
        self.pg = await asyncpg.create_pool(settings.db.url, min_size=2, max_size=5)
        async with self.pg.acquire() as conn:
            await conn.execute(CREATE_TICKS_TABLE)
        log.info("TickStore connected (Redis + TimescaleDB)")

    # ── Write ────────────────────────────────────────────────────────────────
    async def save(self, tick: dict):
        token = tick["instrument_token"]
        ts = tick["_ts"]

        # 1. Redis: latest snapshot
        key = f"tick:{token}:latest"
        await self.redis.set(key, json.dumps(tick), ex=settings.redis.tick_ttl)

        # 2. Redis: sliding window of last 500 ticks for quick feature calc
        list_key = f"tick:{token}:recent"
        pipe = self.redis.pipeline()
        pipe.lpush(list_key, json.dumps(tick))
        pipe.ltrim(list_key, 0, 499)
        pipe.expire(list_key, settings.redis.tick_ttl)
        await pipe.execute()

        # 3. Buffer for TimescaleDB batch write
        depth = tick.get("depth", {})
        self._pg_buffer.append({
            "time": ts,
            "instrument": token,
            "ltp": tick.get("last_price"),
            "volume": tick.get("volume_traded", 0),
            "oi": tick.get("oi", 0),
            "buy_qty": tick.get("buy_quantity", 0),
            "sell_qty": tick.get("sell_quantity", 0),
            "depth_bids": json.dumps(depth.get("buy", [])),
            "depth_asks": json.dumps(depth.get("sell", [])),
        })
        if len(self._pg_buffer) >= self._flush_size:
            await self._flush_pg()

    async def _flush_pg(self):
        if not self._pg_buffer:
            return
        rows = self._pg_buffer[:]
        self._pg_buffer.clear()
        async with self.pg.acquire() as conn:
            await conn.executemany(
                """INSERT INTO ticks
                   (time, instrument, ltp, volume, oi, buy_qty, sell_qty, depth_bids, depth_asks)
                   VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9)""",
                [(r["time"], r["instrument"], r["ltp"], r["volume"], r["oi"],
                  r["buy_qty"], r["sell_qty"], r["depth_bids"], r["depth_asks"])
                 for r in rows]
            )

    # ── Read ─────────────────────────────────────────────────────────────────
    async def get_latest(self, token: int) -> dict | None:
        raw = await self.redis.get(f"tick:{token}:latest")
        return json.loads(raw) if raw else None

    async def get_recent(self, token: int, n: int = 100) -> list[dict]:
        raws = await self.redis.lrange(f"tick:{token}:recent", 0, n - 1)
        return [json.loads(r) for r in raws]

    async def flush(self):
        """Force-flush remaining buffer (called on shutdown)."""
        await self._flush_pg()
