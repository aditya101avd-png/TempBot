"""
Phase 3: Gemini API client.
Thin async wrapper — handles retries, rate limiting, token budgeting.
"""
import asyncio
import json
import logging
import time
from typing import Any, Optional

import aiohttp

from settings import settings

log = logging.getLogger(__name__)


class GeminiClient:
    BASE_URL = "https://generativelanguage.googleapis.com/v1beta/models"

    def __init__(self):
        self._session: Optional[aiohttp.ClientSession] = None
        self._last_call: float = 0
        self._min_interval: float = 0.5    # max 2 req/s to stay safe
        self._call_count: int = 0

    async def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=15)
            )
        return self._session

    async def generate(
        self,
        prompt: str,
        system: str = "",
        deep: bool = False,
        json_mode: bool = False,
        max_tokens: int = 512,
    ) -> str:
        """
        Call Gemini and return the response text.
        deep=True uses Pro model (slower, better reasoning).
        json_mode=True appends JSON instruction to system prompt.
        """
        # Rate limiting
        elapsed = time.monotonic() - self._last_call
        if elapsed < self._min_interval:
            await asyncio.sleep(self._min_interval - elapsed)
        self._last_call = time.monotonic()

        model = settings.gemini.model_deep if deep else settings.gemini.model
        url = f"{self.BASE_URL}/{model}:generateContent?key={settings.gemini.api_key}"

        sys_instruction = system
        if json_mode:
            sys_instruction += "\nRespond with valid JSON only. No markdown, no explanation."

        contents = [{"role": "user", "parts": [{"text": prompt}]}]
        body: dict[str, Any] = {
            "contents": contents,
            "generationConfig": {
                "temperature": settings.gemini.temperature,
                "maxOutputTokens": max_tokens,
            },
        }
        if sys_instruction:
            body["systemInstruction"] = {"parts": [{"text": sys_instruction}]}

        for attempt in range(3):
            try:
                session = await self._get_session()
                async with session.post(url, json=body) as resp:
                    if resp.status == 429:
                        await asyncio.sleep(2 ** attempt)
                        continue
                    resp.raise_for_status()
                    data = await resp.json()
                    self._call_count += 1
                    text = (data.get("candidates", [{}])[0]
                               .get("content", {})
                               .get("parts", [{}])[0]
                               .get("text", ""))
                    return text.strip()
            except Exception as e:
                log.warning(f"Gemini attempt {attempt+1} failed: {e}")
                if attempt == 2:
                    raise
                await asyncio.sleep(1.5 ** attempt)
        return ""

    async def generate_json(self, prompt: str, system: str = "", deep: bool = False) -> dict:
        """Convenience: returns parsed JSON dict."""
        raw = await self.generate(prompt, system=system, json_mode=True,
                                  deep=deep, max_tokens=600)
        raw = raw.strip().lstrip("```json").lstrip("```").rstrip("```").strip()
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            log.error(f"Gemini JSON parse failed: {raw[:200]}")
            return {}

    async def close(self):
        if self._session:
            await self._session.close()
